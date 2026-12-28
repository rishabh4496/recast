// Crystals: floating cut hexagonal bipyramid gems with flat-faceted glass normals, crisp specular
// glints, Fresnel rim glow, and internal prismatic tinting. Forms a rotating crown while a job runs.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { applyThemeUniforms, followStage, mulberry32, strengthAlpha, type EffectProps } from "../shared";

const COUNT = 54;

const vertexShader = /* glsl */ `
  attribute vec4 aOrbit; // x: base radius, y: angle, z: height, w: scale
  attribute vec3 aSpin;  // x: speed, y: tiltX, z: seed
  uniform float uTime;
  uniform float uJob;
  uniform float uProgress;
  uniform float uStageX;
  uniform float uStageY;
  varying vec3 vViewPos;
  varying vec3 vLocalPos;
  varying float vSeed;
  varying float vDepth;
  varying float vFlash;

  mat3 rotY(float a) { float c = cos(a), s = sin(a); return mat3(c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c); }
  mat3 rotX(float a) { float c = cos(a), s = sin(a); return mat3(1.0, 0.0, 0.0, 0.0, c, -s, 0.0, s, c); }
  mat3 rotZ(float a) { float c = cos(a), s = sin(a); return mat3(c, -s, 0.0, s, c, 0.0, 0.0, 0.0, 1.0); }

  void main() {
    float seed = aSpin.z;
    float t = uTime * (0.35 + uJob * (0.45 + uProgress * 0.55));
    float angle = aOrbit.y + t * (0.18 + seed * 0.22);

    // When a job runs, crystals gather into a crisp orbiting halo around the stage.
    float haloR = mix(aOrbit.x, 7.2 + mod(seed * 7.0, 2.2), uJob * (0.5 + 0.5 * uProgress));
    float bob = sin(t * (1.2 + seed) + seed * 12.0) * (0.65 + (1.0 - uJob) * 0.35);

    vec3 center = vec3(
      cos(angle) * haloR,
      mix(aOrbit.z + bob, sin(angle * 2.0 + seed * 6.283) * 2.4 + bob * 0.4, uJob * 0.65),
      sin(angle) * haloR * (0.72 - uJob * 0.15) - 2.0
    );

    // Spin each crystal around its own axis
    mat3 m = rotY(t * aSpin.x + seed * 6.283) * rotX(aSpin.y + sin(t * 0.7 + seed * 9.0) * 0.35) * rotZ(seed * 3.14159);
    float s = aOrbit.w * (1.0 + uJob * 0.16 * sin(t * 2.4 + seed * 10.0));
    vec3 world = m * (position * s) + center + vec3(uStageX * 0.35, uStageY * 0.35, 0.0);

    vec4 view = modelViewMatrix * vec4(world, 1.0);
    gl_Position = projectionMatrix * view;
    vViewPos = view.xyz;
    vLocalPos = position;
    vSeed = seed;
    vDepth = smoothstep(55.0, 12.0, -view.z);
    vFlash = 0.5 + 0.5 * sin(t * 2.5 + seed * 20.0);
  }
`;

const fragmentShader = /* glsl */ `
  uniform vec3 uAccent;
  uniform vec3 uHot;
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uJob;
  varying vec3 vViewPos;
  varying vec3 vLocalPos;
  varying float vSeed;
  varying float vDepth;
  varying float vFlash;

  void main() {
    // True crisp flat facet normals via screen-space derivatives
    vec3 n = normalize(cross(dFdx(vViewPos), dFdy(vViewPos)));
    vec3 v = normalize(-vViewPos);
    if (dot(n, v) < 0.0) n = -n;

    vec3 key = normalize(vec3(-0.65, 0.75, 0.55));
    vec3 fill = normalize(vec3(0.85, -0.25, 0.45));
    float diffKey = max(dot(n, key), 0.0);
    float diffFill = max(dot(n, fill), 0.0);
    float rim = pow(1.0 - max(dot(n, v), 0.0), 2.1);

    float spec1 = pow(max(dot(reflect(-key, n), v), 0.0), 26.0);
    float spec2 = pow(max(dot(reflect(-fill, n), v), 0.0), 18.0);

    float verticalGrad = smoothstep(-1.8, 1.8, vLocalPos.y);
    float hueMix = clamp(verticalGrad * 0.65 + diffFill * 0.55 + vSeed * 0.35 - 0.15, 0.0, 1.0);
    vec3 body = mix(uAccent, uHot, hueMix);

    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      col = body * (0.28 + diffKey * 0.6 + rim * 0.85) + mix(uHot, vec3(1.0), 0.7) * (spec1 * 1.1 + spec2 * 0.75);
      alpha = (0.16 + rim * 0.55 + spec1 * 0.7 + spec2 * 0.45 + diffKey * 0.18 + uJob * 0.1 * vFlash) * vDepth * uOpacity;
    } else {
      // On light themes, render solid jewel facets with bright specular highlights and deep bevel shadows.
      vec3 shade = body * (0.58 + diffKey * 0.52 + diffFill * 0.25);
      col = mix(shade, vec3(1.0), clamp(spec1 * 0.9 + spec2 * 0.45, 0.0, 0.95));
      col = mix(col, body * 0.42, rim * 0.45);
      alpha = (0.46 + rim * 0.36 + spec1 * 0.25 + diffKey * 0.14) * (0.35 + 0.65 * vDepth) * uOpacity;
    }
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.95));
    #include <colorspace_fragment>
  }
`;

