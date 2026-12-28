// Code rain: 3D depth-layered vertical columns of glowing geometric glyphs and rain mist.
import { useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import {
  applyThemeUniforms,
  GLSL_HASH,
  mulberry32,
  pointScale,
  strengthAlpha,
  type EffectProps,
} from "../shared";

const COLUMN_COUNT = 130;
const MIST_COUNT = 220;

const columnVertex = /* glsl */ `
  attribute vec4 aCol;   // x: xPos, y: zPos, z: width, w: height
  attribute vec4 aAnim;  // x: speed, y: phase, z: seed, w: depth01 (0 far .. 1 near)

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uPointer;

  varying vec2 vUv;
  varying float vSpeed;
  varying float vPhase;
  varying float vSeed;
  varying float vDepth;
  varying float vGlow;
  varying float vCells;

  void main() {
    vUv = uv;
    vCells = aCol.w / (aCol.z * 1.25); // glyphs keep their shape whatever the column's size
    vSpeed = aAnim.x;
    vPhase = aAnim.y;
    vSeed = aAnim.z;
    vDepth = aAnim.w;

    float runBoost = uRun * (0.35 + uProg * 0.65);
    // Tighten columns slightly inward toward center stage while a job runs.
    float squeeze = 1.0 - uRun * (0.14 + uProg * 0.22);
    float px = aCol.x * squeeze + uPointer.x * (0.55 + vDepth * 2.1);
    float py = uPointer.y * -(0.25 + vDepth * 1.1);
    float pz = aCol.y;

    float width = aCol.z * (1.0 + uRun * 0.14 * (0.5 + uProg * 0.5));
    float height = aCol.w * (1.0 + runBoost * 0.18);

    vec3 local = vec3(position.x * width, position.y * height, 0.0);
    // Subtle perspective sway along Y so columns breathe as a living curtain.
    local.x += sin(uTime * (0.45 + vSeed * 0.3) + vPhase * 6.2831 + position.y * 2.0) * 0.06;

    vGlow = 0.72 + 0.28 * sin(uTime * 1.6 + vSeed * 31.7) + runBoost * 0.55;

    vec4 mvPos = modelViewMatrix * vec4(px + local.x, py + local.y, pz, 1.0);
    gl_Position = projectionMatrix * mvPos;
  }
`;

const columnFragment = /* glsl */ `
  ${GLSL_HASH}
  uniform float uTime;
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uRun;
  uniform float uProg;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying vec2 vUv;
  varying float vSpeed;
  varying float vPhase;
  varying float vSeed;
  varying float vDepth;
  varying float vGlow;
  varying float vCells;

  // Stylized geometric light-glyph built from crisp SDF bars and dots inside a cell.
  float glyph(vec2 cellUv, float id) {
    float r0 = hash11(id * 1.37 + 0.1);
    float r1 = hash11(id * 3.13 + 1.7);
    float r2 = hash11(id * 5.71 + 4.3);

    vec2 p = cellUv - 0.5;
    float d = 0.0;

    // Horizontal top/mid/bottom bars and vertical spines give a crisp futuristic code look.
    float barTop = step(abs(p.y - 0.24), 0.075) * step(abs(p.x), 0.28 * (0.65 + r0 * 0.35));
    float barMid = step(abs(p.y), 0.075) * step(abs(p.x - (r1 - 0.5) * 0.16), 0.24);
    float barBot = step(abs(p.y + 0.24), 0.075) * step(abs(p.x), 0.26 * (0.6 + r2 * 0.4));
    float spineL = step(abs(p.x + 0.2), 0.07) * step(abs(p.y), 0.31);
    float spineR = step(abs(p.x - 0.2), 0.07) * step(abs(p.y), 0.31);
    float coreDot = 1.0 - smoothstep(0.11, 0.18, length(p));

    if (r0 > 0.25) d = max(d, barTop);
    if (r1 > 0.3) d = max(d, barMid);
    if (r2 > 0.28) d = max(d, barBot);
    if (r0 + r2 > 0.9) d = max(d, spineL);
    if (r1 + r0 > 1.05) d = max(d, spineR);
    if (r1 > 0.62) d = max(d, coreDot);

    // Keep slight interior padding so glyphs never fuse into a solid rectangle.
    float pad = smoothstep(0.5, 0.36, abs(p.x)) * smoothstep(0.5, 0.36, abs(p.y));
    return d * pad;
  }

  void main() {
    float speed = vSpeed * (1.0 + uRun * (1.15 + uProg * 2.1));
    float cells = floor(vCells);
    float flow = uTime * speed + vPhase * 4.0;

    // Leading head moves downward (1 -> 0) and loops seamlessly with a quiet gap.
    float head = 1.0 - fract(flow * 0.22 + vPhase);
    float distBehind = fract(vUv.y - head);
    // Short glowing head + long exponentially decaying vertical trail.
    float trailLen = 0.42 + 0.24 * vSeed + uRun * 0.16;
    float inTrail = 1.0 - smoothstep(0.0, trailLen, distBehind);
    float headSpark = exp(-distBehind * 28.0) * smoothstep(0.0, 0.01, distBehind);
    float headCore = exp(-distBehind * 64.0) * smoothstep(0.0, 0.008, distBehind);

    // Edge fade at top and bottom of each column strip.
    float endFade = smoothstep(0.0, 0.12, vUv.y) * smoothstep(1.0, 0.88, vUv.y);

    // Quantize vertical coordinate into glyph cells scrolling gently downward.
    float rowCoord = vUv.y * cells + flow * 0.45;
    float rowIdx = floor(rowCoord);
    vec2 cellUv = vec2(vUv.x, fract(rowCoord));

    // Flicker glyph identity occasionally as it travels.
    float flip = floor(uTime * (2.4 + vSeed * 2.6) + rowIdx * 0.17 + vPhase * 11.0);
    float g = glyph(cellUv, rowIdx + vSeed * 107.0 + flip * 0.37);

    // Smooth central vertical light streak behind glyphs.
    float dx = abs(vUv.x - 0.5) * 2.0;
    float beam = exp(-dx * dx * 5.2);
    float wideHaze = exp(-dx * dx * 1.9);

    float depthAlpha = mix(0.28, 0.92, vDepth);
    float mask = (g * 1.15 + beam * 0.05) * inTrail + wideHaze * headSpark * 0.25 + beam * headCore * 0.4;
    float alpha = mask * endFade * depthAlpha * uOpacity;

    // Color ramp: deep accent tail -> bright accent glyphs -> hot core head.
    float hotMix = clamp(headSpark * 0.88 + headCore * 0.55 + uRun * uProg * 0.22 * inTrail, 0.0, 1.0);
    vec3 col;
    if (uAdditive > 0.5) {
      col = mix(uAccent * 0.95, uHot * 1.25, hotMix);
      // Soft atmospheric roll-off keeps stacked columns luminous without clipping to flat white.
      col *= (0.72 + 0.34 * vGlow);
      alpha = clamp(alpha * 0.76, 0.0, 0.92);
    } else {
      // Rich high-contrast ink on light backgrounds.
      vec3 deepInk = mix(uAccent * 0.55, uAccent, 0.45 + 0.4 * vDepth);
      col = mix(deepInk, uHot * 0.92, hotMix);
      alpha = clamp(alpha * 1.08, 0.0, 0.95);
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const mistVertex = /* glsl */ `
  attribute vec4 aSeed; // x: speed, y: phase, z: size, w: depth01
  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uPointer;

  varying float vDepth;
  varying float vTwinkle;

  void main() {
    vDepth = aSeed.w;
    float speed = aSeed.x * (1.0 + uRun * (1.2 + uProg * 1.8));
    float squeeze = 1.0 - uRun * (0.12 + uProg * 0.18);

    vec3 p = position;
    p.x = p.x * squeeze + uPointer.x * (0.45 + vDepth * 2.3);
    p.y = mod(p.y - uTime * speed + 16.0, 32.0) - 16.0 + uPointer.y * -(0.2 + vDepth * 0.9);
    p.x += sin(uTime * 0.5 + aSeed.y * 6.2831) * 0.28;

    vTwinkle = 0.55 + 0.45 * sin(uTime * 2.4 + aSeed.y * 41.0);

    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;
    gl_PointSize = clamp(aSeed.z * uPixels * (36.0 / max(8.0, -mvPos.z)) * (1.0 + uRun * 0.25), 1.5, 22.0);
  }
`;

const mistFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vDepth;
  varying float vTwinkle;

  void main() {
    vec2 p = gl_PointCoord - 0.5;
    // Slight vertical streak feel for falling rain mist motes.
    p.x *= 1.5;
    float d = length(p);
    float falloff = smoothstep(0.5, 0.0, d);
    falloff *= falloff;
    vec3 col = mix(uAccent, uHot, smoothstep(0.45, 1.0, vTwinkle) * 0.55);
    if (uAdditive < 0.5) col *= 0.72;
    float alpha = falloff * vTwinkle * mix(0.18, 0.52, vDepth) * uOpacity;
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function RainEffect({ env, fade, version }: EffectProps) {
  const groupRef = useRef<THREE.Group>(null);
  const pointerTmp = useRef({ x: 0, y: 0 });

  const resources = useMemo(() => {
    const rand = mulberry32(4109);

    // Column plane geometry shared by all instanced rain columns.
    const colGeo = new THREE.PlaneGeometry(1, 1, 1, 1);
    const aCol = new Float32Array(COLUMN_COUNT * 4);
    const aAnim = new Float32Array(COLUMN_COUNT * 4);

    for (let i = 0; i < COLUMN_COUNT; i++) {
      // Three distinct depth planes: far (0), mid (1), near (2).
      const layerRoll = rand();
      const layer = layerRoll < 0.38 ? 0 : layerRoll < 0.78 ? 1 : 2;
      const z =
        layer === 0
          ? -18 + rand() * 7.5
          : layer === 1
            ? -9.5 + rand() * 9.0
            : 1.0 + rand() * 8.5;
      const depth01 = (z + 18) / 27.5;

      // Spread generously in X so both narrow mobile and wide desktop stay lush.
      // Slightly denser near center so narrow viewports always have dramatic rain.
      const spreadX = layer === 0 ? 54 : layer === 1 ? 42 : 30;
      const xBias = rand() < 0.32 ? (rand() * 2 - 1) * 0.42 : (rand() * 2 - 1);
      const x = xBias * spreadX * 0.55;

      const width = (0.62 + rand() * 0.38) * (0.78 + depth01 * 0.65);
      const height = (15.0 + rand() * 14.0) * (0.95 + (1 - depth01) * 0.55);

      const speed = (0.55 + rand() * 1.1) * (0.7 + depth01 * 0.65);
      const phase = rand();
      const seed = rand();

      const idx = i * 4;
      aCol[idx] = x;
      aCol[idx + 1] = z;
      aCol[idx + 2] = width;
      aCol[idx + 3] = height;

      aAnim[idx] = speed;
      aAnim[idx + 1] = phase;
      aAnim[idx + 2] = seed;
      aAnim[idx + 3] = depth01;
    }

    colGeo.setAttribute("aCol", new THREE.InstancedBufferAttribute(aCol, 4));
    colGeo.setAttribute("aAnim", new THREE.InstancedBufferAttribute(aAnim, 4));

    const colMat = new THREE.ShaderMaterial({
      vertexShader: columnVertex,
      fragmentShader: columnFragment,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    // Subtle atmospheric falling mist points across the same depth volume.
    const mistGeo = new THREE.BufferGeometry();
    const mistPos = new Float32Array(MIST_COUNT * 3);
    const mistSeed = new Float32Array(MIST_COUNT * 4);
    for (let i = 0; i < MIST_COUNT; i++) {
      const z = -17 + rand() * 26;
      mistPos[i * 3] = (rand() * 2 - 1) * 26;
      mistPos[i * 3 + 1] = (rand() * 2 - 1) * 16;
      mistPos[i * 3 + 2] = z;

      mistSeed[i * 4] = 1.6 + rand() * 3.8;
      mistSeed[i * 4 + 1] = rand();
      mistSeed[i * 4 + 2] = 0.9 + rand() * 1.6;
      mistSeed[i * 4 + 3] = (z + 17) / 26;
    }
    mistGeo.setAttribute("position", new THREE.BufferAttribute(mistPos, 3));
    mistGeo.setAttribute("aSeed", new THREE.BufferAttribute(mistSeed, 4));

    const mistMat = new THREE.ShaderMaterial({
      vertexShader: mistVertex,
      fragmentShader: mistFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { colGeo, colMat, mistGeo, mistMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.colGeo.dispose();
      resources.colMat.dispose();
      resources.mistGeo.dispose();
      resources.mistMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.colMat, e);
    applyThemeUniforms(resources.mistMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;

    applyThemeUniforms(resources.colMat, e);
    applyThemeUniforms(resources.mistMat, e);

    pointerTmp.current.x = e.calm ? 0 : e.smoothPointer.x;
    pointerTmp.current.y = e.calm ? 0 : e.smoothPointer.y;

    const colU = resources.colMat.uniforms;
    colU.uTime.value = e.time;
    colU.uRun.value = run;
    colU.uProg.value = e.progress;
    colU.uPointer.value.set(pointerTmp.current.x, pointerTmp.current.y);
    colU.uOpacity.value = f * strength * (additive ? 0.92 : 0.78);

    const mistU = resources.mistMat.uniforms;
    mistU.uTime.value = e.time;
    mistU.uRun.value = run;
    mistU.uProg.value = e.progress;
    mistU.uPointer.value.set(pointerTmp.current.x, pointerTmp.current.y);
    mistU.uPixels.value = pointScale(e, 1.35);
    mistU.uOpacity.value = f * strength * (additive ? 0.65 : 0.45);

    if (groupRef.current) {
      // Subtle horizontal yaw/tilt toward pointer for true 3D curtain feel.
      groupRef.current.rotation.y = e.calm ? -0.05 : -pointerTmp.current.x * 0.14;
      groupRef.current.rotation.x = e.calm ? 0.02 : pointerTmp.current.y * 0.07;
    }
  });

  return (
    <group ref={groupRef}>
      <instancedMesh
        args={[resources.colGeo, resources.colMat, COLUMN_COUNT]}
        frustumCulled={false}
      />
      <points
        geometry={resources.mistGeo}
        material={resources.mistMat}
        frustumCulled={false}
      />
    </group>
  );
}
