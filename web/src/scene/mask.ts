import * as THREE from "three";
import mesh from "./face-mesh.json";

const POINTS = 7000;

/** Reshape the neutral face into somebody else. All values are small, around 0. */
function reshape({ jaw = 0, cheek = 0, nose = 0, brow = 0, long = 0, chin = 0 }) {
  const out = new Float32Array(mesh.positions.length);
  for (let i = 0; i < out.length; i += 3) {
    let [x, y, z] = mesh.positions.slice(i, i + 3);
    const low = Math.max(0, -y - 1) / 8, middle = Math.exp(-((y - 0.5) ** 2) / 7), centre = Math.exp(-(x * x) / 2.2);
    x *= 1 + jaw * low + cheek * middle;
    z += nose * 2.2 * centre * Math.exp(-((y + 0.6) ** 2) / 3) + brow * 1.4 * Math.exp(-((y - 4) ** 2) / 1.6);
    z += chin * 1.8 * centre * Math.exp(-((y + 7.2) ** 2) / 2.5);
    y *= 1 + long;
    out.set([x, y, z], i);
  }
  return out;
}

const faces = [
  {}, { jaw: 0.24, brow: 0.5, chin: 0.6, nose: 0.25 }, { jaw: -0.2, cheek: 0.1, long: -0.05, nose: -0.35 },
  { long: 0.1, cheek: -0.08, nose: 0.6 }, { cheek: 0.14, jaw: 0.14, long: -0.08, nose: -0.15, chin: -0.4 },
].map(reshape);

/** Fixed random spots on the surface, so every face shape can be sampled at the same places. */
const spots = (() => {
  const v = (i: number) => new THREE.Vector3().fromArray(mesh.positions, i * 3);
  const areas: number[] = [];
  let total = 0;
  for (let i = 0; i < mesh.indices.length; i += 3) {
    const [a, b, c] = mesh.indices.slice(i, i + 3).map(v);
    total += b.sub(a).cross(c.sub(a)).length();
    areas.push(total);
  }
  return Array.from({ length: POINTS }, () => {
    const pick = Math.random() * total;
    const triangle = Math.max(0, areas.findIndex((area) => area >= pick));
    let u = Math.random(), w = Math.random();
    if (u + w > 1) [u, w] = [1 - u, 1 - w];
    return { corners: mesh.indices.slice(triangle * 3, triangle * 3 + 3), u, w };
  });
})();

function sample(face: Float32Array) {
  const out = new Float32Array(POINTS * 3);
  spots.forEach(({ corners: [a, b, c], u, w }, i) => {
    for (let axis = 0; axis < 3; axis++) {
      out[i * 3 + axis] = face[a * 3 + axis] * (1 - u - w) + face[b * 3 + axis] * u + face[c * 3 + axis] * w;
    }
  });
  return out;
}

/** Separate triangles, each a piece of glass. */
const shards = (face: Float32Array) => new Float32Array(mesh.indices.flatMap((i) => [...face.subarray(i * 3, i * 3 + 3)]));

/** `shared`: how many vertices in a row get the same random numbers, so that they fly together. */
function geometry(shapes: Float32Array[], { index, shared = 1 }: { index?: number[]; shared?: number } = {}) {
  const g = new THREE.BufferGeometry();
  const seeds = new Float32Array(shapes[0].length);
  for (let i = 0; i < seeds.length; i++) seeds[i] = Math.floor(i / 3) % shared ? seeds[i - 3] : Math.random();
  g.setAttribute("position", new THREE.BufferAttribute(shapes[0].slice(), 3));
  g.setAttribute("aNext", new THREE.BufferAttribute(shapes[0].slice(), 3));
  g.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 3));
  if (index) g.setIndex(index);
  return { g, shapes };
}

export function createMask() {
  const edges = new Map<string, [number, number]>();
  for (let i = 0; i < mesh.indices.length; i += 3) {
    const [a, b, c] = mesh.indices.slice(i, i + 3);
    for (const [p, q] of [[a, b], [b, c], [c, a]]) edges.set(p < q ? `${p}-${q}` : `${q}-${p}`, [p, q]);
  }
  const parts = [geometry(faces.map(sample)), geometry(faces, { index: [...edges.values()].flat() }), geometry(faces.map(shards), { shared: 3 })];
  let current = 0;
  return {
    points: parts[0].g,
    lines: parts[1].g,
    shards: parts[2].g,
    /** Make the shape we morphed to the starting point, and choose another one. */
    next() {
      const upcoming = (current + 1 + Math.floor(Math.random() * (faces.length - 1))) % faces.length;
      for (const { g, shapes } of parts) {
        (g.attributes.position as THREE.BufferAttribute).copyArray(g.attributes.aNext.array).needsUpdate = true;
        (g.attributes.aNext as THREE.BufferAttribute).copyArray(shapes[upcoming]).needsUpdate = true;
      }
      current = upcoming;
    },
    dispose() { for (const { g } of parts) g.dispose(); },
  };
}

