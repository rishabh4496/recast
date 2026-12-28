// The glass mask effect: a sculpted face of points, wireframe edges, and glass shards that morphs
// between people and assembles itself while a job runs.
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { createMask, fragmentShader, KIND, vertexShader } from "../mask";
import { strengthAlpha, type EffectProps } from "../shared";

const MORPH_EVERY = 6.5, MORPH_TIME = 2.6;

export default function MaskEffect({ env, fade, version }: EffectProps) {
  const { gl, invalidate } = useThree();
  const group = useRef<THREE.Group>(null);
  const clock = useRef({ sinceMorph: 0, form: 0, initialized: false });
  const mask = useMemo(createMask, []);
  useEffect(() => {
    mask.next();
    return () => mask.dispose();
  }, [mask]);

  const materials = useMemo(() => [KIND.points, KIND.lines, KIND.shards].map((kind) => new THREE.ShaderMaterial({
    vertexShader, fragmentShader, transparent: true, depthWrite: false, side: THREE.DoubleSide,
    uniforms: {
      uTime: { value: 0 }, uMorph: { value: 0 }, uForm: { value: 0 }, uSize: { value: 1 }, uPixels: { value: 1 },
      uScatter: { value: 0 }, uAccent: { value: new THREE.Color() }, uHot: { value: new THREE.Color() },
      uOpacity: { value: 1 }, uKind: { value: kind },
    },
  })), []);
  useEffect(() => () => materials.forEach((material) => material.dispose()), [materials]);

  useEffect(() => {
    const e = env.current;
    for (const material of materials) {
      material.uniforms.uAccent.value.copy(e.accent);
      material.uniforms.uHot.value.copy(e.hot);
      material.uniforms.uScatter.value = e.look.scatter;
      material.uniforms.uSize.value = e.look.pointSize * (0.8 + Math.min(e.userStrength, 1.8) * 0.2);
      if (material.blending !== e.blending) {
        material.blending = e.blending;
        material.needsUpdate = true;
      }
    }
    invalidate();
  }, [env, materials, version, invalidate]);

  useFrame((_, delta) => {
    const e = env.current, node = group.current, state = clock.current;
    if (!node) return;
    const step = Math.min(delta, 0.05);
    if (!e.calm) state.sinceMorph += step * e.speed;
    if (state.sinceMorph > MORPH_EVERY + MORPH_TIME) {
      mask.next();
      state.sinceMorph = 0;
    }

    const goal = e.running ? 0.12 + e.progress * 0.88 : e.waiting ? 0.55 : 1;
    state.form = e.calm || !state.initialized ? goal : THREE.MathUtils.damp(state.form, goal, 1.7, step);

    // Sit in the middle of the stage, wherever the panels leave it.
    const tx = e.stage.x, ty = e.stage.y, ts = e.stage.scale;
    const ease = e.calm || !state.initialized ? 1 : 1 - Math.exp(-step * 3);
    node.position.x += (tx - node.position.x) * ease;
    node.position.y += (ty - node.position.y) * ease;
    node.scale.setScalar(THREE.MathUtils.lerp(node.scale.x, ts, ease));
    state.initialized = true;

    if (e.calm) node.rotation.set(0, -0.25, 0);
    else {
      node.rotation.y = THREE.MathUtils.damp(node.rotation.y, e.pointer.x * 0.6 + Math.sin(e.time * 0.4) * 0.22, 2.6, step);
      node.rotation.x = THREE.MathUtils.damp(node.rotation.x, e.pointer.y * 0.3 + Math.sin(e.time * 0.3) * 0.05, 2.6, step);
    }

    const morph = Math.max(0, (state.sinceMorph - MORPH_EVERY) / MORPH_TIME);
    const amp = strengthAlpha(e.strength, e.look.additive) * fade.current;
    const opacities = e.look.additive ? [1, 0.5, 0.5] : [0.95, 0.65, 0.6];
    const pixels = gl.getPixelRatio() * node.scale.x * 0.55;
    materials.forEach((material, i) => {
      material.uniforms.uAccent.value.copy(e.accent);
      material.uniforms.uHot.value.copy(e.hot);
      material.uniforms.uScatter.value = e.look.scatter;
      material.uniforms.uSize.value = e.look.pointSize * (0.8 + Math.min(e.userStrength, 1.8) * 0.2);
      if (material.blending !== e.blending) {
        material.blending = e.blending;
        material.needsUpdate = true;
      }
      material.uniforms.uTime.value = e.time;
      material.uniforms.uMorph.value = morph;
      material.uniforms.uForm.value = state.form;
      material.uniforms.uPixels.value = pixels;
      material.uniforms.uOpacity.value = e.calm
        ? opacities[i] * amp
        : THREE.MathUtils.lerp(material.uniforms.uOpacity.value, opacities[i] * amp, 0.12);
    });
  });

  return (
    <group ref={group} rotation={[0, -0.25, 0]}>
      <mesh geometry={mask.shards} material={materials[2]} frustumCulled={false} />
      <lineSegments geometry={mask.lines} material={materials[1]} frustumCulled={false} />
      <points geometry={mask.points} material={materials[0]} frustumCulled={false} />
    </group>
  );
}