function createCrystalGeometry(): THREE.InstancedBufferGeometry {
  // Elongated hexagonal bipyramid (classic cut crystal prism).
  const sides = 6;
  const rMid = 0.62;
  const yWaist = 0.72;
  const yTip = 1.65;
  const verts: number[] = [];

  for (let i = 0; i < sides; i++) {
    const a0 = (i / sides) * Math.PI * 2;
    const a1 = ((i + 1) / sides) * Math.PI * 2;
    const x0 = Math.cos(a0) * rMid, z0 = Math.sin(a0) * rMid;
    const x1 = Math.cos(a1) * rMid, z1 = Math.sin(a1) * rMid;
    const rx0 = x0 * 0.88, rz0 = z0 * 0.88;
    const rx1 = x1 * 0.88, rz1 = z1 * 0.88;
    // Upper pyramid face
    verts.push(0, yTip, 0, x0, yWaist, z0, x1, yWaist, z1);
    // Prism body (2 triangles)
    verts.push(x0, yWaist, z0, rx0, -yWaist, rz0, x1, yWaist, z1);
    verts.push(x1, yWaist, z1, rx0, -yWaist, rz0, rx1, -yWaist, rz1);
    // Lower pyramid face
    verts.push(0, -yTip, 0, rx1, -yWaist, rz1, rx0, -yWaist, rz0);
  }
  const g = new THREE.InstancedBufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
  return g;
}

export default function CrystalsEffect({ env, fade, version }: EffectProps) {
  const { invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const jobSmooth = useRef(0);

  const { geometry, material } = useMemo(() => {
    const inst = createCrystalGeometry();
    inst.instanceCount = COUNT;

    const rng = mulberry32(4211);
    const orbit = new Float32Array(COUNT * 4);
    const spin = new Float32Array(COUNT * 3);
    for (let i = 0; i < COUNT; i++) {
      const hero = i < 12;
      orbit[i * 4] = hero ? 5.5 + rng() * 6.5 : 8.5 + rng() * 11.5;
      orbit[i * 4 + 1] = (i / COUNT) * Math.PI * 2 + (rng() - 0.5) * 0.6;
      orbit[i * 4 + 2] = (rng() - 0.5) * 14.5;
      orbit[i * 4 + 3] = hero ? 1.05 + rng() * 0.95 : 0.35 + rng() * 0.65;
      spin[i * 3] = (rng() > 0.5 ? 1 : -1) * (0.4 + rng() * 0.85);
      spin[i * 3 + 1] = (rng() - 0.5) * 1.1;
      spin[i * 3 + 2] = rng();
    }
    inst.setAttribute("aOrbit", new THREE.InstancedBufferAttribute(orbit, 4));
    inst.setAttribute("aSpin", new THREE.InstancedBufferAttribute(spin, 3));

    const m = new THREE.ShaderMaterial({
      vertexShader, fragmentShader,
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 }, uJob: { value: 0 }, uProgress: { value: 0 },
        uStageX: { value: 0 }, uStageY: { value: 0 },
        uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
        uOpacity: { value: 0.9 }, uAdditive: { value: 1 },
      },
    });
    return { geometry: inst, material: m };
  }, []);

  useEffect(() => () => { geometry.dispose(); material.dispose(); }, [geometry, material]);

  useEffect(() => {
    applyThemeUniforms(material, env.current);
    invalidate();
  }, [env, material, version, invalidate]);

  useFrame(() => {
    const e = env.current, node = group.current;
    if (!node) return;
    applyThemeUniforms(material, e);
    followStage(node, e, 2.2, 0.3);

    if (e.calm) node.rotation.set(0.14, 0.25, 0);
    else {
      const k = 1 - Math.exp(-e.rawStep * 2.8);
      node.rotation.x += (0.14 + e.smoothPointer.y * 0.26 - node.rotation.x) * k;
      node.rotation.y += (0.25 + e.smoothPointer.x * 0.42 - node.rotation.y) * k;
    }

    const goal = e.running ? 1 : 0;
    jobSmooth.current = e.calm ? goal : THREE.MathUtils.lerp(jobSmooth.current, goal, 1 - Math.exp(-e.rawStep * 2.5));
    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;

    material.uniforms.uTime.value = e.time;
    material.uniforms.uJob.value = jobSmooth.current;
    material.uniforms.uProgress.value = e.progress;
    material.uniforms.uStageX.value = e.stage.valid ? e.stage.x : 0;
    material.uniforms.uStageY.value = e.stage.valid ? e.stage.y : 0;
    material.uniforms.uOpacity.value = (e.look.additive ? 0.95 : 0.88) * amp;
  });

  return (
    <group ref={group}>
      <mesh geometry={geometry} material={material} frustumCulled={false} />
    </group>
  );
}
