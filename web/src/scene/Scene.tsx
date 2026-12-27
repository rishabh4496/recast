// The living 3D mask behind the whole app. It looks at the pointer, keeps turning into other
// people, and assembles itself while a job runs.
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { useRunningJob, useStore } from "../store";
import { themes } from "../theme/themes";
import { createMask, fragmentShader, KIND, vertexShader } from "./mask";

const MORPH_EVERY = 6.5, MORPH_TIME = 2.6;
const pointer = { x: 0, y: 0 };

function Mask({ stage }: { stage: React.RefObject<HTMLElement | null> }) {
  const themeId = useStore((s) => s.themeId), calm = useStore((s) => s.calm);
  const hasMedia = useStore((s) => s.targetId !== null || s.viewing !== null);
  const waiting = useStore((s) => s.preview.loading || s.findingFaces || s.uploading !== null);
  const job = useRunningJob();
  const { size, viewport, invalidate } = useThree();
  const look = themes.find((theme) => theme.id === themeId)!.scene;
  const group = useRef<THREE.Group>(null);
  const clock = useRef({ time: 0, sinceMorph: 0, form: 0 });
  const mask = useMemo(createMask, []);
  useEffect(() => { mask.next(); return () => mask.dispose(); }, [mask]);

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
    for (const material of materials) {
      material.uniforms.uAccent.value.set(look.accent);
      material.uniforms.uHot.value.set(look.hot);
      material.uniforms.uScatter.value = look.scatter;
      material.uniforms.uSize.value = look.pointSize;
      material.blending = look.additive ? THREE.AdditiveBlending : THREE.NormalBlending;
      material.needsUpdate = true;
    }
    invalidate();
  }, [look, materials, invalidate, size, hasMedia]);

  useFrame(({ gl }, delta) => {
    const state = clock.current, step = Math.min(delta, 0.05), node = group.current;
    if (!node) return;
    if (!calm) { state.time += step; state.sinceMorph += step; }
    if (state.sinceMorph > MORPH_EVERY + MORPH_TIME) { mask.next(); state.sinceMorph = 0; }
    const goal = job ? 0.12 + job.progress * 0.88 : waiting ? 0.55 : 1;
    state.form = calm ? goal : THREE.MathUtils.damp(state.form, goal, 1.7, step);
    // sit in the middle of the stage, wherever the panels leave it
    const box = stage.current?.getBoundingClientRect();
    if (box) {
      const unit = viewport.width / size.width;
      const scale = (Math.min(box.height, box.width * 1.15) * unit) / (hasMedia && !job ? 17 : 23);
      const ease = calm ? 1 : 1 - Math.exp(-step * 3);
      node.position.x += ((box.left + box.width / 2 - size.width / 2) * unit - node.position.x) * ease;
      node.position.y += (-(box.top + box.height / 2 - size.height / 2) * unit - node.position.y) * ease;
      node.scale.setScalar(THREE.MathUtils.lerp(node.scale.x, scale, ease));
    }
    if (calm) node.rotation.set(0, -0.25, 0);
    else {
      node.rotation.y = THREE.MathUtils.damp(node.rotation.y, pointer.x * 0.6 + Math.sin(state.time * 0.4) * 0.22, 2.6, step);
      node.rotation.x = THREE.MathUtils.damp(node.rotation.x, pointer.y * 0.3 + Math.sin(state.time * 0.3) * 0.05, 2.6, step);
    }
    const morph = Math.max(0, (state.sinceMorph - MORPH_EVERY) / MORPH_TIME);
    const strength = hasMedia && !job ? 0.4 : 1;
    const opacities = look.additive ? [1, 0.5, 0.5] : [0.95, 0.65, 0.6];
    materials.forEach((material, i) => {
      material.uniforms.uTime.value = state.time;
      material.uniforms.uMorph.value = morph;
      material.uniforms.uForm.value = state.form;
      material.uniforms.uPixels.value = gl.getPixelRatio() * node.scale.x * 0.55;
      material.uniforms.uOpacity.value = THREE.MathUtils.lerp(material.uniforms.uOpacity.value, opacities[i] * strength, calm ? 1 : 0.06);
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

export function Scene({ stage }: { stage: React.RefObject<HTMLElement | null> }) {
  const calm = useStore((s) => s.calm);
  const busy = useRunningJob() !== null; // leave the graphics card to the engine
  const [hidden, setHidden] = useState(document.hidden);
  useEffect(() => {
    const move = (event: PointerEvent) => {
      pointer.x = (event.clientX / innerWidth) * 2 - 1;
      pointer.y = (event.clientY / innerHeight) * 2 - 1;
    };
    const visibility = () => setHidden(document.hidden);
    addEventListener("pointermove", move, { passive: true });
    document.addEventListener("visibilitychange", visibility);
    return () => { removeEventListener("pointermove", move); document.removeEventListener("visibilitychange", visibility); };
  }, []);
  return (
    <div className="scene" aria-hidden>
      <Canvas dpr={busy ? 1 : [1, 1.5]} frameloop={hidden ? "never" : calm ? "demand" : "always"}
        camera={{ position: [0, 0, 30], fov: 40 }} gl={{ antialias: false, powerPreference: "low-power" }}>
        <Mask stage={stage} />
      </Canvas>
    </div>
  );
}
