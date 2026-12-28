// Galaxy: a tilted 3D logarithmic spiral disk of 9,000 stars, glowing core bulge, nebula wisps,
// and deep background field stars. Pulls tighter and spins faster while a job runs.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, followStage, mulberry32, pointScale, strengthAlpha, type EffectProps } from "../shared";

const STAR_COUNT = 9000;
const ARMS = 4;

const vertexShader = /* glsl */ `
  attribute float aRadius;
  attribute float aAngle;
  attribute float aHeight;
  attribute float aSize;
  attribute float aMix;
  attribute float aPhase;
  uniform float uTime;
  uniform float uPixels;
  uniform float uJob;
  uniform float uProgress;
  varying float vMix;
  varying float vTwinkle;
  varying float vCore;
  varying float vDepth;

  void main() {
    float rNorm = clamp(aRadius / 18.0, 0.0, 1.0);
    // Tighter gravitational pull toward core as job progresses.
    float pull = mix(1.0, 0.62 + 0.25 * (1.0 - uProgress), uJob);
    float r = aRadius * pull;

    // Differential Keplerian spin: inner stars orbit faster than outer arms.
    float spinSpeed = (0.14 + 0.42 / (rNorm + 0.22)) * (1.0 + uJob * (0.9 + uProgress * 1.4));
    float angle = aAngle - uTime * spinSpeed * 0.45;
    float warp = sin(angle * 2.0 + uTime * 0.35) * rNorm * 0.55;

    vec3 p = vec3(
      cos(angle) * r,
      aHeight * (1.0 - 0.35 * uJob) + warp,
      sin(angle) * r
    );

    // Subtle 3D breathing bulge along the arms.
    float pulse = sin(rNorm * 10.0 - uTime * (1.4 + uJob * 2.2) + aPhase * 6.283) * 0.08 * (1.0 + uJob * 1.6);
    p *= 1.0 + pulse * (1.0 - rNorm * 0.4);

    vec4 view = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * view;
    float dist = max(-view.z, 2.0);
    gl_PointSize = clamp(uPixels * aSize * (1.0 + (1.0 - rNorm) * 0.72) * 68.0 / dist, 1.4, 30.0);

    vMix = aMix;
    vCore = exp(-rNorm * rNorm * 7.0);
    vTwinkle = 0.72 + 0.28 * sin(uTime * (1.8 + aPhase * 2.4) + aPhase * 31.4);
    vDepth = smoothstep(58.0, 12.0, dist);
  }
`;

const fragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  varying float vMix;
  varying float vTwinkle;
  varying float vCore;
  varying float vDepth;

  void main() {
    vec2 d = gl_PointCoord - 0.5;
    float r = length(d) * 2.0;
    if (r > 1.0) discard;

    float core = exp(-r * r * 6.0);
    float halo = smoothstep(1.0, 0.0, r);
    halo *= halo;
    float shape = uAdditive > 0.5
      ? core * 0.9 + halo * 0.45
      : smoothstep(0.95, 0.25, r) * 0.85 + core * 0.45;

    vec3 col = mix(uAccent, uHot, clamp(vMix * 0.78 + vCore * 0.65, 0.0, 1.0));
    if (uAdditive > 0.5) {
      col += vec3(1.0) * core * vCore * 0.45;
    } else {
      col = mix(col, col * 0.62, smoothstep(0.5, 0.95, r) * 0.35);
    }

    float alpha = shape * vTwinkle * (0.35 + 0.65 * vDepth) * uOpacity;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const dustVertexShader = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const dustFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uTime;
  uniform float uOpacity;
  uniform float uAdditive;
  varying vec2 vUv;

  void main() {
    vec2 p = (vUv - 0.5) * 2.0;
    float r = length(p);
    if (r > 1.0) discard;
    float ang = atan(p.y, p.x);
    float spiral = sin(ang * 4.0 + r * 8.5 + uTime * 0.22);
    float arms = smoothstep(-0.3, 0.9, spiral);
    float falloff = exp(-r * r * 3.8);
    float core = exp(-r * r * 14.0);
    float alpha = (arms * falloff * 0.55 + core * 0.85) * uOpacity;
    vec3 col = mix(uAccent, uHot, clamp(core * 0.9 + (1.0 - r) * 0.35, 0.0, 1.0));
    if (uAdditive < 0.5) alpha *= 0.65;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function GalaxyEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const jobSmooth = useRef(0);

  const { geometry, dustGeo, starMat, dustMat } = useMemo(() => {
    const rng = mulberry32(1013);
    const positions = new Float32Array(STAR_COUNT * 3);
    const radius = new Float32Array(STAR_COUNT);
    const angle = new Float32Array(STAR_COUNT);
    const height = new Float32Array(STAR_COUNT);
    const size = new Float32Array(STAR_COUNT);
    const colorMix = new Float32Array(STAR_COUNT);
    const phase = new Float32Array(STAR_COUNT);

    for (let i = 0; i < STAR_COUNT; i++) {
      const pick = rng();
      if (pick < 0.14) {
        // Distant deep-field ambient stars around the disk.
        const theta = rng() * Math.PI * 2;
        const phi = Math.acos(2 * rng() - 1);
        const r = 14 + rng() * 14;
        radius[i] = r;
        angle[i] = theta;
        height[i] = Math.cos(phi) * r * 0.65;
        size[i] = 0.35 + rng() * 0.7;
        colorMix[i] = rng() * 0.65;
      } else if (pick < 0.34) {
        // Luminous central bulge.
        const r = Math.pow(rng(), 1.9) * 5.2;
        const theta = rng() * Math.PI * 2;
        radius[i] = r;
        angle[i] = theta;
        height[i] = (rng() + rng() - 1) * Math.exp(-r * 0.25) * 2.2;
        size[i] = 0.6 + Math.pow(rng(), 2) * 1.9;
        colorMix[i] = 0.55 + rng() * 0.45;
      } else {
        // 4 logarithmic spiral arms with soft perpendicular spread.
        const arm = i % ARMS;
        const r = 1.4 + Math.pow(rng(), 1.25) * 16.5;
        const swirl = r * 0.36;
        const scatter = ((rng() + rng() + rng()) / 3 - 0.5) * (0.48 + r * 0.032);
        const theta = (arm / ARMS) * Math.PI * 2 + swirl + scatter;
        radius[i] = r;
        angle[i] = theta;
        height[i] = ((rng() + rng()) - 1) * (0.45 + (1 - r / 18) * 1.05);
        size[i] = 0.42 + Math.pow(rng(), 2.2) * 1.85;
        colorMix[i] = Math.max(0, Math.min(1, 0.75 - (r / 18) * 0.65 + (rng() - 0.5) * 0.45));
      }
      phase[i] = rng();
      positions[i * 3] = 0;
    }

    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    g.setAttribute("aRadius", new THREE.BufferAttribute(radius, 1));
    g.setAttribute("aAngle", new THREE.BufferAttribute(angle, 1));
    g.setAttribute("aHeight", new THREE.BufferAttribute(height, 1));
    g.setAttribute("aSize", new THREE.BufferAttribute(size, 1));
    g.setAttribute("aMix", new THREE.BufferAttribute(colorMix, 1));
    g.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1));

    const dg = new THREE.PlaneGeometry(34, 34);

    const sm = new THREE.ShaderMaterial({
      vertexShader, fragmentShader,
      transparent: true, depthWrite: false,
      uniforms: {
        uTime: { value: 0 }, uPixels: { value: 1 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 1 }, uAdditive: { value: 1 },
      },
    });
    const dm = new THREE.ShaderMaterial({
      vertexShader: dustVertexShader, fragmentShader: dustFragmentShader,
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 }, uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.2 }, uAdditive: { value: 1 },
      },
    });
    return { geometry: g, dustGeo: dg, starMat: sm, dustMat: dm };
  }, []);

  useEffect(() => () => {
    geometry.dispose(); dustGeo.dispose(); starMat.dispose(); dustMat.dispose();
  }, [geometry, dustGeo, starMat, dustMat]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(starMat, e);
    applyThemeUniforms(dustMat, e);
    invalidate();
  }, [env, starMat, dustMat, version, invalidate]);

  useFrame(() => {
    const e = env.current, node = group.current;
    if (!node) return;
    applyThemeUniforms(starMat, e);
    applyThemeUniforms(dustMat, e);

    followStage(node, e, 2.5, 0.55);
    const baseScale = Math.max(0.55, Math.min(1.25, e.stage.scale * (e.aspect < 0.8 ? 0.9 : 1.05)));
    node.scale.setScalar(e.calm ? baseScale : THREE.MathUtils.lerp(node.scale.x, baseScale, 1 - Math.exp(-e.rawStep * 3)));

    const tx = -0.92 + e.smoothPointer.y * 0.28;
    const tz = -0.22 + e.smoothPointer.x * 0.16;
    if (e.calm) node.rotation.set(tx, 0.12, tz);
    else {
      const k = 1 - Math.exp(-e.rawStep * 2.8);
      node.rotation.x += (tx - node.rotation.x) * k;
      node.rotation.y += (e.smoothPointer.x * 0.22 - node.rotation.y) * k;
      node.rotation.z += (tz - node.rotation.z) * k;
    }

    const jobGoal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? jobGoal : THREE.MathUtils.lerp(jobSmooth.current, jobGoal, 1 - Math.exp(-e.rawStep * 2.4));

    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;
    starMat.uniforms.uTime.value = e.time;
    starMat.uniforms.uPixels.value = pointScale(e, e.look.additive ? 1.1 : 1.35);
    starMat.uniforms.uJob.value = jobSmooth.current;
    starMat.uniforms.uProgress.value = e.progress;
    starMat.uniforms.uOpacity.value = (e.look.additive ? 0.92 : 0.88) * amp;

    dustMat.uniforms.uTime.value = e.time;
    dustMat.uniforms.uOpacity.value = (e.look.additive ? 0.22 : 0.14) * amp * (1 + jobSmooth.current * 0.45);
  });

  return (
    <group ref={group} rotation={[-0.92, 0.12, -0.22]}>
      <mesh geometry={dustGeo} material={dustMat} rotation={[-Math.PI / 2, 0, 0]} frustumCulled={false} />
      <points geometry={geometry} material={starMat} frustumCulled={false} />
    </group>
  );
}
