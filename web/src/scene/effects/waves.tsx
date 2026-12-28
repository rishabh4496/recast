// Ocean waves: lush undulating 3D point surface with Gerstner swells and delicate contour lines.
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

const COLS = 104;
const ROWS = 68;
const CONTOUR_ROWS = 18;
const SURFACE_W = 56;
const SURFACE_D = 38;

// Shared Gerstner wave displacement so points and contour lines lock perfectly together.
const GLSL_OCEAN_WAVE = /* glsl */ `
  vec4 oceanWave(vec2 xz, float t, float run, float prog) {
    float amp = 1.0 + run * (0.45 + prog * 0.65);
    vec2 p = xz;
    float y = 0.0;
    float crest = 0.0;

    // 4 directional trochoidal swells for organic layered ocean motion.
    vec2 d1 = normalize(vec2(0.86, 0.51));
    float ph1 = dot(p, d1) * 0.24 - t * 1.12;
    float s1 = sin(ph1), c1 = cos(ph1);
    p.x += d1.x * c1 * 0.55 * amp;
    p.y += d1.y * c1 * 0.55 * amp;
    y += s1 * 1.45 * amp;
    crest += smoothstep(0.25, 1.0, s1) * 0.55;

    vec2 d2 = normalize(vec2(-0.62, 0.78));
    float ph2 = dot(p, d2) * 0.36 - t * 1.48;
    float s2 = sin(ph2), c2 = cos(ph2);
    p.x += d2.x * c2 * 0.34 * amp;
    p.y += d2.y * c2 * 0.34 * amp;
    y += s2 * 0.85 * amp;
    crest += smoothstep(0.3, 1.0, s2) * 0.35;

    vec2 d3 = normalize(vec2(0.18, -0.98));
    float ph3 = dot(p, d3) * 0.58 - t * 2.05;
    float s3 = sin(ph3);
    y += s3 * 0.38 * amp;
    crest += smoothstep(0.45, 1.0, s3) * 0.2;

    vec2 d4 = normalize(vec2(-0.94, -0.34));
    float ph4 = dot(p, d4) * 0.84 - t * 2.65;
    y += sin(ph4) * 0.16 * amp;

    // Synchronized glowing crest wave sweeping across the surface tied to job progress.
    if (run > 0.01) {
      float sweepX = mix(-26.0, 26.0, prog);
      float pulse = exp(-pow((xz.x - sweepX) * 0.22, 2.0));
      y += pulse * 1.65 * run;
      crest += pulse * 1.15 * run;
    }

    return vec4(p.x, y, p.y, clamp(crest, 0.0, 1.4));
  }
`;

const pointsVertex = /* glsl */ `
  ${GLSL_OCEAN_WAVE}
  attribute vec2 aGrid; // x: u (0..1), y: v (0..1)
  attribute float aJitter;

  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;

  varying float vCrest;
  varying float vFade;
  varying float vSparkle;
  varying float vHeight;

  void main() {
    vec4 w = oceanWave(position.xz, uTime, uRun, uProg);
    vec3 displaced = vec3(w.x, w.y, w.z);
    vCrest = w.w;
    vHeight = clamp((w.y + 2.4) / 5.2, 0.0, 1.0);

    // Horizon fade at far edge + soft side vignette so the sea melts into the sky.
    float edgeX = smoothstep(0.0, 0.14, aGrid.x) * smoothstep(1.0, 0.86, aGrid.x);
    float edgeZ = smoothstep(0.0, 0.22, aGrid.y) * smoothstep(1.0, 0.9, aGrid.y);
    vFade = edgeX * edgeZ;

    vSparkle = smoothstep(0.62, 1.0, sin(uTime * 3.1 + aJitter * 62.831) * 0.5 + 0.5) * smoothstep(0.42, 1.0, vCrest);

    vec4 mvPos = modelViewMatrix * vec4(displaced, 1.0);
    gl_Position = projectionMatrix * mvPos;

    float depthSize = 112.0 / max(10.0, -mvPos.z);
    float crestSize = 1.15 + vCrest * 0.78 + vSparkle * 0.95;
    gl_PointSize = clamp(uPixels * depthSize * crestSize * (0.95 + aJitter * 0.38), 2.2, 19.0);
  }
`;

const pointsFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vCrest;
  varying float vFade;
  varying float vSparkle;
  varying float vHeight;

  void main() {
    vec2 p = gl_PointCoord - 0.5;
    float d = length(p);
    float disc = smoothstep(0.5, 0.12, d);
    float core = smoothstep(0.28, 0.0, d);

    float hotMix = clamp(smoothstep(0.32, 1.15, vCrest) * 0.85 + vSparkle * 0.65, 0.0, 1.0);
    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      col = mix(uAccent * (0.7 + 0.35 * vHeight), uHot * 1.25, hotMix);
      alpha = (disc * 0.58 + core * 0.42) * mix(0.36, 0.98, clamp(vCrest, 0.0, 1.0)) * vFade * uOpacity;
    } else {
      // Rich deep ink troughs and vibrant hot crest highlights on light themes.
      vec3 trough = uAccent * 0.62;
      col = mix(trough, uHot * 0.98, hotMix);
      alpha = disc * mix(0.46, 0.95, clamp(vCrest * 0.8 + vHeight * 0.35, 0.0, 1.0)) * vFade * uOpacity;
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const contourVertex = /* glsl */ `
  ${GLSL_OCEAN_WAVE}
  attribute vec2 aGrid;

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;

  varying float vCrest;
  varying float vFade;

  void main() {
    vec4 w = oceanWave(position.xz, uTime, uRun, uProg);
    vCrest = w.w;
    float edgeX = smoothstep(0.0, 0.16, aGrid.x) * smoothstep(1.0, 0.84, aGrid.x);
    float edgeZ = smoothstep(0.0, 0.24, aGrid.y) * smoothstep(1.0, 0.9, aGrid.y);
    vFade = edgeX * edgeZ;

    gl_Position = projectionMatrix * modelViewMatrix * vec4(w.x, w.y - 0.04, w.z, 1.0);
  }
`;

const contourFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vCrest;
  varying float vFade;

  void main() {
    vec3 col = mix(uAccent, uHot, clamp(vCrest * 0.72, 0.0, 1.0));
    if (uAdditive < 0.5) col *= 0.78;
    float alpha = mix(0.18, 0.62, clamp(vCrest, 0.0, 1.0)) * vFade * uOpacity;
    if (alpha < 0.006) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function WavesEffect({ env, fade, version }: EffectProps) {
  const groupRef = useRef<THREE.Group>(null);

  const resources = useMemo(() => {
    const rand = mulberry32(2833);

    // Main undulating point grid.
    const count = COLS * ROWS;
    const pos = new Float32Array(count * 3);
    const grid = new Float32Array(count * 2);
    const jitter = new Float32Array(count);

    let k = 0;
    for (let r = 0; r < ROWS; r++) {
      const v = r / (ROWS - 1);
      const z = -SURFACE_D * 0.5 + v * SURFACE_D;
      for (let c = 0; c < COLS; c++) {
        const u = c / (COLS - 1);
        const x = -SURFACE_W * 0.5 + u * SURFACE_W;
        pos[k * 3] = x + (rand() - 0.5) * 0.14;
        pos[k * 3 + 1] = 0;
        pos[k * 3 + 2] = z + (rand() - 0.5) * 0.14;
        grid[k * 2] = u;
        grid[k * 2 + 1] = v;
        jitter[k] = rand();
        k++;
      }
    }

    const pointGeo = new THREE.BufferGeometry();
    pointGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    pointGeo.setAttribute("aGrid", new THREE.BufferAttribute(grid, 2));
    pointGeo.setAttribute("aJitter", new THREE.BufferAttribute(jitter, 1));

    const pointMat = new THREE.ShaderMaterial({
      vertexShader: pointsVertex,
      fragmentShader: pointsFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    // Subtle horizontal contour overlay lines aligned to the exact same wave equations.
    const segCount = CONTOUR_ROWS * (COLS - 1);
    const linePos = new Float32Array(segCount * 6);
    const lineGrid = new Float32Array(segCount * 4);
    let lp = 0;
    let lg = 0;
    for (let cr = 0; cr < CONTOUR_ROWS; cr++) {
      const v = (cr + 0.5) / CONTOUR_ROWS;
      const z = -SURFACE_D * 0.5 + v * SURFACE_D;
      for (let c = 0; c < COLS - 1; c++) {
        const u0 = c / (COLS - 1);
        const u1 = (c + 1) / (COLS - 1);
        linePos[lp++] = -SURFACE_W * 0.5 + u0 * SURFACE_W;
        linePos[lp++] = 0;
        linePos[lp++] = z;
        linePos[lp++] = -SURFACE_W * 0.5 + u1 * SURFACE_W;
        linePos[lp++] = 0;
        linePos[lp++] = z;

        lineGrid[lg++] = u0;
        lineGrid[lg++] = v;
        lineGrid[lg++] = u1;
        lineGrid[lg++] = v;
      }
    }

    const lineGeo = new THREE.BufferGeometry();
    lineGeo.setAttribute("position", new THREE.BufferAttribute(linePos, 3));
    lineGeo.setAttribute("aGrid", new THREE.BufferAttribute(lineGrid, 2));

    const lineMat = new THREE.ShaderMaterial({
      vertexShader: contourVertex,
      fragmentShader: contourFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { pointGeo, pointMat, lineGeo, lineMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.pointGeo.dispose();
      resources.pointMat.dispose();
      resources.lineGeo.dispose();
      resources.lineMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.pointMat, e);
    applyThemeUniforms(resources.lineMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;

    applyThemeUniforms(resources.pointMat, e);
    applyThemeUniforms(resources.lineMat, e);

    const pU = resources.pointMat.uniforms;
    pU.uTime.value = e.time;
    pU.uRun.value = run;
    pU.uProg.value = e.progress;
    pU.uPixels.value = pointScale(e, 2.35);
    pU.uOpacity.value = f * strength * (additive ? 1.0 : 0.95);

    const lU = resources.lineMat.uniforms;
    lU.uTime.value = e.time;
    lU.uRun.value = run;
    lU.uProg.value = e.progress;
    lU.uOpacity.value = f * strength * (additive ? 0.9 : 0.82);

    if (groupRef.current) {
      // Tilted perspective horizon view; pointer rocks the sea gently.
      const px = e.calm ? 0 : e.smoothPointer.x;
      const py = e.calm ? 0 : e.smoothPointer.y;
      groupRef.current.position.set(0, -3.2 + py * 0.65, -2.5);
      groupRef.current.rotation.x = 0.28 + py * 0.12;
      groupRef.current.rotation.y = px * 0.14;
      groupRef.current.rotation.z = -px * 0.085;
    }
  });

  return (
    <group ref={groupRef} position={[0, -3.2, -2.5]} rotation={[0.28, 0, 0]}>
      <lineSegments
        geometry={resources.lineGeo}
        material={resources.lineMat}
        frustumCulled={false}
      />
      <points
        geometry={resources.pointGeo}
        material={resources.pointMat}
        frustumCulled={false}
      />
    </group>
  );
}
