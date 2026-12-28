// Liquid metal: a sculptural molten chrome sphere displaced by smooth 3D harmonic waves with
// iridescent Fresnel reflections and orbiting micro-droplets. Charges and ripples with job progress.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, followStage, mulberry32, strengthAlpha, type EffectProps } from "../shared";

const DROPLETS = 18;

const vertexShader = /* glsl */ `
  uniform float uTime;
  uniform float uJob;
  uniform float uProgress;
  uniform vec2 uPointer;
  varying vec3 vNormalView;
  varying vec3 vViewPos;
  varying float vDisp;

  float field(vec3 p, float t) {
    float w1 = sin(p.x * 2.1 + t * 0.9) * cos(p.y * 1.9 - t * 0.7) * sin(p.z * 2.0 + t * 0.8);
    float w2 = sin((p.x + p.z) * 2.8 - t * 1.25) * cos(p.y * 2.6 + t * 1.0) * 0.45;
    float w3 = cos(length(p.xy - vec2(uPointer.x * 1.6, -uPointer.y * 1.6)) * 3.0 - t * 1.6) * 0.16;
    return (w1 + w2) * (0.28 + uJob * (0.14 + uProgress * 0.1)) + w3;
  }

  void main() {
    vec3 dir = normalize(position);
    float t = uTime * (0.95 + uJob * (0.85 + uProgress * 0.9));
    float d = field(dir * 1.6, t);

    // Finite-difference normal on the displaced sphere for silky liquid specular reflections.
    vec3 tangent = normalize(abs(dir.y) < 0.9 ? cross(dir, vec3(0.0, 1.0, 0.0)) : cross(dir, vec3(1.0, 0.0, 0.0)));
    vec3 bitangent = normalize(cross(dir, tangent));
    float eps = 0.04;
    vec3 p0 = dir * (1.0 + d);
    vec3 p1 = normalize(dir + tangent * eps) * (1.0 + field(normalize(dir + tangent * eps) * 1.6, t));
    vec3 p2 = normalize(dir + bitangent * eps) * (1.0 + field(normalize(dir + bitangent * eps) * 1.6, t));
    vec3 displacedNormal = normalize(cross(p1 - p0, p2 - p0));
    if (dot(displacedNormal, dir) < 0.0) displacedNormal = -displacedNormal;

    float radius = 5.4 * (1.0 + uJob * 0.06 * sin(t * 2.5));
    vec3 finalPos = p0 * radius;
    vec4 view = modelViewMatrix * vec4(finalPos, 1.0);
    gl_Position = projectionMatrix * view;
    vViewPos = view.xyz;
    vNormalView = normalize(normalMatrix * displacedNormal);
    vDisp = d;
  }
`;

const fragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uTime;
  uniform vec2 uPointer;
  varying vec3 vNormalView;
  varying vec3 vViewPos;
  varying float vDisp;

  void main() {
    vec3 n = normalize(vNormalView);
    vec3 v = normalize(-vViewPos);
    vec3 r = reflect(-v, n);

    float fresnel = pow(1.0 - max(dot(n, v), 0.0), 2.4);
    // Procedural chrome studio softbox reflections
    float band1 = smoothstep(0.15, 0.95, sin(r.y * 4.5 + r.x * 1.4 + uTime * 0.35 + uPointer.x * 1.5));
    float band2 = smoothstep(0.35, 0.95, cos(r.x * 3.8 - r.z * 2.2 - uTime * 0.28 + uPointer.y * 1.2));
    vec3 light1 = normalize(vec3(-0.65 + uPointer.x * 0.5, 0.72 - uPointer.y * 0.4, 0.65));
    vec3 light2 = normalize(vec3(0.85, -0.35, 0.45));
    float spec1 = pow(max(dot(r, light1), 0.0), 32.0);
    float spec2 = pow(max(dot(r, light2), 0.0), 18.0);

    vec3 irid = mix(uAccent, uHot, clamp(fresnel * 0.75 + vDisp * 1.4 + band1 * 0.45, 0.0, 1.0));
    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      vec3 base = mix(vec3(0.06, 0.08, 0.14), irid, 0.42 + band2 * 0.38);
      col = base + irid * (fresnel * 1.15 + band1 * 0.42) + mix(uHot, vec3(1.0), 0.75) * (spec1 * 1.3 + spec2 * 0.6);
      alpha = (0.28 + fresnel * 0.68 + band1 * 0.2 + spec1 * 0.65) * uOpacity;
    } else {
      vec3 silver = mix(vec3(0.92, 0.94, 0.97), irid, 0.48 + fresnel * 0.48);
      col = silver * (0.62 + band2 * 0.32) + mix(uAccent, uHot, band1) * fresnel * 0.55;
      col = mix(col, vec3(1.0), clamp(spec1 * 0.85 + spec2 * 0.35, 0.0, 0.92));
      col = mix(col, mix(uAccent, vec3(0.08), 0.4), (1.0 - band1) * 0.24);
      alpha = (0.72 + fresnel * 0.24) * uOpacity;
    }
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.94));
    #include <colorspace_fragment>
  }
