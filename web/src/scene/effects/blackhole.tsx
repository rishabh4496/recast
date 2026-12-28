// Black hole: an iconic Gargantua-style singularity with a pitch-black event horizon, razor photon ring,
// swirling Doppler-brightened accretion disk, gravitationally bent upper/lower lensing halo, and infalling stars.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, followStage, GLSL_HASH, mulberry32, pointScale, strengthAlpha, type EffectProps } from "../shared";

const STREAK_STARS = 1800;

const coreFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  varying vec3 vNormal;
  varying vec3 vViewPos;

  void main() {
    vec3 n = normalize(vNormal);
    vec3 v = normalize(-vViewPos);
    float fres = pow(1.0 - max(dot(n, v), 0.0), 6.0);
    vec3 rimCol = mix(uHot, uAccent, 0.35);
    vec3 voidCol = uAdditive > 0.5 ? vec3(0.01, 0.01, 0.02) : vec3(0.03, 0.04, 0.07);
    vec3 col = mix(voidCol, rimCol, fres * 1.15);
    gl_FragColor = vec4(col, (0.94 + fres * 0.06) * uOpacity);
    #include <colorspace_fragment>
  }
`;

const coreVertexShader = /* glsl */ `
  varying vec3 vNormal;
  varying vec3 vViewPos;
  void main() {
    vec4 view = modelViewMatrix * vec4(position, 1.0);
    gl_Position = projectionMatrix * view;
    vNormal = normalize(normalMatrix * normal);
    vViewPos = view.xyz;
  }
