// Sky lanterns: crafted 3D floating paper lanterns with glowing inner flames and rising embers.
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

const LANTERN_COUNT = 54;
const EMBER_COUNT = 180;
const RISE_SPAN = 34;

const lanternVertex = /* glsl */ `
  attribute vec4 aPos;  // x: xBase, y: yPhase (0..1), z: zDepth, w: scale
  attribute vec4 aAnim; // x: riseSpeed, y: swayPhase, z: spinSpeed, w: seed

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uPointer;

  varying vec2 vUv;
  varying vec3 vNormalView;
  varying vec3 vViewPos;
  varying float vSeed;
  varying float vDepth01;
  varying float vEdgeY;
  varying float vFlicker;

  void main() {
    vUv = uv;
    vSeed = aAnim.w;

    float depth01 = clamp((aPos.z + 18.0) / 26.0, 0.0, 1.0);
    vDepth01 = depth01;

    float runBoost = 1.0 + uRun * (0.95 + uProg * 1.9);
    float yNorm = fract(aPos.y + uTime * aAnim.x * runBoost / ${RISE_SPAN.toFixed(1)});
    float py = yNorm * ${RISE_SPAN.toFixed(1)} - ${RISE_SPAN.toFixed(1)} * 0.5;
    // Soft fade near bottom birth and high horizon exit.
    vEdgeY = smoothstep(0.0, 0.14, yNorm) * smoothstep(1.0, 0.84, yNorm);

    // Gentle breeze sway & ceremonial inward gathering while a job runs.
    float swayT = uTime * (0.55 + aAnim.w * 0.45) + aAnim.y * 6.28318;
    float squeeze = 1.0 - uRun * (0.14 + uProg * 0.24);
    float px = aPos.x * squeeze + sin(swayT) * (0.75 + 0.55 * depth01) + uPointer.x * (0.55 + depth01 * 2.1);
    float pz = aPos.z + cos(swayT * 0.8) * 0.5;
    py += -uPointer.y * (0.25 + depth01 * 1.0) + uRun * uProg * 1.8;

    // Gentle pendulum tilt and slow spin.
    float tiltZ = cos(swayT) * 0.11;
    float tiltX = sin(swayT * 0.7) * 0.07;
    float yaw = uTime * aAnim.z + aAnim.y * 6.28318;

    float cy = cos(yaw), sy = sin(yaw);
    float cz = cos(tiltZ), sz = sin(tiltZ);
    float cx = cos(tiltX), sx = sin(tiltX);

    vec3 p = position * aPos.w * (1.0 + uRun * 0.08 * uProg);
    vec3 n = normal;

    // Yaw around Y.
    p = vec3(p.x * cy + p.z * sy, p.y, -p.x * sy + p.z * cy);
    n = vec3(n.x * cy + n.z * sy, n.y, -n.x * sy + n.z * cy);
    // Tilt around Z.
    p = vec3(p.x * cz - p.y * sz, p.x * sz + p.y * cz, p.z);
    n = vec3(n.x * cz - n.y * sz, n.x * sz + n.y * cz, n.z);
    // Tilt around X.
    p = vec3(p.x, p.y * cx - p.z * sx, p.y * sx + p.z * cx);
    n = vec3(n.x, n.y * cx - n.z * sx, n.y * sx + n.z * cx);

    // Subtle organic candle flame flicker.
    vFlicker = 0.88 + 0.12 * sin(uTime * 6.4 + aAnim.w * 43.0) * sin(uTime * 2.7 + aAnim.y * 19.0);

    vec4 mvPos = modelViewMatrix * vec4(p + vec3(px, py, pz), 1.0);
    vViewPos = -mvPos.xyz;
    vNormalView = normalize(normalMatrix * n);
    gl_Position = projectionMatrix * mvPos;
  }
`;

const lanternFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uRun;
  uniform float uProg;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying vec2 vUv;
  varying vec3 vNormalView;
  varying vec3 vViewPos;
  varying float vSeed;
  varying float vDepth01;
  varying float vEdgeY;
  varying float vFlicker;

  void main() {
    vec3 V = normalize(vViewPos);
    vec3 N = normalize(gl_FrontFacing ? vNormalView : -vNormalView);
    float ndv = clamp(abs(dot(N, V)), 0.0, 1.0);
    float fresnel = pow(1.0 - ndv, 1.7);

    // vUv.y = 0 at open bottom rim, 1 at top crown.
    float h = clamp(vUv.y, 0.0, 1.0);

    // Subtle vertical bamboo ribs (8 ribs around) & horizontal paper seams.
    float ribPhase = abs(fract(vUv.x * 8.0) - 0.5) * 2.0;
    float rib = smoothstep(0.08, 0.0, 1.0 - ribPhase);
    float seam = smoothstep(0.035, 0.0, abs(fract(h * 4.0) - 0.5) - 0.45);
    float rimBand = 1.0 - smoothstep(0.035, 0.085, h);

    // Inner candle flame core blazes warm near bottom mouth, soft gradient up the shell.
    float innerGlow = pow(1.0 - h, 1.45) * (0.7 + 0.3 * ndv);
    float mouthCore = exp(-h * 5.2) * (0.85 + 0.25 * (gl_FrontFacing ? 0.4 : 1.0));
    float energy = (0.82 + uRun * (0.28 + uProg * 0.45)) * vFlicker;

    // Slight atmospheric haze based on depth plane.
    float depthAlpha = mix(0.45, 1.0, vDepth01);

    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      // Sculptural glowing paper shell without clipping to flat white blobs.
      vec3 shellCol = mix(uAccent * 0.85, uHot * 1.15, clamp(innerGlow * 0.92 + mouthCore * 0.55, 0.0, 1.0));
      col = shellCol * (1.0 - rib * 0.28) + uHot * mouthCore * 0.42 + uAccent * fresnel * 0.35;
      col *= (0.76 + 0.24 * vSeed) * energy;
      // Attenuated rim gives crisp bottom hoop silhouette.
      col = mix(col, uAccent * 0.55, rimBand * 0.55);
      float bodyAlpha = mix(0.24, 0.56, innerGlow) + fresnel * 0.34 + mouthCore * 0.34;
      alpha = clamp(bodyAlpha * (1.0 - seam * 0.16) * depthAlpha * vEdgeY * uOpacity, 0.0, 0.9);
    } else {
      // Daylight / apricot sky lanterns: rich shaded outer shell with crisp bamboo ribs & glowing hot heart.
      vec3 outerPaper = mix(uAccent * 0.72, uAccent * 0.95, ndv * 0.7 + (1.0 - h) * 0.3);
      vec3 warmHeart = mix(outerPaper, uHot * 1.08, clamp(innerGlow * 0.85 + mouthCore * 0.45, 0.0, 1.0));
      col = mix(warmHeart, uAccent * 0.38, clamp(rib * 0.48 + rimBand * 0.68 + seam * 0.2, 0.0, 1.0));
      col *= (0.9 + 0.14 * energy);
      float bodyAlpha = mix(0.76, 0.94, innerGlow * 0.5 + fresnel * 0.35 + rimBand * 0.25);
      alpha = clamp(bodyAlpha * depthAlpha * vEdgeY * uOpacity, 0.0, 0.95);
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const emberVertex = /* glsl */ `
  attribute vec4 aSeed; // x: speed, y: phase, z: size, w: depth01
  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uPointer;

  varying float vFade;

  void main() {
    float boost = 1.0 + uRun * (0.9 + uProg * 1.6);
    float yNorm = fract(aSeed.y + uTime * aSeed.x * boost / ${RISE_SPAN.toFixed(1)});
    float py = yNorm * ${RISE_SPAN.toFixed(1)} - ${RISE_SPAN.toFixed(1)} * 0.5;
    float squeeze = 1.0 - uRun * (0.12 + uProg * 0.2);

    vec3 p = vec3(
      position.x * squeeze + sin(uTime * 1.1 + aSeed.y * 37.0) * 1.2 + uPointer.x * (0.5 + aSeed.w * 2.0),
      py - uPointer.y * (0.2 + aSeed.w * 0.9),
      position.z
    );

    float twinkle = 0.45 + 0.55 * sin(uTime * 4.5 + aSeed.y * 61.0);
    vFade = smoothstep(0.0, 0.15, yNorm) * smoothstep(1.0, 0.82, yNorm) * twinkle * mix(0.45, 1.0, aSeed.w);

    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;
    gl_PointSize = clamp(aSeed.z * uPixels * (36.0 / max(10.0, -mvPos.z)), 1.4, 12.0);
  }
`;

const emberFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vFade;

  void main() {
    float d = length(gl_PointCoord - 0.5);
    float core = smoothstep(0.5, 0.0, d);
    core = core * core;
    vec3 col = mix(uAccent, uHot * 1.15, 0.72);
    if (uAdditive < 0.5) col *= 0.88;
    float alpha = core * vFade * uOpacity * 0.72;
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

function createLanternGeometry(): THREE.LatheGeometry {
  // Crafted tapered paper sky lantern profile with open bottom rim & gently rounded crown.
  const pts: THREE.Vector2[] = [
    new THREE.Vector2(0.34, -0.78), // bottom bamboo rim hoop
    new THREE.Vector2(0.37, -0.68),
    new THREE.Vector2(0.48, -0.34),
    new THREE.Vector2(0.59, 0.05),  // widest belly
    new THREE.Vector2(0.62, 0.36),  // soft rounded shoulder
    new THREE.Vector2(0.56, 0.6),
    new THREE.Vector2(0.42, 0.76),
    new THREE.Vector2(0.22, 0.84),
    new THREE.Vector2(0.02, 0.86),  // closed top crown (leaves tiny vent feel)
  ];
  const geo = new THREE.LatheGeometry(pts, 16);
  geo.computeVertexNormals();
  return geo;
}

export default function LanternsEffect({ env, fade, version }: EffectProps) {
  const groupRef = useRef<THREE.Group>(null);

  const resources = useMemo(() => {
    const rand = mulberry32(7321);

    const lanternGeo = createLanternGeometry();
    const aPos = new Float32Array(LANTERN_COUNT * 4);
    const aAnim = new Float32Array(LANTERN_COUNT * 4);

    for (let i = 0; i < LANTERN_COUNT; i++) {
      // Stagger cleanly across near, mid, and far depth planes.
      const layer = rand();
      const z =
        layer < 0.36
          ? -18 + rand() * 7.5
          : layer < 0.76
            ? -10.5 + rand() * 10.5
            : 0.5 + rand() * 7.5;
      const depth01 = (z + 18) / 26;

      // Wide spread for desktop with solid presence near center for narrow screens.
      const spreadX = layer < 0.36 ? 48 : layer < 0.76 ? 34 : 24;
      const bias = rand() < 0.36 ? (rand() * 2 - 1) * 0.45 : rand() * 2 - 1;
      const x = bias * spreadX * 0.52;

      // Evenly stratified vertical phases so calm frame looks gracefully balanced.
      const yPhase = (i + rand() * 0.7) / LANTERN_COUNT;
      const scale = (0.72 + rand() * 0.58) * (0.85 + depth01 * 0.42);

      aPos[i * 4] = x;
      aPos[i * 4 + 1] = yPhase;
      aPos[i * 4 + 2] = z;
      aPos[i * 4 + 3] = scale;

      aAnim[i * 4] = 0.85 + rand() * 1.45;
      aAnim[i * 4 + 1] = rand();
      aAnim[i * 4 + 2] = (rand() - 0.5) * 0.38;
      aAnim[i * 4 + 3] = rand();
    }

    lanternGeo.setAttribute("aPos", new THREE.InstancedBufferAttribute(aPos, 4));
    lanternGeo.setAttribute("aAnim", new THREE.InstancedBufferAttribute(aAnim, 4));

    const lanternMat = new THREE.ShaderMaterial({
      vertexShader: lanternVertex,
      fragmentShader: lanternFragment,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    const emberGeo = new THREE.BufferGeometry();
    const ePos = new Float32Array(EMBER_COUNT * 3);
    const eSeed = new Float32Array(EMBER_COUNT * 4);
    for (let i = 0; i < EMBER_COUNT; i++) {
      const z = -17 + rand() * 25;
      ePos[i * 3] = (rand() * 2 - 1) * 24;
      ePos[i * 3 + 1] = 0;
      ePos[i * 3 + 2] = z;

      eSeed[i * 4] = 1.6 + rand() * 2.8;
      eSeed[i * 4 + 1] = rand();
      eSeed[i * 4 + 2] = 1.1 + rand() * 1.9;
      eSeed[i * 4 + 3] = (z + 17) / 25;
    }
    emberGeo.setAttribute("position", new THREE.BufferAttribute(ePos, 3));
    emberGeo.setAttribute("aSeed", new THREE.BufferAttribute(eSeed, 4));

    const emberMat = new THREE.ShaderMaterial({
      vertexShader: emberVertex,
      fragmentShader: emberFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { lanternGeo, lanternMat, emberGeo, emberMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.lanternGeo.dispose();
      resources.lanternMat.dispose();
      resources.emberGeo.dispose();
      resources.emberMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.lanternMat, e);
    applyThemeUniforms(resources.emberMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;
    const px = e.calm ? 0 : e.smoothPointer.x;
    const py = e.calm ? 0 : e.smoothPointer.y;

    applyThemeUniforms(resources.lanternMat, e);
    applyThemeUniforms(resources.emberMat, e);

    const lU = resources.lanternMat.uniforms;
    lU.uTime.value = e.time;
    lU.uRun.value = run;
    lU.uProg.value = e.progress;
    lU.uPointer.value.set(px, py);
    lU.uOpacity.value = f * strength * (additive ? 0.94 : 0.92);

    const eU = resources.emberMat.uniforms;
    eU.uTime.value = e.time;
    eU.uRun.value = run;
    eU.uProg.value = e.progress;
    eU.uPointer.value.set(px, py);
    eU.uPixels.value = pointScale(e, 1.45);
    eU.uOpacity.value = f * strength * (additive ? 0.78 : 0.62);

    if (groupRef.current) {
      groupRef.current.rotation.y = e.calm ? 0 : px * 0.08;
    }
  });

  return (
    <group ref={groupRef}>
      <points
        geometry={resources.emberGeo}
        material={resources.emberMat}
        frustumCulled={false}
      />
      <instancedMesh
        args={[resources.lanternGeo, resources.lanternMat, LANTERN_COUNT]}
        frustumCulled={false}
      />
    </group>
  );
}
