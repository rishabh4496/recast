import { useEffect, useMemo, useRef, useState, type ChangeEvent, type KeyboardEvent, type ReactNode } from "react";
import { frameUrl, resultUrl } from "../api/client";
import type { Result, Target } from "../api/types";
import { useStore } from "../store";
import { Button, Panel, Segmented } from "../ui/ui";
import { useEditor } from "./store";
import "./bin.css";

type Group = "files" | "results";

const GROUPS: { value: Group; label: string; emoji: string }[] = [
  { value: "files", label: "Your files", emoji: "🎬" },
  { value: "results", label: "Finished", emoji: "✨" },
];
const ACCEPT = "image/*,video/*,.mkv,.avi,.mov,.webm,.webp,.gif,.m4v,.wmv";

function clock(seconds: number) {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = String(total % 60).padStart(2, "0");
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${secs}` : `${minutes}:${secs}`;
}

function megabytes(bytes: number) {
  const mb = bytes / (1024 * 1024);
  if (mb >= 10) return `${mb.toFixed(0)} MB`;
  if (mb < 0.01) return "< 0.01 MB";
  return `${mb.toFixed(mb >= 0.1 ? 1 : 2)} MB`;
}

function isFileDrag(event: DragEvent) {
  return event.dataTransfer?.types.includes("Files") ?? false;
}

/** Drop zone attached to the whole Panel element so even the header accepts dropped files. */
function usePanelDrop(onFiles: (files: File[]) => void) {
  const bodyRef = useRef<HTMLDivElement>(null);
  const onFilesRef = useRef(onFiles);
  onFilesRef.current = onFiles;
  const [over, setOver] = useState(false);

  useEffect(() => {
    const panel = bodyRef.current?.closest("section");
    if (!panel) return;
    const onDragOver = (event: DragEvent) => {
      if (!isFileDrag(event)) return;
      event.preventDefault();
      setOver(true);
    };
    const onDragLeave = (event: DragEvent) => {
      if (!panel.contains(event.relatedTarget as Node | null)) setOver(false);
    };
    const onDrop = (event: DragEvent) => {
      if (!isFileDrag(event)) return;
      event.preventDefault();
      setOver(false);
      const files = Array.from(event.dataTransfer?.files ?? []);
      if (files.length) onFilesRef.current(files);
    };
    const onEnd = () => setOver(false);
    panel.addEventListener("dragover", onDragOver);
    panel.addEventListener("dragleave", onDragLeave);
    panel.addEventListener("drop", onDrop);
    window.addEventListener("dragend", onEnd);
    return () => {
      panel.removeEventListener("dragover", onDragOver);
      panel.removeEventListener("dragleave", onDragLeave);
      panel.removeEventListener("drop", onDrop);
      window.removeEventListener("dragend", onEnd);
    };
  }, []);

  return { bodyRef, over };
}

export function Bin() {
  const [group, setGroup] = useState<Group>("files");
  const [addingResult, setAddingResult] = useState<string | null>(null);
  const resultLock = useRef(false);
  const mountedRef = useRef(true);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const targets = useStore((s) => s.targets);
  const results = useStore((s) => s.results);
  const uploading = useStore((s) => s.uploading === "targets");
  const clips = useEditor((s) => s.clips);
  const busyAdding = useEditor((s) => s.busy === "adding");
  const adding = busyAdding || uploading;

  const addFiles = (files: File[]) => {
    if (!files.length) return;
    if (uploading) return useStore.getState().toast("One moment, other files are still being added ⏳");
    setGroup("files");
    void useEditor.getState().addFiles(files);
  };
  const { bodyRef, over } = usePanelDrop(addFiles);

  const videos = useMemo(() => targets.filter((target) => target.kind === "video"), [targets]);
  const hasBothFiles = videos.length > 0 && targets.length > videos.length;
  const newestResults = useMemo(() => [...results].sort((a, b) => b.created - a.created), [results]);
  const hasBothResults = useMemo(
    () => results.some((r) => r.kind === "video") && results.some((r) => r.kind === "image"),
    [results],
  );

  const clipCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const clip of clips) counts.set(clip.target_id, (counts.get(clip.target_id) ?? 0) + 1);
    return counts;
  }, [clips]);

  const resultCounts = useMemo(() => {
    const targetNames = new Map(targets.map((target) => [target.id, target.name]));
    const counts = new Map<string, number>();
    for (const clip of clips) {
      const name = targetNames.get(clip.target_id);
      if (name) counts.set(name, (counts.get(name) ?? 0) + 1);
    }
    return counts;
  }, [clips, targets]);

  const addResult = async (name: string) => {
    if (resultLock.current || adding) return;
    resultLock.current = true;
    setAddingResult(name);
    try {
      const target = await useStore.getState().useResult(name);
      if (!mountedRef.current) return;
      if (target) useEditor.getState().add([target.id]);
    } finally {
      resultLock.current = false;
      if (mountedRef.current) setAddingResult(null);
    }
  };

  const onGroupKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const index = GROUPS.findIndex((item) => item.value === group);
    const next = (index + (event.key === "ArrowRight" ? 1 : -1) + GROUPS.length) % GROUPS.length;
    setGroup(GROUPS[next].value);
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    buttons[next]?.focus();
  };

  const actions = clips.length > 0 ? (
    <Button look="ghost" className="bin-clear" title="Start a new edit (Ctrl+Z brings this back)" onClick={() => useEditor.getState().clear()}>
      Start over
    </Button>
  ) : null;

  return (
    <Panel className="edit-bin" title="Files" emoji="📁" actions={actions}>
      <div ref={bodyRef} className="bin-body" data-over={over}>
        <div className="bin-top">
          <Button look="soft" emoji={adding ? "⏳" : "➕"} className="bin-upload" disabled={adding} aria-busy={adding}
            onClick={() => inputRef.current?.click()}>
            {adding ? "Adding…" : "Add files"}
          </Button>
          <input ref={inputRef} type="file" accept={ACCEPT} multiple hidden
            onChange={(event: ChangeEvent<HTMLInputElement>) => {
              addFiles(Array.from(event.target.files ?? []));
              event.target.value = "";
            }} />
          <div onKeyDown={onGroupKey}>
            <Segmented label="File groups" value={group} options={GROUPS} onChange={setGroup} />
          </div>
          {group === "files" && videos.length >= 2 && (
            <Button look="soft" emoji="🎞️" className="bin-all" onClick={() => useEditor.getState().add(videos.map((video) => video.id))}>
              Add all {videos.length} videos
            </Button>
          )}
          {((group === "files" && hasBothFiles) || (group === "results" && hasBothResults)) && (
            <p className="bin-hint">Photos are edited alone, so adding one starts a new edit.</p>
          )}
          {adding && <p className="bin-progress" role="status">Adding files…</p>}
        </div>

        <div className="bin-scroll">
          {group === "files" ? (
            targets.length > 0 ? (
              <ul className="bin-list" aria-label="Your files">
                {targets.map((target) => (
                  <TargetCard key={target.id} target={target} count={clipCounts.get(target.id) ?? 0}
                    onAdd={() => useEditor.getState().add([target.id])} />
                ))}
              </ul>
            ) : !adding ? (
              <div className="bin-empty">
                <span className="bin-empty-emoji" aria-hidden>🎞️</span>
                <p>No files yet. Add photos or videos, or drop them here to start editing.</p>
              </div>
            ) : null
          ) : newestResults.length > 0 ? (
            <ul className="bin-list" aria-label="Finished files">
              {newestResults.map((result) => (
                <ResultCard key={result.name} result={result} count={resultCounts.get(result.name) ?? 0}
                  busy={addingResult === result.name} disabled={addingResult !== null || adding}
                  onAdd={() => void addResult(result.name)} />
              ))}
            </ul>
          ) : (
            <div className="bin-empty">
              <span className="bin-empty-emoji" aria-hidden>✨</span>
              <p>No finished files yet. Saved edits and swaps appear here so you can edit them again.</p>
            </div>
          )}
        </div>

        {over && (
          <div className="bin-drop-note" aria-hidden>
            <span>📥 Drop files to add them</span>
          </div>
        )}
      </div>
    </Panel>
  );
}

function Card({ name, meta, count, busy, disabled, media, onAdd, onHover }: {
  name: string; meta: string; count: number; busy?: boolean; disabled?: boolean; media: ReactNode;
  onAdd(): void; onHover?(active: boolean): void;
}) {
  return (
    <li className="bin-card" data-in-edit={count > 0} data-busy={busy || undefined}
      onPointerEnter={() => onHover?.(true)} onPointerLeave={() => onHover?.(false)}
      onFocus={() => onHover?.(true)} onBlur={() => onHover?.(false)}>
      <div className="bin-thumb">{media}</div>
      <div className="bin-info">
        <strong className="bin-name" title={name}>{name}</strong>
        <span className="bin-meta">{meta}</span>
        {count > 0 && <span className="bin-count">{count}× in the edit</span>}
      </div>
      <div className="bin-foot">
        <Button look="soft" emoji={busy ? "⏳" : "➕"} className="bin-add" disabled={disabled}
          aria-label={`Add ${name} to the edit`} aria-busy={busy || undefined} title={name} onClick={onAdd}>
          {busy ? "Adding…" : "Add"}
        </Button>
      </div>
    </li>
  );
}

function TargetCard({ target, count, onAdd }: { target: Target; count: number; onAdd(): void }) {
  const meta = target.kind === "video"
    ? `${clock(target.duration)} · ${target.width}×${target.height}`
    : `Photo · ${target.width}×${target.height}`;
  return (
    <Card name={target.name} meta={meta} count={count} onAdd={onAdd}
      media={<img src={frameUrl(target.id, 0, 240)} alt="" loading="lazy" draggable={false} />} />
  );
}

function ResultCard({ result, count, busy, disabled, onAdd }: {
  result: Result; count: number; busy: boolean; disabled: boolean; onAdd(): void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const src = resultUrl(result.name);
  const meta = `${result.kind === "video" ? "Video" : "Photo"} · ${megabytes(result.size)}`;
  const preview = (active: boolean) => {
    const video = videoRef.current;
    if (!video) return;
    if (active) video.play().catch(() => {}); // rejects if the pointer leaves first
    else { video.pause(); video.currentTime = 0; }
  };
  return (
    <Card name={result.name} meta={meta} count={count} busy={busy} disabled={disabled} onAdd={onAdd} onHover={preview}
      media={result.kind === "video"
        ? <video ref={videoRef} src={src} muted playsInline preload="metadata" />
        : <img src={src} alt="" loading="lazy" draggable={false} />} />
  );
}
