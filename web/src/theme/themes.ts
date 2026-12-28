/** Everything about a theme that CSS cannot carry: its name and how the 3D mask moves. The rest is in themes.css. */
export type SceneStyle = {
  accent: string; hot: string; // colours of the 3D mask
  additive: boolean; // glow (dark themes) or ink (light themes)
  scatter: 0 | 1 | 2 | 3; // how the mask falls apart: 0 cloud, 1 rising embers, 2 horizontal slices, 3 orbiting shell
  pointSize: number;
};
export type Theme = { id: ThemeId; name: string; emoji: string; mood: string; scene: SceneStyle };
export type ThemeId =
  | "nebula" | "biolume" | "noir" | "solar" | "glacier" | "candy"
  | "synthwave" | "sakura" | "forest" | "ember" | "royal" | "mint" | "terminal" | "desert" | "ocean" | "paper";

export const themes: Theme[] = [
  { id: "nebula", name: "Nebula", emoji: "🌌", mood: "Deep space, coral light", scene: { accent: "#8ea6ff", hot: "#ff8b6b", additive: true, scatter: 3, pointSize: 1 } },
  { id: "biolume", name: "Biolume", emoji: "🪼", mood: "Glowing deep sea", scene: { accent: "#5ff2b4", hot: "#ffd36a", additive: true, scatter: 1, pointSize: 1.15 } },
  { id: "noir", name: "Noir", emoji: "🎞️", mood: "Film grain and one red light", scene: { accent: "#e9e7e2", hot: "#ff3a2f", additive: true, scatter: 2, pointSize: 0.75 } },
  { id: "solar", name: "Solar", emoji: "🌅", mood: "Apricot sky at 7 pm", scene: { accent: "#b3261e", hot: "#6a2bd9", additive: false, scatter: 1, pointSize: 0.95 } },
  { id: "glacier", name: "Glacier", emoji: "🧊", mood: "Cold light, clean ice", scene: { accent: "#0b57c9", hot: "#e0335e", additive: false, scatter: 2, pointSize: 0.85 } },
  { id: "candy", name: "Candy", emoji: "🍬", mood: "Sugar rush", scene: { accent: "#c4127b", hot: "#00827c", additive: false, scatter: 0, pointSize: 1.35 } },
  { id: "synthwave", name: "Synthwave", emoji: "🌆", mood: "Neon highway after midnight", scene: { accent: "#ff5fd2", hot: "#3fe8ff", additive: true, scatter: 2, pointSize: 1.05 } },
  { id: "sakura", name: "Sakura", emoji: "🌸", mood: "Soft blossom in spring air", scene: { accent: "#b81d65", hot: "#7a3aa8", additive: false, scatter: 0, pointSize: 1.2 } },
  { id: "forest", name: "Forest", emoji: "🌲", mood: "Moss, amber and quiet shade", scene: { accent: "#d9a441", hot: "#7bd88f", additive: true, scatter: 1, pointSize: 1.3 } },
  { id: "ember", name: "Ember", emoji: "🔥", mood: "Black night, lava glow", scene: { accent: "#ff6a1f", hot: "#ffcf4a", additive: true, scatter: 1, pointSize: 0.9 } },
  { id: "royal", name: "Royal", emoji: "👑", mood: "Deep violet and old gold", scene: { accent: "#e8bd4f", hot: "#b388ff", additive: true, scatter: 3, pointSize: 1.1 } },
  { id: "mint", name: "Mint", emoji: "🌿", mood: "Fresh green, clean and bright", scene: { accent: "#0e7a4f", hot: "#b03a78", additive: false, scatter: 0, pointSize: 1.4 } },
  { id: "terminal", name: "Terminal", emoji: "🖥️", mood: "Phosphor green in the dark", scene: { accent: "#3dff6e", hot: "#ffd23d", additive: true, scatter: 2, pointSize: 0.7 } },
  { id: "desert", name: "Desert", emoji: "🏜️", mood: "Warm sand and terracotta", scene: { accent: "#a5441c", hot: "#2f6b6a", additive: false, scatter: 3, pointSize: 1 } },
  { id: "ocean", name: "Ocean", emoji: "🌊", mood: "Deep water, coral light", scene: { accent: "#4fa8ff", hot: "#ff7a6b", additive: true, scatter: 3, pointSize: 1.25 } },
  { id: "paper", name: "Paper", emoji: "📄", mood: "Ink on white, one blue pen", scene: { accent: "#1f5fd0", hot: "#14161a", additive: false, scatter: 0, pointSize: 0.8 } },
];
