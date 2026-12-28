// DNA helix: a sculpted 3D double helix turning strand by strand with luminous base-pair rungs,
// backbone glow nodes, and ambient molecular dust. Scans and locks rungs while a job runs.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, followStage, mulberry32, pointScale, strengthAlpha, type EffectProps } from "../shared";

const STRAND_POINTS = 2600;
const RUNGS = 34;
const RUNG_DOTS = 28;
const DUST_COUNT = 500;
const TOTAL_POINTS = STRAND_POINTS + RUNGS * RUNG_DOTS + DUST_COUNT;
const HELIX_HEIGHT = 24;
const HELIX_RADIUS = 3.6;
const TURNS = 2.6;

const vertexShader = /* glsl */ `
  attribute float aKind; // 0 = strand A, 1 = strand B, 2 = base-pair rung, 3 = dust
  attribute float aAlong; // 0..1 along height
  attribute float aSide; // 0..1 across rung or random seed
  attribute float aSize;
  uniform float uTime;
  uniform float uPixels;
  uniform float uJob;
  uniform float uProgress;
  varying float vKind;
  varying float vScan;
  varying float vDepth;
  varying float vSeed;

  void main() {
    float spin = uTime * (0.42 + uJob * (0.55 + uProgress * 0.7));
    float y = (aAlong - 0.5) * 24.0;
    float theta = aAlong * 16.336 + spin; // 2.6 * 2pi
    vec3 p = position;

    if (aKind < 0.5) {
      float r = 3.6 + sin(aAlong * 12.0 + uTime * 1.4) * 0.14;
      p = vec3(cos(theta) * r, y, sin(theta) * r) + position;
    } else if (aKind < 1.5) {
      float r = 3.6 + cos(aAlong * 12.0 + uTime * 1.4) * 0.14;
      p = vec3(cos(theta + 3.14159) * r, y, sin(theta + 3.14159) * r) + position;
    } else if (aKind < 2.5) {
      vec3 a = vec3(cos(theta) * 3.5, y, sin(theta) * 3.5);
      vec3 b = vec3(cos(theta + 3.14159) * 3.5, y, sin(theta + 3.14159) * 3.5);
      p = mix(a, b, aSide);
      // Unpaired rungs gently separate while idle or before progress sweeps past them.
      float locked = uJob > 0.01 ? smoothstep(aAlong - 0.08, aAlong + 0.06, uProgress) : 1.0;
      float gap = mix(1.0 - smoothstep(0.0, 0.35, abs(aSide - 0.5)), 0.0, locked);
      p += vec3(cos(theta + 1.57) * gap * 0.9, sin(uTime * 2.0 + aAlong * 18.0) * gap * 0.45, sin(theta + 1.57) * gap * 0.9);
    } else {
      float drift = uTime * 0.25 + aSide * 6.283;
      p = position + vec3(sin(drift) * 0.7, cos(drift * 0.8) * 0.6, sin(drift * 0.6) * 0.7);
    }

    float scanPos = uJob > 0.01 ? uProgress : fract(uTime * 0.16);
    float scan = exp(-pow((aAlong - scanPos) * 10.0, 2.0));

    vec4 view = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * view;
    float dist = max(-view.z, 2.0);
    gl_PointSize = clamp(uPixels * aSize * (1.0 + scan * (0.55 + uJob * 0.65)) * 104.0 / dist, 2.2, 34.0);

    vKind = aKind;
    vScan = scan;
    vSeed = aSide;
    vDepth = smoothstep(52.0, 14.0, dist);
  }
`;

const fragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  varying float vKind;
  varying float vScan;
  varying float vDepth;
  varying float vSeed;

  void main() {
    float r = length(gl_PointCoord - 0.5) * 2.0;
    if (r > 1.0) discard;

    float core = exp(-r * r * 5.2);
    float soft = smoothstep(1.0, 0.02, r);
    float alpha = (uAdditive > 0.5 ? core * 0.95 + soft * soft * 0.58 : smoothstep(0.98, 0.2, r) * 0.95);

    vec3 col = uAccent;
    if (vKind > 0.5 && vKind < 1.5) col = uHot;
    else if (vKind >= 1.5 && vKind < 2.5) col = mix(uAccent, uHot, vSeed);
    else { col = mix(uAccent, uHot, step(0.5, vSeed)); alpha *= 0.45; }

    col = mix(col, uHot, vScan * 0.72);
    if (uAdditive > 0.5) col += vec3(0.55) * core * vScan;

    gl_FragColor = vec4(col, alpha * (0.48 + 0.52 * vDepth) * uOpacity);
    #include <colorspace_fragment>
  }
