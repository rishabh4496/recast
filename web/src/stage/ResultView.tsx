import { useEffect, useRef, useState, type CSSProperties } from "react";
import { resultUrl } from "../api/client";
import type { Result } from "../api/types";
import { useEditor } from "../editor/store";
import { ProblemFinder } from "../problems/ProblemFinder";
import { useStore } from "../store";
import { Icon } from "../ui/Icons";
import { Button, IconButton } from "../ui/ui";
import { MiniMap, ZoomBar } from "./ViewTools";
import type { Viewport } from "./viewport";

const clock = (seconds: number) => {
  const safe = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
  return `${Math.floor(safe / 60)}:${String(Math.floor(safe % 60)).padStart(2, "0")}`;
};
const safeDuration = (duration: number) => (Number.isFinite(duration) && duration > 0 ? duration : 0);

/** A finished file, with the same zoom as the editor. Remount it (`key`) for another file. */
export function ResultView({ result, viewport }: { result: Result; viewport: Viewport }) {
  const view = useStore((s) => s.view), remove = useStore((s) => s.deleteResult);
  const [asking, setAsking] = useState(false);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  const [failed, setFailed] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [time, setTime] = useState({ now: 0, total: 0 });
  const [working, setWorking] = useState(false); // a click on Edit or Swap again is still being answered
  const [problemsOpen, setProblemsOpen] = useState(false);
  const options = useStore((s) => s.options);
  const video = useRef<HTMLVideoElement>(null);
  const playUntil = useRef<number | null>(null);
  const src = resultUrl(result.name);
  const loaded = (width: number, height: number) => { viewport.setMedia(width, height); setSize({ width, height }); };
  const toggle = () => {
    playUntil.current = null;
    if (video.current?.paused) video.current.play().catch(() => {});
    else video.current?.pause();
  };
  /** Play a stretch with a little before and after it: alone it may be over in a blink. */
  const jump = (start: number, end: number) => {
    const element = video.current;
    if (!element) return;
    const dur = element.duration;
    if (!Number.isFinite(dur) || dur <= 0) {
      playUntil.current = null;
      element.currentTime = Math.max(0, start - 0.7);
      element.play().catch(() => {});
      return;
    }
    const from = Math.min(Math.max(0, start - 0.7), Math.max(0, dur - 0.1));
    playUntil.current = Math.min(Math.max(end + 0.7, from + 0.1), dur);
    element.currentTime = from;
    element.play().catch(() => {});
  };
  // the picture moves out of the way of the problem finder
  useEffect(() => {
    const panel = problemsOpen ? document.querySelector<HTMLElement>(".stage-problems") : null;
    if (!panel) return;
    const observer = new ResizeObserver(() => {
      const beside = panel.offsetWidth < (panel.offsetParent?.clientWidth ?? 0) * 0.7;
      viewport.setRoom(beside ? 0 : panel.offsetHeight, beside ? panel.offsetWidth : 0);
    });
    observer.observe(panel);
    return () => { observer.disconnect(); viewport.setRoom(0); };
  }, [problemsOpen, viewport]);
  const again = async (act: () => Promise<void>) => {
    if (working) return;
    setWorking(true);
    try { await act(); } finally { setWorking(false); }
  };
  return (
    <>
      <div className="stage-tilt">
        <div className="stage-plane" style={size ?? { opacity: 0 }}>
          <div className="stage-pane" style={size ?? undefined}>
            {result.kind === "image" ? (
              <img src={src} alt={`Finished file ${result.name}`} draggable={false} onError={() => setFailed(true)}
                onLoad={(event) => loaded(event.currentTarget.naturalWidth, event.currentTarget.naturalHeight)} />
            ) : (
              <video ref={video} src={src} playsInline autoPlay loop muted={muted} onError={() => setFailed(true)}
                onLoadedMetadata={(event) => { loaded(event.currentTarget.videoWidth, event.currentTarget.videoHeight); setTime({ now: 0, total: safeDuration(event.currentTarget.duration) }); }}
                onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
                onTimeUpdate={(event) => {
                  const now = Number.isFinite(event.currentTarget.currentTime) ? Math.max(0, event.currentTarget.currentTime) : 0;
                  setTime({ now, total: safeDuration(event.currentTarget.duration) });
                  if (playUntil.current !== null && now >= playUntil.current) {
                    playUntil.current = null;
                    event.currentTarget.pause();
                  }
                }} />
            )}
          </div>
        </div>
      </div>
      {failed && <p className="stage-notice" role="alert">⚠️ This file cannot be shown here. You can still download it.</p>}
      <div className="stage-top">
        <div className="stage-bar stage-ui">
          <Button look="ghost" emoji="↩️" onClick={() => view(null)}>Back to editing</Button>
          <span className="stage-result-name">🎉 <strong title={result.name}>{result.name}</strong></span>
          <IconButton emoji="✂️" text="Edit" label="Edit this file in the editor" disabled={working}
            onClick={() => void again(() => useEditor.getState().openResult(result.name))} />
          <IconButton emoji="🔁" text="Swap again" label="Swap this file again in the Studio" disabled={working}
            onClick={() => void again(() => useStore.getState().swapResult(result.name))} />
          {result.kind === "video" && <Button look={problemsOpen ? "soft" : "ghost"} emoji="🔎" aria-pressed={problemsOpen}
            onClick={() => setProblemsOpen((open) => !open)}>Find problems</Button>}
          {result.kind === "video" && <Button look="ghost" className="stage-compress" title="Shrink this video in Convert"
            onClick={() => useStore.getState().openInConverter("result", result.name)}><Icon name="convert" size={17} />Compress</Button>}
          {asking ? (
            <>
              <Button look="soft" className="stage-danger" onClick={() => void remove(result.name)}>Delete for good</Button>
              <Button look="ghost" onClick={() => setAsking(false)}>Keep</Button>
            </>
          ) : <IconButton emoji="🗑️" text="Delete" label="Delete this file" onClick={() => setAsking(true)} />}
          <a className="btn btn-solid" href={resultUrl(result.name, true)} download={result.name}><span className="btn-emoji" aria-hidden>⬇️</span><span>Download</span></a>
        </div>
      </div>
      <div className="stage-bottom">
        {result.kind === "video" ? (
          <div className="stage-bar stage-player stage-ui">
            <IconButton emoji={playing ? "⏸️" : "▶️"} text={playing ? "Pause" : "Play"} label={playing ? "Pause" : "Play"} disabled={failed} onClick={toggle} />
            <input type="range" min={0} max={time.total || 1} step={0.01} value={time.now} disabled={failed} aria-label="Position" aria-valuetext={clock(time.now)}
              style={{ "--fill": `${Math.min(100, (time.now / (time.total || 1)) * 100)}%` } as CSSProperties}
              onChange={(event) => { playUntil.current = null; if (video.current) video.current.currentTime = Number(event.target.value); }} />
            <span className="mono">{clock(time.now)} / {clock(time.total)}</span>
            <IconButton emoji={muted ? "🔇" : "🔊"} text={muted ? "Muted" : "Sound"} label={muted ? "Sound on" : "Sound off"} disabled={failed} onClick={() => setMuted(!muted)} />
          </div>
        ) : <span />}
        <ZoomBar viewport={viewport} />
        <p className="stage-bar stage-facts mono stage-result-facts">{size && `${size.width}×${size.height} · `}{(result.size / 2 ** 20).toFixed(1)} MB</p>
      </div>
      {size && <MiniMap viewport={viewport} src={result.kind === "image" ? src : null} aspect={size.width / size.height} />}
      {result.kind === "video" && <ProblemFinder result={result} open={problemsOpen} onClose={() => setProblemsOpen(false)}
        onJump={jump} duration={time.total} currentOptions={options} />}
    </>
  );
}
