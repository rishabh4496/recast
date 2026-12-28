/** The moving 3D scenes behind the app. Each one is drawn by a component in src/scene. */
export type EffectId =
  | "mask" | "galaxy" | "helix" | "rain" | "warp" | "waves" | "fireflies" | "tunnel"
  | "ribbons" | "crystals" | "blob" | "blackhole" | "lanterns" | "swarm" | "cubes" | "fireworks";
export type Effect = { id: EffectId; name: string; emoji: string; mood: string };

export const effects: Effect[] = [
  { id: "mask", name: "Glass mask", emoji: "🎭", mood: "A face that becomes other people" },
  { id: "galaxy", name: "Galaxy", emoji: "🌌", mood: "A slow spiral of stars" },
  { id: "helix", name: "DNA helix", emoji: "🧬", mood: "Identity, turning strand by strand" },
  { id: "rain", name: "Code rain", emoji: "🌧️", mood: "Falling columns of light" },
  { id: "warp", name: "Warp speed", emoji: "🚀", mood: "Stars rushing past" },
  { id: "waves", name: "Ocean waves", emoji: "🌊", mood: "A sea made of points" },
  { id: "fireflies", name: "Fireflies", emoji: "✨", mood: "Drifting lights at dusk" },
  { id: "tunnel", name: "Neon tunnel", emoji: "🌀", mood: "Rings you fly through" },
  { id: "ribbons", name: "Northern lights", emoji: "🎏", mood: "Silk curtains of colour" },
  { id: "crystals", name: "Crystals", emoji: "💎", mood: "Floating cut gems" },
  { id: "blob", name: "Liquid metal", emoji: "🫧", mood: "A drop that never sits still" },
  { id: "blackhole", name: "Black hole", emoji: "🕳️", mood: "Light bending around nothing" },
  { id: "lanterns", name: "Sky lanterns", emoji: "🏮", mood: "Warm lights rising" },
  { id: "swarm", name: "Butterflies", emoji: "🦋", mood: "A flock that follows you" },
  { id: "cubes", name: "Cube city", emoji: "🧊", mood: "Blocks breathing in rhythm" },
  { id: "fireworks", name: "Fireworks", emoji: "🎆", mood: "Bursts that celebrate" },
];
