/** Everything about a theme that CSS cannot carry: its name and how the 3D mask moves. The rest is in themes.css. */
export type SceneStyle = {
  accent: string; hot: string; // colours of the 3D mask
  additive: boolean; // glow (dark themes) or ink (light themes)
  scatter: 0 | 1 | 2 | 3; // how the mask falls apart: 0 cloud, 1 rising embers, 2 horizontal slices, 3 orbiting shell
  pointSize: number;
};
export type Theme = { id: ThemeId; name: string; emoji: string; mood: string; scene: SceneStyle };
export type ThemeId = "nebula" | "biolume" | "noir" | "solar" | "glacier" | "candy";

export const themes: Theme[] = [
  { id: "nebula", name: "Nebula", emoji: "🌌", mood: "Deep space, coral light", scene: { accent: "#8ea6ff", hot: "#ff8b6b", additive: true, scatter: 3, pointSize: 1 } },
  { id: "biolume", name: "Biolume", emoji: "🪼", mood: "Glowing deep sea", scene: { accent: "#5ff2b4", hot: "#ffd36a", additive: true, scatter: 1, pointSize: 1.15 } },
  { id: "noir", name: "Noir", emoji: "🎞️", mood: "Film grain and one red light", scene: { accent: "#e9e7e2", hot: "#ff3a2f", additive: true, scatter: 2, pointSize: 0.75 } },
  { id: "solar", name: "Solar", emoji: "🌅", mood: "Apricot sky at 7 pm", scene: { accent: "#b3261e", hot: "#6a2bd9", additive: false, scatter: 1, pointSize: 0.95 } },
  { id: "glacier", name: "Glacier", emoji: "🧊", mood: "Cold light, clean ice", scene: { accent: "#0b57c9", hot: "#e0335e", additive: false, scatter: 2, pointSize: 0.85 } },
  { id: "candy", name: "Candy", emoji: "🍬", mood: "Sugar rush", scene: { accent: "#c4127b", hot: "#00827c", additive: false, scatter: 0, pointSize: 1.35 } },
];