`;

const lineVertexShader = /* glsl */ `
  attribute float aAlong;
  attribute float aKind;
  uniform float uTime;
  uniform float uJob;
  uniform float uProgress;
  varying float vKind;
  varying float vScan;
  varying float vDepth;

  void main() {
    float spin = uTime * (0.42 + uJob * (0.55 + uProgress * 0.7));
    float y = (aAlong - 0.5) * 24.0;
    float theta = aAlong * 16.336 + spin;
    vec3 p;
    if (aKind < 0.5) p = vec3(cos(theta) * 3.6, y, sin(theta) * 3.6);
    else if (aKind < 1.5) p = vec3(cos(theta + 3.14159) * 3.6, y, sin(theta + 3.14159) * 3.6);
    else {
      float end = aKind - 2.0; // 0 or 1
      float a = theta + end * 3.14159;
      p = vec3(cos(a) * 3.5, y, sin(a) * 3.5);
    }
    vec4 view = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * view;
    float scanPos = uJob > 0.01 ? uProgress : fract(uTime * 0.16);
    vScan = exp(-pow((aAlong - scanPos) * 10.0, 2.0));
    vKind = aKind;
    vDepth = smoothstep(52.0, 14.0, -view.z);
  }
`;

const lineFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  varying float vKind;
  varying float vScan;
  varying float vDepth;

  void main() {
    vec3 col = vKind < 0.5 ? uAccent : vKind < 1.5 ? uHot : mix(uAccent, uHot, 0.5);
    float alpha = (0.68 + vScan * 0.55) * (0.48 + 0.52 * vDepth) * uOpacity;
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.96));
    #include <colorspace_fragment>
  }
`;

