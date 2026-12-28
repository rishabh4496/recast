// Fireworks: celebratory 3D aerial bursts with ballistic trails, glitter tips, and shockwave rings.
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

const SHELL_COUNT = 6;
const SPARKS_PER_SHELL = 300;
const TRAIL_PER_SHELL = 26;
const GLITTER_PER_SHELL = 56;
const POINTS_PER_SHELL = SPARKS_PER_SHELL + TRAIL_PER_SHELL + GLITTER_PER_SHELL;
const TOTAL_POINTS = SHELL_COUNT * POINTS_PER_SHELL;
const CYCLE = 4.6;
const LAUNCH_END = 0.25;

// Six distinct aerial positions & staggered phases so t = 0 (calm mode!) shows rich mid-bloom bursts.
const SHELL_LAYOUT = [
  { x: -6.8, y: 3.4, z: -2.5, phase: 0.44, kind: 0, scale: 1.05 }, // peak chrysanthemum
  { x: 6.4, y: 4.1, z: -4.8, phase: 0.56, kind: 1, scale: 1.12 },  // golden drooping willow
  { x: 0.2, y: 5.2, z: -7.5, phase: 0.36, kind: 2, scale: 1.2 },   // expanding Saturn ring
  { x: -2.8, y: -1.1, z: 1.2, phase: 0.19, kind: 0, scale: 0.9 },  // climbing comet trail
  { x: 3.6, y: -0.2, z: 2.0, phase: 0.68, kind: 3, scale: 0.96 },  // double concentric bloom
  { x: -10.5, y: 0.4, z: -9.0, phase: 0.82, kind: 1, scale: 1.0 }, // lingering deep willow
];

const sparkVertex = /* glsl */ `
  attribute vec4 aOrigin; // x, y, z burst origin, w: cycle phase offset (0..1)
  attribute vec4 aVel;    // x, y, z normalized launch/burst direction, w: speed
  attribute vec4 aMeta;   // x: role (0 spark, 1 trail, 2 glitter), y: shellScale, z: size, w: seed

  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;

  varying float vAlpha;
  varying float vHeat;
  varying float vRole;
  varying float vSparkle;

  void main() {
    float cadence = 1.0 + uRun * (0.48 + uProg * 1.25);
    float raw = uTime * cadence / ${CYCLE.toFixed(1)} + aOrigin.w;
    float cycleId = floor(raw);
    float u = fract(raw);
    float role = aMeta.x;
    vRole = role;

    // Slight deterministic drift across repeat launches so fireworks feel fresh each cycle.
    float jx = sin(cycleId * 12.9898 + aOrigin.w * 43.1) * 1.35;
    float jy = cos(cycleId * 78.233 + aOrigin.w * 19.7) * 0.75;
    vec3 origin = aOrigin.xyz + vec3(jx, jy, 0.0);
    vec3 startPos = vec3(origin.x - sin(aOrigin.w * 21.0) * 1.4, origin.y - 12.5, origin.z);

    float richScale = aMeta.y * (1.0 + uRun * (0.12 + uProg * 0.3));
    vec3 p = origin;
    float alpha = 0.0;
    float heat = 0.5;
    float sparkle = 1.0;
    float ptSize = aMeta.z;

    if (role > 0.5 && role < 1.5) {
      // Rising comet trail sparks.
      float lag = aMeta.w * 0.095;
      float lt = clamp((u - lag) / ${LAUNCH_END.toFixed(2)}, 0.0, 1.0);
      if (u < ${LAUNCH_END.toFixed(2)} + 0.05) {
        p = mix(startPos, origin, 1.0 - pow(1.0 - lt, 1.8));
        p.x += sin(lt * 7.0 + aOrigin.w * 12.0) * 0.25;
        float tailFade = smoothstep(${LAUNCH_END.toFixed(2)} + 0.04, ${LAUNCH_END.toFixed(2)} - 0.02, u);
        alpha = (1.0 - aMeta.w * 0.92) * smoothstep(0.0, 0.04, u) * tailFade;
        heat = 0.95 - aMeta.w * 0.45;
        ptSize *= mix(2.2, 0.9, aMeta.w);
      }
    } else if (u >= ${LAUNCH_END.toFixed(2)}) {
      // Post-burst ballistic expansion with exponential air drag + gravity droop.
      float bt = (u - ${LAUNCH_END.toFixed(2)}) / (1.0 - ${LAUNCH_END.toFixed(2)});
      float isGlitter = step(1.5, role);

      float drag = isGlitter > 0.5 ? 2.4 : 2.95;
      float expand = (1.0 - exp(-drag * bt * 2.15)) * aVel.w * richScale * 4.6;
      float gravity = isGlitter > 0.5 ? 5.6 : 4.2;
      float droop = 0.5 * gravity * bt * bt * richScale;

      p = origin + aVel.xyz * expand;
      p.y -= droop;

      if (isGlitter > 0.5) {
        // Secondary crackling glitter tips flash late in bloom.
        float gate = smoothstep(0.18, 0.42, bt) * smoothstep(0.98, 0.58, bt);
        float crack = smoothstep(0.2, 0.95, sin(uTime * 34.0 + aMeta.w * 197.0) * 0.5 + 0.5);
        sparkle = 0.35 + 0.65 * crack;
        alpha = gate * sparkle * 0.95;
        heat = 0.85 + 0.15 * crack;
        ptSize *= 1.35 * (0.7 + 0.5 * crack);
      } else {
        // Core starburst sparks cool from white-hot into vivid accent/hot trails.
        float fadeOut = smoothstep(1.0, 0.25, bt);
        float twinkle = 0.72 + 0.28 * sin(uTime * 19.0 + aMeta.w * 113.0);
        alpha = smoothstep(0.0, 0.035, bt) * fadeOut * twinkle;
        heat = clamp(1.0 - bt * 0.92 + (aMeta.w > 0.62 ? 0.32 : 0.0), 0.0, 1.0);
        ptSize *= mix(1.55, 0.82, bt);
      }
    }

    vAlpha = alpha * (1.0 + uRun * uProg * 0.18);
    vHeat = heat;
    vSparkle = sparkle;

    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;
    gl_PointSize = alpha > 0.005
      ? clamp(ptSize * uPixels * (54.0 / max(10.0, -mvPos.z)), 2.2, 28.0)
      : 0.0;
  }
`;

const sparkFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vAlpha;
  varying float vHeat;
  varying float vRole;
  varying float vSparkle;

  void main() {
    if (vAlpha < 0.008) discard;
    float d = length(gl_PointCoord - 0.5) * 2.0;
    if (d > 1.0) discard;

    float core = exp(-d * d * 11.0);
    float halo = exp(-d * d * 3.1);
    float shape = core * 0.88 + halo * 0.42;

    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      col = mix(uAccent * 0.95, uHot * 1.3, clamp(vHeat * 0.88 + core * 0.32, 0.0, 1.0));
      alpha = clamp(shape * vAlpha * uOpacity, 0.0, 0.95);
    } else {
      // Rich crisp pigment sparks on light themes.
      vec3 deep = mix(uAccent * 0.68, uHot * 0.98, clamp(vHeat * 0.85, 0.0, 1.0));
      col = mix(deep, uHot * 1.1, core * 0.45 * vSparkle);
      alpha = clamp((smoothstep(0.95, 0.2, d) * 0.8 + core * 0.3) * vAlpha * uOpacity, 0.0, 0.95);
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const ringVertex = /* glsl */ `
  attribute vec4 aOrigin; // x, y, z, phase
  attribute float aScale;

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;

  varying vec2 vUv;
  varying float vLife;

  void main() {
    vUv = uv;
    float cadence = 1.0 + uRun * (0.48 + uProg * 1.25);
    float raw = uTime * cadence / ${CYCLE.toFixed(1)} + aOrigin.w;
    float cycleId = floor(raw);
    float u = fract(raw);

    float bt = (u - ${LAUNCH_END.toFixed(2)}) / (1.0 - ${LAUNCH_END.toFixed(2)});
    vLife = u >= ${LAUNCH_END.toFixed(2)} ? bt : -1.0;

    float jx = sin(cycleId * 12.9898 + aOrigin.w * 43.1) * 1.35;
    float jy = cos(cycleId * 78.233 + aOrigin.w * 19.7) * 0.75;
    vec3 origin = aOrigin.xyz + vec3(jx, jy, 0.0);

    float radius = max(0.01, (0.45 + pow(max(bt, 0.0), 0.62) * 5.8) * aScale * (1.0 + uRun * uProg * 0.24));
    vec3 viewRight = vec3(modelViewMatrix[0][0], modelViewMatrix[1][0], modelViewMatrix[2][0]);
    vec3 viewUp = vec3(modelViewMatrix[0][1], modelViewMatrix[1][1], modelViewMatrix[2][1]);
    vec3 worldPos = origin + (viewRight * position.x + viewUp * position.y) * radius * 2.0;

    gl_Position = projectionMatrix * modelViewMatrix * vec4(worldPos, 1.0);
  }
`;

const ringFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying vec2 vUv;
  varying float vLife;

  void main() {
    if (vLife < 0.0 || vLife > 0.72) discard;
    float d = length(vUv - 0.5) * 2.0;

    // Brief central burst flash + expanding delicate shockwave halo ring.
    float flash = exp(-d * d * 7.5) * exp(-vLife * 14.0);
    float ringPos = 0.22 + vLife * 0.92;
    float ring = exp(-pow((d - ringPos) * 11.5, 2.0)) * smoothstep(0.68, 0.08, vLife);

    vec3 col = mix(uAccent, uHot * 1.2, clamp(flash * 1.2 + (1.0 - vLife) * 0.5, 0.0, 1.0));
    float strength = (flash * 0.55 + ring * 0.26) * (uAdditive > 0.5 ? 1.0 : 0.72);
    float alpha = clamp(strength * uOpacity, 0.0, 0.7);
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function FireworksEffect({ env, fade, version }: EffectProps) {
  const groupRef = useRef<THREE.Group>(null);

  const resources = useMemo(() => {
    const rand = mulberry32(8419);

    const pGeo = new THREE.BufferGeometry();
    const pos = new Float32Array(TOTAL_POINTS * 3);
    const aOrigin = new Float32Array(TOTAL_POINTS * 4);
    const aVel = new Float32Array(TOTAL_POINTS * 4);
    const aMeta = new Float32Array(TOTAL_POINTS * 4);

    let k = 0;
    for (let s = 0; s < SHELL_COUNT; s++) {
      const shell = SHELL_LAYOUT[s];

      // 1. Primary burst sparks (chrysanthemum / willow / Saturn ring / double shell).
      for (let i = 0; i < SPARKS_PER_SHELL; i++) {
        // Fibonacci-ish jittered unit sphere direction.
        const u = rand() * 2 - 1;
        const theta = rand() * Math.PI * 2;
        const rPlanar = Math.sqrt(Math.max(0, 1 - u * u));
        let dx = Math.cos(theta) * rPlanar;
        let dy = u;
        let dz = Math.sin(theta) * rPlanar;
        let speed = 0.85 + rand() * 0.35;

        if (shell.kind === 1) {
          // Graceful drooping willow: longer arching trails.
          speed = 0.65 + rand() * 0.65;
        } else if (shell.kind === 2 && i < SPARKS_PER_SHELL * 0.62) {
          // Tilted Saturn ring equatorial band.
          const a = (i / (SPARKS_PER_SHELL * 0.62)) * Math.PI * 2;
          dx = Math.cos(a);
          dy = Math.sin(a) * 0.34 + (rand() - 0.5) * 0.08;
          dz = Math.sin(a) * 0.94;
          speed = 1.05 + rand() * 0.14;
        } else if (shell.kind === 3 && i >= SPARKS_PER_SHELL * 0.58) {
          // Inner concentric core burst.
          speed = 0.45 + rand() * 0.18;
        }

        aOrigin[k * 4] = shell.x;
        aOrigin[k * 4 + 1] = shell.y;
        aOrigin[k * 4 + 2] = shell.z;
        aOrigin[k * 4 + 3] = shell.phase;

        aVel[k * 4] = dx;
        aVel[k * 4 + 1] = dy;
        aVel[k * 4 + 2] = dz;
        aVel[k * 4 + 3] = speed;

        aMeta[k * 4] = 0; // spark
        aMeta[k * 4 + 1] = shell.scale;
        aMeta[k * 4 + 2] = 2.0 + rand() * 2.1;
        aMeta[k * 4 + 3] = rand();
        k++;
      }

      // 2. Rising launch comet trail sparks.
      for (let i = 0; i < TRAIL_PER_SHELL; i++) {
        aOrigin[k * 4] = shell.x;
        aOrigin[k * 4 + 1] = shell.y;
        aOrigin[k * 4 + 2] = shell.z;
        aOrigin[k * 4 + 3] = shell.phase;

        aVel[k * 4] = 0;
        aVel[k * 4 + 1] = 1;
        aVel[k * 4 + 2] = 0;
        aVel[k * 4 + 3] = 1;

        aMeta[k * 4] = 1; // trail
        aMeta[k * 4 + 1] = shell.scale;
        aMeta[k * 4 + 2] = 1.8 + rand() * 1.6;
        aMeta[k * 4 + 3] = i / Math.max(1, TRAIL_PER_SHELL - 1);
        k++;
      }

      // 3. Secondary crackling glitter tips.
      for (let i = 0; i < GLITTER_PER_SHELL; i++) {
        const u = rand() * 2 - 1;
        const theta = rand() * Math.PI * 2;
        const rPlanar = Math.sqrt(Math.max(0, 1 - u * u));
        aOrigin[k * 4] = shell.x;
        aOrigin[k * 4 + 1] = shell.y;
        aOrigin[k * 4 + 2] = shell.z;
        aOrigin[k * 4 + 3] = shell.phase;

        aVel[k * 4] = Math.cos(theta) * rPlanar;
        aVel[k * 4 + 1] = u;
        aVel[k * 4 + 2] = Math.sin(theta) * rPlanar;
        aVel[k * 4 + 3] = 0.72 + rand() * 0.56;

        aMeta[k * 4] = 2; // glitter
        aMeta[k * 4 + 1] = shell.scale;
        aMeta[k * 4 + 2] = 2.6 + rand() * 2.1;
        aMeta[k * 4 + 3] = rand();
        k++;
      }
    }

    pGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    pGeo.setAttribute("aOrigin", new THREE.BufferAttribute(aOrigin, 4));
    pGeo.setAttribute("aVel", new THREE.BufferAttribute(aVel, 4));
    pGeo.setAttribute("aMeta", new THREE.BufferAttribute(aMeta, 4));

    const pMat = new THREE.ShaderMaterial({
      vertexShader: sparkVertex,
      fragmentShader: sparkFragment,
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

    // Subtle expanding shockwave / flash ring per shell.
    const rGeo = new THREE.PlaneGeometry(1, 1);
    const rOrigin = new Float32Array(SHELL_COUNT * 4);
    const rScale = new Float32Array(SHELL_COUNT);
    for (let s = 0; s < SHELL_COUNT; s++) {
      const shell = SHELL_LAYOUT[s];
      rOrigin[s * 4] = shell.x;
      rOrigin[s * 4 + 1] = shell.y;
      rOrigin[s * 4 + 2] = shell.z;
      rOrigin[s * 4 + 3] = shell.phase;
      rScale[s] = shell.scale;
    }
    rGeo.setAttribute("aOrigin", new THREE.InstancedBufferAttribute(rOrigin, 4));
    rGeo.setAttribute("aScale", new THREE.InstancedBufferAttribute(rScale, 1));

    const rMat = new THREE.ShaderMaterial({
      vertexShader: ringVertex,
      fragmentShader: ringFragment,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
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

    return { pGeo, pMat, rGeo, rMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.pGeo.dispose();
      resources.pMat.dispose();
      resources.rGeo.dispose();
      resources.rMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.pMat, e);
    applyThemeUniforms(resources.rMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;

    applyThemeUniforms(resources.pMat, e);
    applyThemeUniforms(resources.rMat, e);

    const pU = resources.pMat.uniforms;
    pU.uTime.value = e.time;
    pU.uRun.value = run;
    pU.uProg.value = e.progress;
    pU.uPixels.value = pointScale(e, 2.05);
    pU.uOpacity.value = f * strength * (additive ? 1.0 : 0.95);

    const rU = resources.rMat.uniforms;
    rU.uTime.value = e.time;
    rU.uRun.value = run;
    rU.uProg.value = e.progress;
    rU.uOpacity.value = f * strength * (additive ? 0.85 : 0.65);

    if (groupRef.current) {
      const px = e.calm ? 0 : e.smoothPointer.x;
      const py = e.calm ? 0 : e.smoothPointer.y;
      groupRef.current.rotation.y = px * 0.14;
      groupRef.current.rotation.x = py * 0.08;
    }
  });

  return (
    <group ref={groupRef}>
      <instancedMesh
        args={[resources.rGeo, resources.rMat, SHELL_COUNT]}
        frustumCulled={false}
      />
      <points
        geometry={resources.pGeo}
        material={resources.pMat}
        frustumCulled={false}
      />
    </group>
  );
}
