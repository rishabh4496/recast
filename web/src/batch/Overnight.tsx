import { useEffect, useId, useState } from "react";
import type { Night } from "../api/types";
import { useStore } from "../store";
import { Button, Segmented, Toggle } from "../ui/ui";
import "./Overnight.css";

const pad = (value: number) => String(value).padStart(2, "0");
const clock = (seconds: number) => {
  const at = new Date(seconds * 1000);
  return `${pad(at.getHours())}:${pad(at.getMinutes())}`;
};
const isTomorrow = (seconds: number) => new Date(seconds * 1000).toDateString() !== new Date().toDateString();
const when = (seconds: number) => `${clock(seconds)}${isTomorrow(seconds) ? " tomorrow" : ""}`;

/** The next time with this clock time: a time already past today means tomorrow. Seconds since the epoch. */
function nextAt(value: string) {
  const [hours, minutes] = value.split(":").map(Number);
  const at = new Date();
  at.setHours(hours, minutes, 0, 0);
  if (at.getTime() <= Date.now()) at.setDate(at.getDate() + 1);
  return at.getTime() / 1000;
}

/** One plain sentence about the night, for example "Stops at 07:00 after the running swap, then shuts down." */
function planSentence(night: Night) {
  const parts: string[] = [];
  if (night.stop_at !== null) parts.push(`stops at ${when(night.stop_at)} ${night.stop_how === "now" ? "right away" : "after the running swap"}`);
  if (night.start_at !== null) parts.push(`starts again at ${when(night.start_at)}`);
  const done = night.after === "sleep" ? "sleeps" : night.after === "shutdown" ? "shuts down" : null;
  if (done) parts.push(night.stop_at !== null ? `then ${done}` : `when everything is done, it ${done}`);
  if (!parts.length) return "Nothing is planned for the night.";
  const text = parts.join(", ");
  return `${text[0].toUpperCase()}${text.slice(1)}.`;
}

/** A clock time. Only a complete time is sent; a half typed one waits until the field is left. */
function TimeField({ label, value, onChange }: { label: string; value: number | null; onChange: (clockTime: string) => void }) {
  const id = useId();
  const shown = value === null ? "" : clock(value);
  const [draft, setDraft] = useState(shown);
  useEffect(() => setDraft(shown), [shown]);
  return (
    <div className="night-time">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="time" value={draft}
        onChange={(event) => {
          setDraft(event.target.value);
          if (/^\d{2}:\d{2}$/.test(event.target.value)) onChange(event.target.value);
        }}
        onBlur={() => setDraft(shown)} />
      {value !== null && <Button look="ghost" emoji="✖️" onClick={() => onChange("")}>Clear</Button>}
      {value !== null && isTomorrow(value) && <small>That time has passed today, so it means tomorrow.</small>}
    </div>
  );
}

export function Overnight() {
  const night = useStore((s) => s.night);
  const changeNight = useStore((s) => s.changeNight);
  if (!night) return null;

  return (
    <details className="night-part">
      <summary>
        <span aria-hidden>🌙</span> <strong>Overnight</strong>
        <span className="night-plan" aria-live="polite">{planSentence(night)}</span>
      </summary>
      <div className="night-body">
        <div className="night-row">
          <TimeField label="Stop at" value={night.stop_at}
            onChange={(clockTime) => void changeNight({ stop_at: clockTime ? nextAt(clockTime) : null })} />
          <Segmented label="How to stop" value={night.stop_how}
            options={[
              { value: "finish", label: "After the running swap", emoji: "🏁", hint: "The running clip finishes, then the queue waits." },
              { value: "now", label: "Right away", emoji: "⏹️", hint: "The running clip stops at once and keeps its finished frames." },
            ]}
            onChange={(stop_how) => void changeNight({ stop_how })} />
        </div>
        <TimeField label="Start again at" value={night.start_at}
          onChange={(clockTime) => void changeNight({ start_at: clockTime ? nextAt(clockTime) : null })} />
        {night.can.sleep || night.can.shutdown ? (
          <div className="night-after">
          <span aria-hidden>When everything is done</span>
          <Segmented label="When everything is done" value={night.after}
            options={[
              { value: "nothing", label: "Nothing", emoji: "✋", hint: "Keep the computer on." },
              { value: "sleep", label: "Sleep", emoji: "😴", hint: "Sleep 60 seconds after the queue is empty. Stay awake can stop it." },
              { value: "shutdown", label: "Shut down", emoji: "🔌", hint: "Shut down 60 seconds after the queue is empty. Stay awake can stop it." },
            ]}
            onChange={(after) => void changeNight({ after })} />
          </div>
        ) : (
          <p className="night-note">Sleep and shut down only work on Windows.</p>
        )}
        {night.after !== "nothing" && night.start_at !== null && (
          <p className="night-note">The computer does not wake up by itself: the queue starts again once you turn it on.</p>
        )}
        <Toggle label="Keep the computer awake" emoji="☕" checked={night.keep_awake}
          hint="Windows stays on while Recast works or waits for the start time. The screen may still turn off."
          onChange={(keep_awake) => void changeNight({ keep_awake })} />
        {night.last_error && <p className="night-note night-error" role="alert">{night.last_error}</p>}
      </div>
    </details>
  );
}
