// Northern lights: layered sweeping 3D aurora silk curtains with vertical ray striations,
// rippling gently in the sky. Intensifies sweep and harmonic brightness while a job runs.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, GLSL_HASH, strengthAlpha, type EffectProps } from "../shared";

const CURTAINS = 4;

const vertexShader = /* glsl */ `
  attribute float aCurtain;
  uniform float uTime;
  uniform float uJob;
  uniform float uPointerX;
  uniform float uPointerY;
  varying vec2 vUv;
  varying float vCurtain;
  varying float vWave;

  void main() {
    vUv = uv;
    vCurtain = aCurtain;
    float idx = aCurtain;
    float t = uTime * (0.45 + uJob * 0.75) + idx * 1.9;
    vec3 p = position;

    // Sweeping ribbon fold in 3D depth.
    float wave1 = sin(uv.x * 5.2 + t * 0.65 + idx * 1.3) * 3.8;
    float wave2 = cos(uv.x * 11.0 - t * 0.9 + idx * 2.1) * 1.45;
    float fold = wave1 + wave2;
    p.z += fold + uPointerX * (idx - 1.5) * 1.4;
    p.y += sin(uv.x * 3.4 - t * 0.4 + idx) * 1.8 + uv.y * 1.4 * sin(uv.x * 6.0 + t * 0.5) + uPointerY * 0.9;
    p.x += sin(uv.y * 2.6 + t * 0.5 + idx) * 0.6;

    vWave = (wave2 + 1.45) / 2.9;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
  }
`;

const fragmentShader = /* glsl */ `
  ${GLSL_HASH}
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uTime;
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uJob;
  varying vec2 vUv;
  varying float vCurtain;
  varying float vWave;

  void main() {
    float t = uTime * (0.38 + uJob * 0.7) + vCurtain * 3.1;
    // Vertical glowing magnetic field rays
    float rays = vnoise(vec2(vUv.x * 26.0 + sin(t * 0.35) * 1.6, vCurtain * 4.0 + t * 0.12));
    float fine = vnoise(vec2(vUv.x * 62.0 - t * 0.18, vCurtain * 7.0));
    float streak = pow(mix(rays, fine, 0.38), 1.35);

    // Bright bottom rim fading upward into delicate silk
    float bottomEdge = smoothstep(0.0, 0.18, vUv.y);
    float topFade = smoothstep(1.0, 0.22, vUv.y);
    float sideFade = smoothstep(0.0, 0.1, vUv.x) * smoothstep(1.0, 0.9, vUv.x);
    float curtainMask = bottomEdge * topFade * sideFade;

    float shimmer = 0.6 + 0.4 * sin(vUv.x * 18.0 - t * 1.6 + vCurtain * 2.0);
    vec3 col = mix(uAccent, uHot, clamp(vUv.y * 0.85 + vWave * 0.35 + vCurtain * 0.12, 0.0, 1.0));
    if (uAdditive > 0.5) {
      col *= 0.85 + streak * 0.65;
    } else {
      col = mix(col, mix(uHot, uAccent, 0.35), streak * 0.45);
    }

    float alpha = curtainMask * (0.32 + streak * 0.85) * shimmer * uOpacity;
    if (uAdditive < 0.5) alpha *= 0.85;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function RibbonsEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const jobSmooth = useRef(0);

  const { geometry, material } = useMemo(() => {
    const segX = 110, segY = 18;
    const positions: number[] = [];
    const uvs: number[] = [];
    const curtainIds: number[] = [];
    const indices: number[] = [];
    let vOffset = 0;

    for (let c = 0; c < CURTAINS; c++) {
      const width = 46 + c * 4;
      const height = 10.5 + (c % 2) * 3.0;
      const baseY = -1.2 + (c - 1.5) * 1.85;
      const baseZ = -2.5 - c * 4.2;
      const tilt = (c - 1.5) * 0.09;

      for (let iy = 0; iy <= segY; iy++) {
        const v = iy / segY;
        for (let ix = 0; ix <= segX; ix++) {
          const u = ix / segX;
          const x = (u - 0.5) * width;
          const y = baseY + (v - 0.35) * height + x * tilt;
          const z = baseZ + Math.sin(u * Math.PI * 2 + c * 1.1) * 2.8;
          positions.push(x, y, z);
          uvs.push(u, v);
          curtainIds.push(c);
        }
      }

      const stride = segX + 1;
      for (let iy = 0; iy < segY; iy++) {
        for (let ix = 0; ix < segX; ix++) {
          const a = vOffset + iy * stride + ix;
          const b = a + 1;
          const d = a + stride;
          const e = d + 1;
          indices.push(a, b, d, b, e, d);
        }
      }
      vOffset += (segX + 1) * (segY + 1);
    }

    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    g.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
    g.setAttribute("aCurtain", new THREE.Float32BufferAttribute(curtainIds, 1));
    g.setIndex(indices);

    const m = new THREE.ShaderMaterial({
      vertexShader, fragmentShader,
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 },
        uPointerX: { value: 0 }, uPointerY: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.4 }, uAdditive: { value: 1 },
      },
    });
    return { geometry: g, material: m };
  }, []);

  useEffect(() => () => { geometry.dispose(); material.dispose(); }, [geometry, material]);

  useEffect(() => {
    applyThemeUniforms(material, env.current);
    invalidate();
  }, [env, material, version, invalidate]);

  useFrame(() => {
    const e = env.current, node = group.current;
    if (!node) return;
    applyThemeUniforms(material, e);

    const goal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? goal : THREE.MathUtils.lerp(jobSmooth.current, goal, 1 - Math.exp(-e.rawStep * 2.4));
    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;

    material.uniforms.uTime.value = e.time;
    material.uniforms.uJob.value = jobSmooth.current;
    material.uniforms.uPointerX.value = e.smoothPointer.x;
    material.uniforms.uPointerY.value = e.smoothPointer.y;
    material.uniforms.uOpacity.value = (e.look.additive ? 0.46 : 0.42) * amp * (1 + jobSmooth.current * 0.35);

    if (e.calm) node.rotation.set(0.08, 0, -0.06);
    else {
      node.rotation.x = THREE.MathUtils.lerp(node.rotation.x, 0.08 - e.smoothPointer.y * 0.14, 1 - Math.exp(-e.rawStep * 2.5));
      node.rotation.y = THREE.MathUtils.lerp(node.rotation.y, e.smoothPointer.x * 0.18, 1 - Math.exp(-e.rawStep * 2.5));
      node.rotation.z = -0.06;
    }
  });

  return (
    <group ref={group}>
      <mesh geometry={geometry} material={material} frustumCulled={false} />
    </group>
  );
}