`;

const dropVertexShader = /* glsl */ `
  attribute vec4 aOrbit; // radius, angle, y, scale
  uniform float uTime;
  uniform float uJob;
  varying vec3 vNormalView;
  varying vec3 vViewPos;
  varying float vSeed;

  void main() {
    float t = uTime * (0.7 + uJob * 1.1);
    float ang = aOrbit.y + t * (0.45 + mod(aOrbit.y, 0.4));
    float rad = aOrbit.x * mix(1.0, 0.78, uJob);
    vec3 center = vec3(cos(ang) * rad, aOrbit.z + sin(t * 1.4 + aOrbit.y * 5.0) * 1.2, sin(ang) * rad * 0.8);
    vec4 view = modelViewMatrix * vec4(position * aOrbit.w + center, 1.0);
    gl_Position = projectionMatrix * view;
    vViewPos = view.xyz;
    vNormalView = normalize(normalMatrix * normal);
    vSeed = fract(aOrbit.y * 3.17);
  }
`;

const dropFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  varying vec3 vNormalView;
  varying vec3 vViewPos;
  varying float vSeed;

  void main() {
    vec3 n = normalize(vNormalView);
    vec3 v = normalize(-vViewPos);
    float fres = pow(1.0 - max(dot(n, v), 0.0), 2.0);
    float spec = pow(max(dot(reflect(-v, n), normalize(vec3(-0.6, 0.7, 0.5))), 0.0), 20.0);
    vec3 col = mix(uAccent, uHot, vSeed);
    col = mix(col, vec3(1.0), spec * 0.75);
    float alpha = (uAdditive > 0.5 ? 0.35 + fres * 0.6 + spec * 0.5 : 0.72 + fres * 0.25) * uOpacity;
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.92));
    #include <colorspace_fragment>
  }
`;

export default function BlobEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const jobSmooth = useRef(0);

  const { blobGeo, blobMat, dropGeo, dropMat } = useMemo(() => {
    const bg = new THREE.IcosahedronGeometry(1, 5);
    const bm = new THREE.ShaderMaterial({
      vertexShader, fragmentShader,
      transparent: true, depthWrite: true,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.9 }, uAdditive: { value: 1 },
      },
    });

    const baseDrop = new THREE.IcosahedronGeometry(0.45, 2);
    const dg = new THREE.InstancedBufferGeometry();
    dg.setAttribute("position", baseDrop.getAttribute("position").clone());
    dg.setAttribute("normal", baseDrop.getAttribute("normal").clone());
    const dropIdx = baseDrop.getIndex();
    if (dropIdx) dg.setIndex(dropIdx.clone());
    dg.instanceCount = DROPLETS;
    baseDrop.dispose();

    const rng = mulberry32(7331);
    const orbit = new Float32Array(DROPLETS * 4);
    for (let i = 0; i < DROPLETS; i++) {
      orbit[i * 4] = 6.8 + rng() * 3.8;
      orbit[i * 4 + 1] = (i / DROPLETS) * Math.PI * 2 + rng() * 0.4;
      orbit[i * 4 + 2] = (rng() - 0.5) * 6.5;
      orbit[i * 4 + 3] = 0.45 + rng() * 1.15;
    }
    dg.setAttribute("aOrbit", new THREE.InstancedBufferAttribute(orbit, 4));

    const dm = new THREE.ShaderMaterial({
      vertexShader: dropVertexShader, fragmentShader: dropFragmentShader,
      transparent: true, depthWrite: false,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.85 }, uAdditive: { value: 1 },
      },
    });
    return { blobGeo: bg, blobMat: bm, dropGeo: dg, dropMat: dm };
  }, []);

  useEffect(() => () => {
    blobGeo.dispose(); blobMat.dispose(); dropGeo.dispose(); dropMat.dispose();
  }, [blobGeo, blobMat, dropGeo, dropMat]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(blobMat, e);
    applyThemeUniforms(dropMat, e);
    blobMat.depthWrite = !e.look.additive;
    invalidate();
  }, [env, blobMat, dropMat, version, invalidate]);

  useFrame(() => {
    const e = env.current, node = group.current;
    if (!node) return;
    applyThemeUniforms(blobMat, e);
    applyThemeUniforms(dropMat, e);
    blobMat.depthWrite = !e.look.additive;
    followStage(node, e, 2.8, 0.72);

    const s = Math.max(0.55, Math.min(1.25, e.stage.scale * 1.12));
    node.scale.setScalar(e.calm ? s : THREE.MathUtils.lerp(node.scale.x, s, 1 - Math.exp(-e.rawStep * 3)));

    const goal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? goal : THREE.MathUtils.lerp(jobSmooth.current, goal, 1 - Math.exp(-e.rawStep * 2.5));
    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;

    blobMat.uniforms.uTime.value = e.time;
    blobMat.uniforms.uJob.value = jobSmooth.current;
    blobMat.uniforms.uProgress.value = e.progress;
    blobMat.uniforms.uPointer.value.set(e.smoothPointer.x, e.smoothPointer.y);
    blobMat.uniforms.uOpacity.value = (e.look.additive ? 0.94 : 0.9) * amp;

    dropMat.uniforms.uTime.value = e.time;
    dropMat.uniforms.uJob.value = jobSmooth.current;
    dropMat.uniforms.uOpacity.value = (e.look.additive ? 0.85 : 0.86) * amp;
  });

  return (
    <group ref={group}>
      <mesh geometry={blobGeo} material={blobMat} frustumCulled={false} />
      <mesh geometry={dropGeo} material={dropMat} frustumCulled={false} />
    </group>
  );
}
