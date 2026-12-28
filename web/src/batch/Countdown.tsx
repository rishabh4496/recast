import { useEffect, useId, useRef, useState } from "react";
import { useStore } from "../store";
import "./Countdown.css";

/** Shown on every page while the computer is about to sleep or shut down. Its button calls that off. */
export function Countdown() {
  const countdown = useStore((s) => s.night?.countdown ?? null);
  const stayAwake = useStore((s) => s.stayAwake);
  const [now, setNow] = useState(() => Date.now());
  const button = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const textId = useId();
  const at = countdown?.at ?? null;

  useEffect(() => {
    if (at === null) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [at]);

  useEffect(() => {
    if (at !== null) button.current?.focus();
  }, [at]);

  if (!countdown || at === null) return null;
  const seconds = Math.max(0, Math.ceil(at - now / 1000));
  const sleep = countdown.action === "sleep";
  return (
    <div className="night-countdown" role="alertdialog" aria-labelledby={titleId} aria-describedby={textId}>
      <span className="night-countdown-icon" aria-hidden>{sleep ? "😴" : "🔌"}</span>
      <div className="night-countdown-text">
        <strong id={titleId}>
          {sleep ? "Going to sleep" : "Shutting down"} in {seconds} {seconds === 1 ? "second" : "seconds"}
        </strong>
        <p id={textId}>Nothing is running any more. Press Stay awake to keep the computer on.</p>
      </div>
      <button ref={button} type="button" className="night-countdown-stay" onClick={() => void stayAwake()}>
        Stay awake
      </button>
    </div>
  );
}