export const KIND = { points: 0, lines: 1, shards: 2 };

export const vertexShader = /* glsl */ `
  attribute vec3 aNext, aSeed;
  uniform float uTime, uMorph, uForm, uSize, uPixels;
  uniform int uScatter;
  varying float vSweep, vSeed, vForm;
  varying vec3 vView;

  vec3 apart(vec3 p) {
    float t = uTime * 0.25 + aSeed.x * 6.283;
    if (uScatter == 1) return p + vec3(sin(t * 2.0) * 2.5, mod(aSeed.y * 26.0 + uTime * 1.6, 26.0) - 11.0, (aSeed.z - 0.5) * 12.0);
    if (uScatter == 2) return p + vec3((step(0.5, aSeed.y) * 2.0 - 1.0) * (8.0 + aSeed.x * 9.0), 0.0, (aSeed.z - 0.5) * 3.0);
    if (uScatter == 3) {
      float ring = 12.5 + aSeed.y * 5.0, tilt = (aSeed.z - 0.5) * 1.1;
      return p * 0.12 + vec3(cos(t) * ring, sin(t) * ring * tilt, sin(t) * ring);
    }
    return p + (aSeed - 0.5) * 24.0 + vec3(sin(t), cos(t * 1.3), sin(t * 0.7)) * 1.5;
  }

  void main() {
    // the change to another face travels from forehead to chin
    float turn = smoothstep(0.0, 1.0, clamp(uMorph * 1.8 - (0.5 - position.y / 18.0) * 0.8, 0.0, 1.0));
    vec3 p = mix(position, aNext, turn);
    p.z += sin(uTime * 1.1 + p.y * 0.55) * 0.12;
    p += (aSeed - 0.5) * sin(turn * 3.1416) * 1.6;
    float form = smoothstep(0.0, 1.0, clamp(uForm * 1.7 - aSeed.x * 0.7, 0.0, 1.0));
    p = mix(apart(p), p, form);
    vSweep = max(smoothstep(1.3, 0.0, abs(p.y - (11.0 - mod(uTime * 2.6, 32.0)))) * form, sin(turn * 3.1416));
    vSeed = aSeed.z; vForm = form;
    vec4 view = modelViewMatrix * vec4(p, 1.0);
    vView = view.xyz;
    gl_Position = projectionMatrix * view;
    gl_PointSize = uSize * uPixels * (0.55 + aSeed.y * aSeed.y * 1.3 + vSweep) * 90.0 / -view.z;
  }`;

export const fragmentShader = /* glsl */ `
  uniform vec3 uAccent, uHot;
  uniform float uOpacity;
  uniform int uKind;
  varying float vSweep, vSeed, vForm;
  varying vec3 vView;
  void main() {
    float hot = vSweep * 0.9 + step(0.95, vSeed) * 0.7, alpha;
    if (uKind == 0) alpha = smoothstep(0.5, 0.1, length(gl_PointCoord - 0.5));
    else if (uKind == 1) alpha = vForm * vForm * (0.3 + vSweep);
    else {
      // glass: bright where it turns away from you, with one lamp on each side
      vec3 normal = normalize(cross(dFdx(vView), dFdy(vView)));
      float rim = pow(1.0 - abs(normal.z), 1.6);
      float key = pow(max(dot(normal, normalize(vec3(-0.75, 0.5, 0.45))), 0.0), 3.0);
      float fill = pow(max(dot(normal, normalize(vec3(0.9, -0.15, 0.35))), 0.0), 3.0);
      alpha = 0.05 + rim * 0.5 + key * 0.55 + fill * 0.45 + vSweep * 0.18;
      hot = fill * 1.1 + vSweep * 0.5;
    }
    gl_FragColor = vec4(mix(uAccent, uHot, clamp(hot, 0.0, 1.0)), alpha * uOpacity);
    #include <colorspace_fragment>
  }`;