`;

const diskVertexShader = /* glsl */ `
  varying vec2 vUv;
  varying vec3 vPos;
  void main() {
    vUv = uv;
    vPos = position;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const diskFragmentShader = /* glsl */ `
  ${GLSL_HASH}
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uTime;
  uniform float uJob;
  uniform float uProgress;
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uIsHalo;
  varying vec2 vUv;
  varying vec3 vPos;

  void main() {
    vec2 p = vPos.xy;
    float r = length(p);
    float inner = uIsHalo > 0.5 ? 3.35 : 3.45;
    float outer = uIsHalo > 0.5 ? 7.6 : 11.8;
    if (r < inner || r > outer) discard;

    float rn = (r - inner) / (outer - inner);
    float ang = atan(p.y, p.x);
    float spin = uTime * (0.65 + uJob * (0.85 + uProgress * 1.25));

    // Swirling differential turbulence rings
    float swirl1 = vnoise(vec2(rn * 12.0, ang * 3.0 + spin * (1.8 - rn * 0.9)));
    float swirl2 = vnoise(vec2(rn * 22.0 + 4.0, ang * 6.0 - spin * (2.6 - rn * 1.2)));
    float bands = sin(rn * 24.0 - spin * 2.1 + swirl1 * 3.2) * 0.5 + 0.5;
    float tex = mix(swirl1, swirl2, 0.45) * 0.65 + bands * 0.35;

    // Razor photon ring right along the event horizon
    float photon = exp(-pow(rn * 16.0, 2.0));
    float body = smoothstep(0.0, 0.14, rn) * smoothstep(1.0, 0.25, rn);

    // Relativistic Doppler brightening on one side of the disk
    float doppler = uIsHalo > 0.5 ? 0.72 + 0.28 * cos(ang * 2.0) : 0.68 + 0.42 * cos(ang + 0.6);

    float intensity = (body * (0.35 + tex * 0.95) * doppler + photon * 1.45);
    vec3 col = mix(uAccent, uHot, clamp(photon * 1.1 + (1.0 - rn) * 0.72 + tex * 0.22, 0.0, 1.0));
    if (uAdditive > 0.5) {
      col += vec3(1.0) * photon * 0.55;
    } else {
      col = mix(col, vec3(0.05), smoothstep(0.0, 0.06, rn) * 0.25);
    }

    float alpha = intensity * (uIsHalo > 0.5 ? 0.62 : 0.82) * uOpacity;
    if (uAdditive < 0.5) alpha = clamp(alpha * 0.95, 0.0, 0.9);
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const starVertexShader = /* glsl */ `
  attribute vec4 aOrbit; // radius, angle, y, size
  uniform float uTime;
  uniform float uJob;
  uniform float uProgress;
  uniform float uPixels;
  varying float vHeat;
  varying float vFade;

  void main() {
    float speed = (0.35 + 1.8 / max(aOrbit.x, 3.0)) * (1.0 + uJob * (0.9 + uProgress * 1.2));
    float cycle = fract((aOrbit.x - 3.6) / 14.0 - uTime * (0.045 + uJob * 0.08));
    float r = mix(3.7, 17.5, cycle);
    float ang = aOrbit.y + uTime * speed + (1.0 - cycle) * 2.8;
    vec3 p = vec3(cos(ang) * r, aOrbit.z * (0.3 + cycle * 0.7), sin(ang) * r);
    vec4 view = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * view;
    float dist = max(-view.z, 2.0);
    gl_PointSize = clamp(uPixels * aOrbit.w * (1.0 + (1.0 - cycle) * 0.6) * 42.0 / dist, 1.0, 20.0);
    vHeat = 1.0 - cycle;
    vFade = smoothstep(0.0, 0.14, cycle) * smoothstep(1.0, 0.75, cycle);
  }
`;

const starFragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  varying float vHeat;
  varying float vFade;
  void main() {
    float r = length(gl_PointCoord - 0.5) * 2.0;
    if (r > 1.0) discard;
    float a = smoothstep(1.0, 0.15, r) * vFade * uOpacity;
    gl_FragColor = vec4(mix(uAccent, uHot, vHeat), a);
    #include <colorspace_fragment>
  }
`;

export default function BlackHoleEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const haloRef = useRef<THREE.Mesh>(null);
  const jobSmooth = useRef(0);

  const { coreGeo, diskGeo, haloGeo, starGeo, coreMat, diskMat, haloMat, starMat } = useMemo(() => {
    const cg = new THREE.SphereGeometry(3.35, 48, 48);
    const dg = new THREE.PlaneGeometry(25, 25);
    const hg = new THREE.PlaneGeometry(16.5, 16.5);

    const rng = mulberry32(9001);
    const pos = new Float32Array(STREAK_STARS * 3);
    const orb = new Float32Array(STREAK_STARS * 4);
    for (let i = 0; i < STREAK_STARS; i++) {
      orb[i * 4] = 4 + rng() * 14;
      orb[i * 4 + 1] = rng() * Math.PI * 2;
      orb[i * 4 + 2] = (rng() - 0.5) * 3.8;
      orb[i * 4 + 3] = 0.45 + rng() * 1.2;
    }
    const sg = new THREE.BufferGeometry();
    sg.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    sg.setAttribute("aOrbit", new THREE.BufferAttribute(orb, 4));

    const cm = new THREE.ShaderMaterial({
      vertexShader: coreVertexShader, fragmentShader: coreFragmentShader,
      transparent: true, depthWrite: true,
      uniforms: {
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 1 }, uAdditive: { value: 1 },
      },
    });
    const dm = new THREE.ShaderMaterial({
      vertexShader: diskVertexShader, fragmentShader: diskFragmentShader,
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.85 }, uAdditive: { value: 1 }, uIsHalo: { value: 0 },
      },
    });
    const hm = new THREE.ShaderMaterial({
      vertexShader: diskVertexShader, fragmentShader: diskFragmentShader,
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.7 }, uAdditive: { value: 1 }, uIsHalo: { value: 1 },
      },
    });
    const sm = new THREE.ShaderMaterial({
      vertexShader: starVertexShader, fragmentShader: starFragmentShader,
      transparent: true, depthWrite: false,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 }, uProgress: { value: 0 }, uPixels: { value: 1 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.75 }, uAdditive: { value: 1 },
      },
    });
    return { coreGeo: cg, diskGeo: dg, haloGeo: hg, starGeo: sg, coreMat: cm, diskMat: dm, haloMat: hm, starMat: sm };
  }, []);

  useEffect(() => () => {
    coreGeo.dispose(); diskGeo.dispose(); haloGeo.dispose(); starGeo.dispose();
    coreMat.dispose(); diskMat.dispose(); haloMat.dispose(); starMat.dispose();
  }, [coreGeo, diskGeo, haloGeo, starGeo, coreMat, diskMat, haloMat, starMat]);

  useEffect(() => {
    const e = env.current;
    // Keep the event horizon sphere strictly NormalBlending so it stays a true dark void on every theme!
    coreMat.uniforms.uAccent.value.copy(e.accent);
    coreMat.uniforms.uHot.value.copy(e.hot);
    coreMat.uniforms.uAdditive.value = e.look.additive ? 1 : 0;
    coreMat.blending = THREE.NormalBlending;
    applyThemeUniforms(diskMat, e);
    applyThemeUniforms(haloMat, e);
    applyThemeUniforms(starMat, e);
    invalidate();
  }, [env, coreMat, diskMat, haloMat, starMat, version, invalidate]);

  useFrame(({ camera }) => {
    const e = env.current, node = group.current;
    if (!node) return;
    coreMat.uniforms.uAccent.value.copy(e.accent);
    coreMat.uniforms.uHot.value.copy(e.hot);
    coreMat.uniforms.uAdditive.value = e.look.additive ? 1 : 0;
    applyThemeUniforms(diskMat, e);
    applyThemeUniforms(haloMat, e);
    applyThemeUniforms(starMat, e);

    followStage(node, e, 2.6, 0.65);
    const s = Math.max(0.55, Math.min(1.22, e.stage.scale * 1.0));
    node.scale.setScalar(e.calm ? s : THREE.MathUtils.lerp(node.scale.x, s, 1 - Math.exp(-e.rawStep * 3)));

    const rx = 0.28 + e.smoothPointer.y * 0.28;
    const rz = -0.22 + e.smoothPointer.x * 0.14;
    if (e.calm) node.rotation.set(rx, 0, rz);
    else {
      const k = 1 - Math.exp(-e.rawStep * 2.8);
      node.rotation.x += (rx - node.rotation.x) * k;
      node.rotation.z += (rz - node.rotation.z) * k;
    }

    // Billboard the gravitational lensing halo toward the viewer so light always arches around the void.
    if (haloRef.current) haloRef.current.lookAt(camera.position);

    const goal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? goal : THREE.MathUtils.lerp(jobSmooth.current, goal, 1 - Math.exp(-e.rawStep * 2.5));
    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;

    coreMat.uniforms.uOpacity.value = Math.min(1, amp * 1.15);
    diskMat.uniforms.uTime.value = e.time;
    diskMat.uniforms.uJob.value = jobSmooth.current;
    diskMat.uniforms.uProgress.value = e.progress;
    diskMat.uniforms.uOpacity.value = (e.look.additive ? 0.9 : 0.85) * amp;

    haloMat.uniforms.uTime.value = e.time;
    haloMat.uniforms.uJob.value = jobSmooth.current;
    haloMat.uniforms.uProgress.value = e.progress;
    haloMat.uniforms.uOpacity.value = (e.look.additive ? 0.72 : 0.7) * amp;

    starMat.uniforms.uTime.value = e.time;
    starMat.uniforms.uJob.value = jobSmooth.current;
    starMat.uniforms.uProgress.value = e.progress;
    starMat.uniforms.uPixels.value = pointScale(e, 1.0);
    starMat.uniforms.uOpacity.value = (e.look.additive ? 0.8 : 0.78) * amp;
  });

  return (
    <group ref={group}>
      <mesh ref={haloRef} geometry={haloGeo} material={haloMat} renderOrder={1} frustumCulled={false} />
      <mesh geometry={diskGeo} material={diskMat} rotation={[Math.PI / 2 - 0.16, 0, 0]} renderOrder={2} frustumCulled={false} />
      <points geometry={starGeo} material={starMat} rotation={[Math.PI / 2 - 0.16, 0, 0]} renderOrder={3} frustumCulled={false} />
      <mesh geometry={coreGeo} material={coreMat} renderOrder={4} frustumCulled={false} />
    </group>
  );
}