export default function HelixEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const jobSmooth = useRef(0);

  const { pointGeo, lineGeo, pointMat, lineMat } = useMemo(() => {
    const rng = mulberry32(2047);
    const pos = new Float32Array(TOTAL_POINTS * 3);
    const kind = new Float32Array(TOTAL_POINTS);
    const along = new Float32Array(TOTAL_POINTS);
    const side = new Float32Array(TOTAL_POINTS);
    const size = new Float32Array(TOTAL_POINTS);
    let idx = 0;

    // Twin sugar-phosphate backbones
    for (let i = 0; i < STRAND_POINTS; i++) {
      const strand = i % 2;
      const t = rng();
      const spread = (rng() * rng()) * 0.58;
      const a = rng() * Math.PI * 2;
      const b = rng() * Math.PI * 2;
      pos[idx * 3] = Math.cos(a) * Math.sin(b) * spread;
      pos[idx * 3 + 1] = (rng() - 0.5) * 0.35;
      pos[idx * 3 + 2] = Math.sin(a) * Math.sin(b) * spread;
      kind[idx] = strand;
      along[idx] = t;
      side[idx] = rng();
      size[idx] = 0.65 + (1 - spread / 0.58) * 1.15;
      idx++;
    }

    // Glowing base-pair rungs connecting opposite strands
    for (let r = 0; r < RUNGS; r++) {
      const t = (r + 0.5) / RUNGS;
      for (let d = 0; d < RUNG_DOTS; d++) {
        const s = d / (RUNG_DOTS - 1);
        kind[idx] = 2;
        along[idx] = t;
        side[idx] = s;
        size[idx] = 0.58 + (Math.abs(s - 0.5) < 0.08 ? 0.5 : 0.0);
        idx++;
      }
    }

    // Ambient nucleotides floating around the helix
    for (let i = 0; i < DUST_COUNT; i++) {
      const a = rng() * Math.PI * 2;
      const rad = 5.5 + rng() * 11;
      pos[idx * 3] = Math.cos(a) * rad;
      pos[idx * 3 + 1] = (rng() - 0.5) * HELIX_HEIGHT * 1.1;
      pos[idx * 3 + 2] = Math.sin(a) * rad;
      kind[idx] = 3;
      along[idx] = rng();
      side[idx] = rng();
      size[idx] = 0.4 + rng() * 0.85;
      idx++;
    }

    const pg = new THREE.BufferGeometry();
    pg.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    pg.setAttribute("aKind", new THREE.BufferAttribute(kind, 1));
    pg.setAttribute("aAlong", new THREE.BufferAttribute(along, 1));
    pg.setAttribute("aSide", new THREE.BufferAttribute(side, 1));
    pg.setAttribute("aSize", new THREE.BufferAttribute(size, 1));

    // Backbone ribbons + crisp rung struts in 1 LineSegments draw call
    const segs = 120;
    const lineCount = (segs * 2 + RUNGS) * 2;
    const lPos = new Float32Array(lineCount * 3);
    const lAlong = new Float32Array(lineCount);
    const lKind = new Float32Array(lineCount);
    let li = 0;
    for (let s = 0; s < 2; s++) {
      for (let i = 0; i < segs; i++) {
        lAlong[li] = i / segs; lKind[li] = s; li++;
        lAlong[li] = (i + 1) / segs; lKind[li] = s; li++;
      }
    }
    for (let r = 0; r < RUNGS; r++) {
      const t = (r + 0.5) / RUNGS;
      lAlong[li] = t; lKind[li] = 2; li++;
      lAlong[li] = t; lKind[li] = 3; li++;
    }
    const lg = new THREE.BufferGeometry();
    lg.setAttribute("position", new THREE.BufferAttribute(lPos, 3));
    lg.setAttribute("aAlong", new THREE.BufferAttribute(lAlong, 1));
    lg.setAttribute("aKind", new THREE.BufferAttribute(lKind, 1));

    // Touch unused constants so geometry stays synchronized
    void HELIX_RADIUS; void TURNS;

    const pm = new THREE.ShaderMaterial({
      vertexShader, fragmentShader, transparent: true, depthWrite: false,
      uniforms: {
        uTime: { value: 0 }, uPixels: { value: 1 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 1 }, uAdditive: { value: 1 },
      },
    });
    const lm = new THREE.ShaderMaterial({
      vertexShader: lineVertexShader, fragmentShader: lineFragmentShader, transparent: true, depthWrite: false,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.6 }, uAdditive: { value: 1 },
      },
    });
    return { pointGeo: pg, lineGeo: lg, pointMat: pm, lineMat: lm };
  }, []);

  useEffect(() => () => {
    pointGeo.dispose(); lineGeo.dispose(); pointMat.dispose(); lineMat.dispose();
  }, [pointGeo, lineGeo, pointMat, lineMat]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(pointMat, e);
    applyThemeUniforms(lineMat, e);
    invalidate();
  }, [env, pointMat, lineMat, version, invalidate]);

  useFrame(() => {
    const e = env.current, node = group.current;
    if (!node) return;
    applyThemeUniforms(pointMat, e);
    applyThemeUniforms(lineMat, e);
    followStage(node, e, 2.8, 0.7);

    const s = Math.max(0.7, Math.min(1.42, e.stage.scale * 1.28));
    node.scale.setScalar(e.calm ? s : THREE.MathUtils.lerp(node.scale.x, s, 1 - Math.exp(-e.rawStep * 3)));

    const rx = e.smoothPointer.y * 0.25;
    const rz = -0.58 + e.smoothPointer.x * 0.22;
    if (e.calm) node.rotation.set(0.12, 0.1, -0.58);
    else {
      const k = 1 - Math.exp(-e.rawStep * 2.5);
      node.rotation.x += (0.12 + rx - node.rotation.x) * k;
      node.rotation.z += (rz - node.rotation.z) * k;
      node.rotation.y += (e.smoothPointer.x * 0.35 - node.rotation.y) * k;
    }

    const goal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? goal : THREE.MathUtils.lerp(jobSmooth.current, goal, 1 - Math.exp(-e.rawStep * 2.8));
    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;

    pointMat.uniforms.uTime.value = e.time;
    pointMat.uniforms.uPixels.value = pointScale(e, e.look.additive ? 1.55 : 1.75);
    pointMat.uniforms.uJob.value = jobSmooth.current;
    pointMat.uniforms.uProgress.value = e.progress;
    pointMat.uniforms.uOpacity.value = (e.look.additive ? 1.0 : 0.95) * amp;

    lineMat.uniforms.uTime.value = e.time;
    lineMat.uniforms.uJob.value = jobSmooth.current;
    lineMat.uniforms.uProgress.value = e.progress;
    lineMat.uniforms.uOpacity.value = (e.look.additive ? 0.85 : 0.9) * amp;
  });

  return (
    <group ref={group} rotation={[0.12, 0.1, -0.58]}>
      <lineSegments geometry={lineGeo} material={lineMat} frustumCulled={false} />
      <points geometry={pointGeo} material={pointMat} frustumCulled={false} />
    </group>
  );
}
