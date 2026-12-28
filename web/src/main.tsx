import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/jetbrains-mono";
import "@fontsource-variable/manrope";
import "@fontsource-variable/unbounded";
import "./theme/themes.css";
import "./app.css";
import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { onPhone } from "./phone/onPhone";

// Two faces of the same app. Each loads only its own code; the phone never sees the 3D scene.
const App = onPhone()
  ? lazy(() => import("./phone/PhoneApp").then((module) => ({ default: module.PhoneApp })))
  : lazy(() => import("./App").then((module) => ({ default: module.App })));

createRoot(document.getElementById("root")!).render(<StrictMode><Suspense><App /></Suspense></StrictMode>);
