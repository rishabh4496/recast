// Neon tunnel: an endless 3D corridor of hexagonal neon rings and radial speed rails you fly through.
// Curves smoothly toward the pointer and pulses faster down the tube while a job runs.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, strengthAlpha, type EffectProps } from "../shared";

const RING_COUNT = 26;
const TUNNEL_DEPTH = 90;
const RAIL_COUNT = 12;

const ringVertexShader = /* glsl */ `
  attribute float aRingIndex;
  uniform float uTime;
  uniform float uSteerX;
  uniform float uSteerY;
  uniform float uJob;
  uniform float uProgress;
  varying float vDepth;
  varying float vPulse;
  varying float vRing;
  varying float vEdge;

  void main() {
    float speed = 0.22 + uJob * (0.28 + uProgress * 0.42);
    float rawZ = fract(aRingIndex / ${RING_COUNT}.0 + uTime * speed);
    float z = mix(-68.0, 22.0, rawZ);
    float bend = pow(1.0 - rawZ, 1.85);
    float twist = rawZ * 0.8 + sin(uTime * 0.4 + aRingIndex * 0.35) * 0.08;

    float cs = cos(twist);
    float sn = sin(twist);
    vec3 pos = position;
    pos.xy = mat2(cs, -sn, sn, cs) * pos.xy;

    // Slight breathing expansion as rings approach the viewer.
    float breath = 1.0 + sin(uTime * 1.4 - rawZ * 6.283) * 0.04;
    pos.xy *= breath;
    pos.x += uSteerX * bend * 9.5;
    pos.y += uSteerY * bend * 6.5;
    pos.z += z;

    vec4 view = modelViewMatrix * vec4(pos, 1.0);
    gl_Position = projectionMatrix * view;

    vDepth = smoothstep(0.0, 0.22, rawZ) * smoothstep(1.0, 0.86, rawZ);
    float wavePos = uJob > 0.01 ? fract(uTime * 1.2) : fract(uTime * 0.35);
    vPulse = exp(-pow((rawZ - wavePos) * 7.0, 2.0)) * (0.65 + uJob * 0.95);
    vRing = rawZ;
    vEdge = uv.x;
  }
`;

const ringFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  varying float vDepth;
  varying float vPulse;
  varying float vRing;
  varying float vEdge;

  void main() {
    float tubeCore = exp(-pow((vEdge - 0.5) * 3.1, 2.0));
    vec3 col = mix(uAccent, uHot, clamp(vPulse * 0.92 + pow(vRing, 1.8) * 0.42, 0.0, 1.0));
    if (uAdditive > 0.5) col += vec3(0.42) * tubeCore * (0.35 + vPulse);
    float alpha = vDepth * (0.35 + tubeCore * 0.72) * (0.55 + vPulse * 0.75) * uOpacity;
    if (uAdditive < 0.5) alpha = clamp(alpha * 1.15, 0.0, 0.92);
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const railVertexShader = /* glsl */ `
  attribute float aT;
  attribute float aRail;
  uniform float uTime;
  uniform float uSteerX;
  uniform float uSteerY;
  uniform float uJob;
  varying float vDepth;
  varying float vStreak;

  void main() {
    float z = mix(-68.0, 22.0, aT);
    float bend = pow(1.0 - aT, 1.85);
    float twist = aT * 0.8;
    float ang = (aRail / ${RAIL_COUNT}.0) * 6.283185 + twist;
    float rad = 11.2;

    vec3 pos = vec3(
      cos(ang) * rad + uSteerX * bend * 9.5,
      sin(ang) * rad + uSteerY * bend * 6.5,
      z
    );
    vec4 view = modelViewMatrix * vec4(pos, 1.0);
    gl_Position = projectionMatrix * view;

    float dash = fract(aT * 3.0 - uTime * (0.7 + uJob * 1.1) + aRail * 0.17);
    vStreak = smoothstep(0.0, 0.18, dash) * smoothstep(0.65, 0.18, dash);
    vDepth = smoothstep(0.0, 0.25, aT) * smoothstep(1.0, 0.88, aT);
  }
`;

const railFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  varying float vDepth;
  varying float vStreak;

  void main() {
    vec3 col = mix(uAccent, uHot, vStreak * 0.8);
    float alpha = vDepth * (0.14 + vStreak * 0.65) * uOpacity;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const tubeRingGeo = () => {
  // Build thick ribbon-like beveled neon rings in one single BufferGeometry for crisp 3D depth.
  const sides = 8;
  const rInner = 10.92;
  const rOuter = 11.2;
  const verts: number[] = [];
  const ringIdx: number[] = [];
  const uvs: number[] = [];

  for (let i = 0; i < RING_COUNT; i++) {
    for (let s = 0; s < sides; s++) {
      const a0 = (s / sides) * Math.PI * 2;
      const a1 = ((s + 1) / sides) * Math.PI * 2;
      const c0 = Math.cos(a0), s0 = Math.sin(a0);
      const c1 = Math.cos(a1), s1 = Math.sin(a1);
      // Quad split into 2 triangles
      const pts = [
        [c0 * rInner, s0 * rInner, 0],
        [c0 * rOuter, s0 * rOuter, 0],
        [c1 * rOuter, s1 * rOuter, 0],
        [c0 * rInner, s0 * rInner, 0],
        [c1 * rOuter, s1 * rOuter, 0],
        [c1 * rInner, s1 * rInner, 0],
      ];
      const u = [0, 1, 1, 0, 1, 0];
      for (let k = 0; k < 6; k++) {
        verts.push(pts[k][0], pts[k][1], pts[k][2]);
        ringIdx.push(i);
        uvs.push(u[k], s / sides);
      }
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
  g.setAttribute("aRingIndex", new THREE.Float32BufferAttribute(ringIdx, 1));
  g.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
  return g;
};

export default function TunnelEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const jobSmooth = useRef(0);

  const { ringGeo, railGeo, ringMat, railMat } = useMemo(() => {
    const rg = tubeRingGeo();

    // Longitudinal rails bending into the distance
    const segs = 40;
    const rVerts: number[] = [];
    const rT: number[] = [];
    const rId: number[] = [];
    for (let rail = 0; rail < RAIL_COUNT; rail++) {
      for (let s = 0; s < segs; s++) {
        rVerts.push(0, 0, 0, 0, 0, 0);
        rT.push(s / segs, (s + 1) / segs);
        rId.push(rail, rail);
      }
    }
    const lg = new THREE.BufferGeometry();
    lg.setAttribute("position", new THREE.Float32BufferAttribute(rVerts, 3));
    lg.setAttribute("aT", new THREE.Float32BufferAttribute(rT, 1));
    lg.setAttribute("aRail", new THREE.Float32BufferAttribute(rId, 1));

    const rm = new THREE.ShaderMaterial({
      vertexShader: ringVertexShader, fragmentShader: ringFragmentShader,
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 }, uSteerX: { value: 0 }, uSteerY: { value: 0 },
        uJob: { value: 0 }, uProgress: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.7 }, uAdditive: { value: 1 },
      },
    });
    const lm = new THREE.ShaderMaterial({
      vertexShader: railVertexShader, fragmentShader: railFragmentShader,
      transparent: true, depthWrite: false,
      uniforms: {
        uTime: { value: 0 }, uSteerX: { value: 0 }, uSteerY: { value: 0 },
        uJob: { value: 0 }, uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.5 }, uAdditive: { value: 1 },
      },
    });
    void TUNNEL_DEPTH;
    return { ringGeo: rg, railGeo: lg, ringMat: rm, railMat: lm };
  }, []);

  useEffect(() => () => {
    ringGeo.dispose(); railGeo.dispose(); ringMat.dispose(); railMat.dispose();
  }, [ringGeo, railGeo, ringMat, railMat]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(ringMat, e);
    applyThemeUniforms(railMat, e);
    invalidate();
  }, [env, ringMat, railMat, version, invalidate]);

  useFrame(() => {
    const e = env.current, node = group.current;
    if (!node) return;
    applyThemeUniforms(ringMat, e);
    applyThemeUniforms(railMat, e);

    const sx = e.calm ? 0.35 : e.smoothPointer.x + Math.sin(e.time * 0.45) * 0.25;
    const sy = e.calm ? -0.18 : -e.smoothPointer.y + Math.cos(e.time * 0.35) * 0.18;
    const goal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? goal : THREE.MathUtils.lerp(jobSmooth.current, goal, 1 - Math.exp(-e.rawStep * 2.5));

    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;
    ringMat.uniforms.uTime.value = e.time;
    ringMat.uniforms.uSteerX.value = sx;
    ringMat.uniforms.uSteerY.value = sy;
    ringMat.uniforms.uJob.value = jobSmooth.current;
    ringMat.uniforms.uProgress.value = e.progress;
    ringMat.uniforms.uOpacity.value = (e.look.additive ? 0.65 : 0.72) * amp;

    railMat.uniforms.uTime.value = e.time;
    railMat.uniforms.uSteerX.value = sx;
    railMat.uniforms.uSteerY.value = sy;
    railMat.uniforms.uJob.value = jobSmooth.current;
    railMat.uniforms.uOpacity.value = (e.look.additive ? 0.55 : 0.65) * amp;

    node.position.x = e.stage.valid ? e.stage.x * 0.25 : 0;
    node.position.y = e.stage.valid ? e.stage.y * 0.25 : 0;
  });

  return (
    <group ref={group}>
      <lineSegments geometry={railGeo} material={railMat} frustumCulled={false} />
      <mesh geometry={ringGeo} material={ringMat} frustumCulled={false} />
    </group>
  );
}
