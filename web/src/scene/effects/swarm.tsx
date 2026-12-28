// Butterflies: sculpted 3D flapping flock following magnetic pointer currents with wing dust.
import { useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import {
  applyThemeUniforms,
  mulberry32,
  pointScale,
  strengthAlpha,
  type EffectProps,
} from "../shared";

const BUTTERFLY_COUNT = 76;
const DUST_COUNT = 160;

// Analytical 3D flock flight path shared for exact tangent orientation and wing dust trails.
const GLSL_FLIGHT = /* glsl */ `
  vec3 flockPos(float t, vec4 aOrb, vec4 aBio, float run, float prog, vec2 target) {
    float ph = aOrb.w * 6.283185;
    float tight = 1.0 - run * (0.28 + prog * 0.36);

    float rx = aOrb.x * tight;
    float ry = aOrb.y * tight;
    float rz = aOrb.z;

    // Sweeping 3D figure-8 / Lissajous ribbon.
    vec3 p;
    p.x = sin(t * aBio.x + ph) * rx + cos(t * 0.55 + ph * 1.4) * 1.8 * tight;
    p.y = sin(t * aBio.x * 2.0 + ph * 0.85) * ry * 0.62 + cos(t * 0.72 + ph * 1.9) * ry * 0.38;
    p.z = cos(t * aBio.x * 0.8 + ph * 1.3) * rz - 1.5;

    // Magnetic attraction toward the pointer (stronger for leaders, gentler for trailing flock).
    float follow = mix(0.28, 0.86, aBio.z) * (1.0 - run * 0.55);
    p.x += target.x * follow;
    p.y += target.y * follow;

    // Tight glowing spiral around stage center while a job runs.
    if (run > 0.01) {
      float swirlA = t * (1.2 + prog * 1.45) + ph;
      float swirlR = mix(7.2, 3.0, prog) * (0.65 + aBio.z * 0.65);
      vec3 spiral = vec3(
        cos(swirlA) * swirlR * 1.25,
        sin(swirlA * 1.25 + ph) * swirlR * 0.58,
        sin(swirlA) * 5.2 - 1.0
      );
      p = mix(p, spiral, run * (0.35 + prog * 0.55));
    }

    return p;
  }
`;

const butterflyVertex = /* glsl */ `
  ${GLSL_FLIGHT}
  attribute vec4 aOrb;   // x: rx, y: ry, z: rz, w: phase
  attribute vec4 aBio;   // x: orbitSpeed, y: flapFreq, z: followWeight, w: scale
  attribute vec2 aWing;  // x: side (-1 left, 0 body, +1 right), y: chord (0 spine .. 1 wingtip)
  attribute vec2 aWuv;   // wing-local UV (0..1 span, 0..1 head-to-tail)

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uTarget;

  varying vec2 vWuv;
  varying float vSide;
  varying float vChord;
  varying float vSeed;
  varying float vBank;
  varying float vDepth01;

  void main() {
    vWuv = aWuv;
    vSide = aWing.x;
    vChord = aWing.y;
    vSeed = aOrb.w;

    float speedBoost = 1.0 + uRun * (0.65 + uProg * 1.45);
    float t = uTime * speedBoost;

    vec3 p0 = flockPos(t, aOrb, aBio, uRun, uProg, uTarget);
    vec3 p1 = flockPos(t + 0.045, aOrb, aBio, uRun, uProg, uTarget);
    vec3 fwd = normalize(p1 - p0 + vec3(0.0001, 0.0, 0.0));
    vec3 worldUp = vec3(0.0, 1.0, 0.0);
    vec3 right = normalize(cross(fwd, worldUp) + vec3(0.0001, 0.0, 0.0));
    vec3 up = normalize(cross(right, fwd));

    // Organic wing flap hinged along spine with slight tip flex lag.
    float flapPhase = t * aBio.y * (1.0 + uRun * (0.4 + uProg * 0.7)) + aOrb.w * 28.0;
    float baseAngle = sin(flapPhase) * 1.18 + 0.16;
    float flexLag = sin(flapPhase - 0.55) * 0.28 * aWing.y * aWing.y;
    float angle = (baseAngle + flexLag) * abs(aWing.x);

    vec3 local = position * aBio.w;
    if (abs(aWing.x) > 0.5) {
      float side = sign(aWing.x);
      float xAbs = abs(local.x);
      float cs = cos(angle), sn = sin(angle);
      local.x = side * (xAbs * cs);
      local.y += xAbs * sn;
    }

    // Orient butterfly along flight tangent (+Z forward in local wing coordinates).
    vec3 worldPos = p0 + right * local.x + up * local.y + fwd * local.z;
    vBank = sin(flapPhase) * 0.5 + 0.5;
    vDepth01 = clamp((p0.z + 12.0) / 22.0, 0.0, 1.0);

    gl_Position = projectionMatrix * modelViewMatrix * vec4(worldPos, 1.0);
  }
`;

const butterflyFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uRun;
  uniform float uProg;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying vec2 vWuv;
  varying float vSide;
  varying float vChord;
  varying float vSeed;
  varying float vBank;
  varying float vDepth01;

  void main() {
    bool isBody = abs(vSide) < 0.2;
    vec3 col;
    float alpha;

    if (isBody) {
      col = uAdditive > 0.5 ? uHot * 0.95 : uAccent * 0.35;
      alpha = (uAdditive > 0.5 ? 0.72 : 0.92) * uOpacity;
    } else {
      // Delicate radial wing veins branching from the spine root.
      float fanAngle = atan(vWuv.y - 0.48, max(0.02, vWuv.x));
      float veinWave = abs(sin(fanAngle * 7.5 + vWuv.x * 2.1));
      float vein = smoothstep(0.18, 0.0, veinWave) * smoothstep(0.05, 0.25, vWuv.x);

      // Crisp wing margin border and glowing hind/fore eyespot.
      float outerEdge = smoothstep(0.76, 0.97, vWuv.x);
      float eyeDist = length((vWuv - vec2(0.68, 0.66)) * vec2(1.0, 1.35));
      float eyeSpot = smoothstep(0.16, 0.05, eyeDist);

      float tipMix = clamp(vWuv.x * 0.72 + eyeSpot * 0.75 + vBank * 0.2 + uRun * uProg * 0.25, 0.0, 1.0);
      float depthFade = mix(0.45, 1.0, vDepth01);

      if (uAdditive > 0.5) {
        // Luminous gossamer wings with bright iridescent veins & eyespots.
        col = mix(uAccent * 0.88, uHot * 1.22, tipMix);
        col = mix(col, uHot * 1.35, clamp(vein * 0.42 + outerEdge * 0.52, 0.0, 1.0));
        col *= (0.78 + 0.28 * vSeed);
        float membrane = mix(0.28, 0.58, vWuv.x);
        alpha = clamp((membrane + vein * 0.28 + outerEdge * 0.32 + eyeSpot * 0.3) * depthFade * uOpacity, 0.0, 0.88);
      } else {
        // Rich ink-painted wings with darker margins & vibrant hot eyespots on light themes.
        vec3 base = mix(uAccent * 0.85, uHot * 1.02, clamp(vWuv.x * 0.65 + eyeSpot * 0.85, 0.0, 1.0));
        col = mix(base, uAccent * 0.32, clamp(outerEdge * 0.75 + vein * 0.45, 0.0, 1.0));
        alpha = clamp(mix(0.68, 0.94, vWuv.x * 0.5 + outerEdge * 0.4 + vein * 0.2) * depthFade * uOpacity, 0.0, 0.95);
      }
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const dustVertex = /* glsl */ `
  ${GLSL_FLIGHT}
  attribute vec4 aOrb;
  attribute vec4 aBio;
  attribute float aLag;

  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uTarget;

  varying float vFade;

  void main() {
    float speedBoost = 1.0 + uRun * (0.65 + uProg * 1.45);
    float t = uTime * speedBoost - aLag;
    vec3 p = flockPos(t, aOrb, aBio, uRun, uProg, uTarget);
    // Slight gentle scatter drift behind the wingbeats.
    p.x += sin(uTime * 1.7 + aLag * 19.0) * 0.35;
    p.y += cos(uTime * 1.3 + aLag * 23.0) * 0.28;

    vFade = smoothstep(2.2, 0.0, aLag) * (0.55 + 0.45 * sin(uTime * 3.8 + aOrb.w * 47.0));
    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;
    gl_PointSize = clamp((1.0 + aBio.w * 1.1) * uPixels * (32.0 / max(10.0, -mvPos.z)), 1.2, 11.0);
  }
`;

const dustFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vFade;

  void main() {
    float d = length(gl_PointCoord - 0.5);
    float s = smoothstep(0.5, 0.0, d);
    s = s * s;
    vec3 col = mix(uAccent, uHot, 0.6);
    if (uAdditive < 0.5) col *= 0.8;
    float alpha = s * vFade * uOpacity * 0.55;
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

function createButterflyGeometry(): THREE.BufferGeometry {
  const positions: number[] = [];
  const wings: number[] = [];
  const wuvs: number[] = [];

  const pushTri = (
    p0: [number, number, number],
    p1: [number, number, number],
    p2: [number, number, number],
    w0: [number, number],
    w1: [number, number],
    w2: [number, number],
    uv0: [number, number],
    uv1: [number, number],
    uv2: [number, number],
  ) => {
    positions.push(...p0, ...p1, ...p2);
    wings.push(...w0, ...w1, ...w2);
    wuvs.push(...uv0, ...uv1, ...uv2);
  };

  for (const side of [-1, 1]) {
    // Graceful upper forewing fan (4 curved segments).
    const fore: Array<[number, number, number, number, number]> = [
      [0.03 * side, 0.0, 0.14, 0.0, 0.52],
      [0.36 * side, 0.03, 0.56, 0.45, 0.92],
      [0.82 * side, 0.06, 0.48, 0.88, 0.98],
      [1.04 * side, 0.03, 0.22, 1.0, 0.72],
      [0.74 * side, 0.0, -0.02, 0.76, 0.46],
      [0.14 * side, -0.01, -0.04, 0.14, 0.42],
    ];
    for (let i = 1; i < fore.length - 1; i++) {
      const a = fore[0], b = fore[i], c = fore[i + 1];
      pushTri(
        [a[0], a[1], a[2]], [b[0], b[1], b[2]], [c[0], c[1], c[2]],
        [side, a[3]], [side, b[3]], [side, c[3]],
        [a[3], a[4]], [b[3], b[4]], [c[3], c[4]],
      );
    }

    // Rounded lower hindwing lobe.
    const hind: Array<[number, number, number, number, number]> = [
      [0.03 * side, 0.0, -0.02, 0.0, 0.44],
      [0.58 * side, -0.01, -0.08, 0.64, 0.42],
      [0.7 * side, -0.03, -0.34, 0.82, 0.22],
      [0.44 * side, -0.03, -0.64, 0.56, 0.06],
      [0.16 * side, -0.02, -0.58, 0.2, 0.08],
      [0.04 * side, -0.01, -0.3, 0.04, 0.24],
    ];
    for (let i = 1; i < hind.length - 1; i++) {
      const a = hind[0], b = hind[i], c = hind[i + 1];
      pushTri(
        [a[0], a[1], a[2]], [b[0], b[1], b[2]], [c[0], c[1], c[2]],
        [side, a[3]], [side, b[3]], [side, c[3]],
        [a[3], a[4]], [b[3], b[4]], [c[3], c[4]],
      );
    }
  }

  // Slender central thorax/body diamond needle.
  pushTri([-0.035, 0.01, 0.04], [0.035, 0.01, 0.04], [0, 0.02, 0.32], [0, 0], [0, 0], [0, 0], [0, 0.5], [0, 0.5], [0, 1]);
  pushTri([0.035, 0.01, 0.04], [-0.035, 0.01, 0.04], [0, 0.0, -0.44], [0, 0], [0, 0], [0, 0], [0, 0.5], [0, 0.5], [0, 0]);

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute("aWing", new THREE.Float32BufferAttribute(wings, 2));
  geo.setAttribute("aWuv", new THREE.Float32BufferAttribute(wuvs, 2));
  geo.computeVertexNormals();
  return geo;
}

export default function SwarmEffect({ env, fade, version }: EffectProps) {
  const targetRef = useRef({ x: 0, y: 0 });

  const resources = useMemo(() => {
    const rand = mulberry32(5503);

    const bGeo = createButterflyGeometry();
    const aOrb = new Float32Array(BUTTERFLY_COUNT * 4);
    const aBio = new Float32Array(BUTTERFLY_COUNT * 4);

    for (let i = 0; i < BUTTERFLY_COUNT; i++) {
      const rx = 5.5 + rand() * 10.5;
      const ry = 3.2 + rand() * 5.8;
      const rz = 3.8 + rand() * 6.5;
      const phase = (i / BUTTERFLY_COUNT) * 0.92 + rand() * 0.08;

      aOrb[i * 4] = rx;
      aOrb[i * 4 + 1] = ry;
      aOrb[i * 4 + 2] = rz;
      aOrb[i * 4 + 3] = phase;

      aBio[i * 4] = 0.28 + rand() * 0.24;     // orbit speed
      aBio[i * 4 + 1] = 8.5 + rand() * 5.5;   // flap frequency
      aBio[i * 4 + 2] = rand();               // pointer follow responsiveness
      aBio[i * 4 + 3] = 0.58 + rand() * 0.62; // butterfly scale
    }

    bGeo.setAttribute("aOrb", new THREE.InstancedBufferAttribute(aOrb, 4));
    bGeo.setAttribute("aBio", new THREE.InstancedBufferAttribute(aBio, 4));

    const bMat = new THREE.ShaderMaterial({
      vertexShader: butterflyVertex,
      fragmentShader: butterflyFragment,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uTarget: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    // Iridescent wing dust trailing behind sampled butterflies.
    const dGeo = new THREE.BufferGeometry();
    const dPos = new Float32Array(DUST_COUNT * 3);
    const dOrb = new Float32Array(DUST_COUNT * 4);
    const dBio = new Float32Array(DUST_COUNT * 4);
    const dLag = new Float32Array(DUST_COUNT);

    for (let i = 0; i < DUST_COUNT; i++) {
      const b = Math.floor(rand() * BUTTERFLY_COUNT);
      dOrb[i * 4] = aOrb[b * 4];
      dOrb[i * 4 + 1] = aOrb[b * 4 + 1];
      dOrb[i * 4 + 2] = aOrb[b * 4 + 2];
      dOrb[i * 4 + 3] = aOrb[b * 4 + 3];

      dBio[i * 4] = aBio[b * 4];
      dBio[i * 4 + 1] = aBio[b * 4 + 1];
      dBio[i * 4 + 2] = aBio[b * 4 + 2];
      dBio[i * 4 + 3] = rand();

      dLag[i] = 0.08 + rand() * 2.1;
    }
    dGeo.setAttribute("position", new THREE.BufferAttribute(dPos, 3));
    dGeo.setAttribute("aOrb", new THREE.BufferAttribute(dOrb, 4));
    dGeo.setAttribute("aBio", new THREE.BufferAttribute(dBio, 4));
    dGeo.setAttribute("aLag", new THREE.BufferAttribute(dLag, 1));

    const dMat = new THREE.ShaderMaterial({
      vertexShader: dustVertex,
      fragmentShader: dustFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uTarget: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { bGeo, bMat, dGeo, dMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.bGeo.dispose();
      resources.bMat.dispose();
      resources.dGeo.dispose();
      resources.dMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.bMat, e);
    applyThemeUniforms(resources.dMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;

    applyThemeUniforms(resources.bMat, e);
    applyThemeUniforms(resources.dMat, e);

    // Map normalized pointer directly into focal plane world coordinates for strong following.
    targetRef.current.x = e.calm ? 0 : e.smoothPointer.x * (e.viewport.width * 0.36);
    targetRef.current.y = e.calm ? 0 : -e.smoothPointer.y * (e.viewport.height * 0.32);

    const bU = resources.bMat.uniforms;
    bU.uTime.value = e.time;
    bU.uRun.value = run;
    bU.uProg.value = e.progress;
    bU.uTarget.value.set(targetRef.current.x, targetRef.current.y);
    bU.uOpacity.value = f * strength * (additive ? 0.94 : 0.94);

    const dU = resources.dMat.uniforms;
    dU.uTime.value = e.time;
    dU.uRun.value = run;
    dU.uProg.value = e.progress;
    dU.uTarget.value.set(targetRef.current.x, targetRef.current.y);
    dU.uPixels.value = pointScale(e, 1.35);
    dU.uOpacity.value = f * strength * (additive ? 0.72 : 0.52);
  });

  return (
    <group>
      <points
        geometry={resources.dGeo}
        material={resources.dMat}
        frustumCulled={false}
      />
      <instancedMesh
        args={[resources.bGeo, resources.bMat, BUTTERFLY_COUNT]}
        frustumCulled={false}
      />
    </group>
  );
}
