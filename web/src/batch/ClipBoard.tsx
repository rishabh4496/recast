import { useId, useMemo, useRef, useState, type ChangeEvent, type DragEvent } from "react";
import { frameUrl } from "../api/client";
import type { Target } from "../api/types";
import { isVideoFileName } from "../convert/helpers";
import { modelCards } from "../controls/modelInfo";
import { isPainted } from "../paint/strokes";
import { missingFor, setupFor, useStore } from "../store";
import { Button, Panel } from "../ui/ui";

const MEDIA_TYPES = "image/*,video/*,.mp4,.m4v,.mkv,.mov,.webm,.avi,.mpeg,.mpg,.wmv,.ts";
const isImageFileName = (name: string) => /\.(?:png|jpe?g|webp|bmp|gif|avif|tiff?)$/i.test(name);
export const isMediaFile = (file: Pick<File, "name" | "type">) =>
  file.type.startsWith("image/") || file.type.startsWith("video/") || isVideoFileName(file.name) || isImageFileName(file.name);
const isFileDrag = (event: DragEvent) => event.dataTransfer.types.includes("Files");

export function ClipBoard({ selectedIds, onSelectionChange }: {
  selectedIds: string[];
  onSelectionChange(ids: string[]): void;
}) {
  const targets = useStore((s) => s.targets);
  const adding = useStore((s) => s.uploading === "targets");
  const addTargets = useStore((s) => s.addTargets);
  const setOwnSetup = useStore((s) => s.setOwnSetup);
  const setSkipped = useStore((s) => s.setSkipped);
  const toast = useStore((s) => s.toast);
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const selected = useMemo(() => new Set(selectedIds), [selectedIds]);
  const allSelected = targets.length > 0 && targets.every((target) => selected.has(target.id));

  const addFiles = (files: File[]) => {
    const media = files.filter(isMediaFile);
    if (media.length < files.length) toast("Some files were skipped. Add photos or videos only.");
    void addTargets(media);
  };
  const pickAll = () => onSelectionChange(allSelected ? [] : targets.map((target) => target.id));
  const updateSelection = (id: string, checked: boolean) => onSelectionChange(
    checked ? (selectedIds.includes(id) ? selectedIds : [...selectedIds, id]) : selectedIds.filter((other) => other !== id),
  );
  const setSelectedSkipped = (value: boolean) => selectedIds.forEach((id) => setSkipped(id, value));

  return (
    <Panel className="bat-board">
      <header className="bat-section-head">
        <div>
          <h2><span aria-hidden>🎞️</span> Clips</h2>
          <p>Tick clips to change only those. With none ticked, you change the settings they share.</p>
        </div>
        <Button look="soft" emoji="➕" disabled={adding} onClick={() => input.current?.click()}>
          {adding ? "Adding clips" : "Add clips"}
        </Button>
        <input ref={input} type="file" accept={MEDIA_TYPES} multiple hidden
          onChange={(event: ChangeEvent<HTMLInputElement>) => {
            addFiles(Array.from(event.target.files ?? []));
            event.target.value = "";
          }} />
      </header>

      {targets.length > 0 && (
        <div className="bat-selection-tools">
          <label className="bat-select-all">
            <input type="checkbox" checked={allSelected} onChange={pickAll} aria-label={allSelected ? "Clear clip selection" : "Select all clips"} />
            <span>{allSelected ? "All clips selected" : "Select all clips"}</span>
          </label>
          {selectedIds.length > 0 && (
            <div className="bat-bulk-actions" aria-label="Actions for selected clips">
              <span>{selectedIds.length} selected</span>
              <Button look="ghost" emoji="🧩" onClick={() => selectedIds.forEach((id) => setOwnSetup(id, true))}>Make own settings</Button>
              <Button look="ghost" emoji="🔗" onClick={() => selectedIds.forEach((id) => setOwnSetup(id, false))}>Use shared settings</Button>
              <Button look="ghost" emoji="⏭️" onClick={() => setSelectedSkipped(true)}>Skip selected</Button>
              <Button look="ghost" emoji="✅" onClick={() => setSelectedSkipped(false)}>Include selected</Button>
              <Button look="ghost" onClick={() => onSelectionChange([])}>Clear selection</Button>
            </div>
          )}
        </div>
      )}

      <div className="bat-drop-zone" data-over={over}
        onDragOver={(event) => {
          if (!isFileDrag(event)) return;
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false);
        }}
        onDrop={(event) => {
          if (!isFileDrag(event)) return;
          event.preventDefault();
          setOver(false);
          addFiles(Array.from(event.dataTransfer.files));
        }}>
        {targets.length ? (
          <ul className="bat-clip-list">
            {targets.map((target) => (
              <ClipCard key={target.id} target={target} selected={selected.has(target.id)}
                onSelect={(checked) => updateSelection(target.id, checked)} />
            ))}
          </ul>
        ) : (
          <div className="bat-empty">
            <span aria-hidden>📥</span>
            <strong>Your clip board is empty.</strong>
            <p>Add a photo or video, or drop files into this space.</p>
            <Button look="soft" emoji="➕" disabled={adding} onClick={() => input.current?.click()}>
              {adding ? "Adding clips" : "Add photos or videos"}
            </Button>
          </div>
        )}
        {adding && <p className="bat-upload-status" role="status">Adding your clips…</p>}
      </div>
    </Panel>
  );
}

function ClipCard({ target, selected, onSelect }: { target: Target; selected: boolean; onSelect(checked: boolean): void }) {
  const trim = useStore((s) => s.trims[target.id]);
  const skipped = useStore((s) => Boolean(s.skipped[target.id]));
  const own = useStore((s) => Boolean(s.setups[target.id]));
  const setup = useStore((s) => setupFor(s, target.id));
  const sources = useStore((s) => s.sources);
  const catalogue = useStore((s) => s.catalogue);
  const missing = useStore((s) => missingFor(s, target.id));
  const painted = useStore((s) => isPainted(s.paint[target.id]));
  const hasShared = useStore((s) => Boolean(s.shared));
  const setOwnSetup = useStore((s) => s.setOwnSetup);
  const setSkipped = useStore((s) => s.setSkipped);
  const duplicateTarget = useStore((s) => s.duplicateTarget);
  const removeTarget = useStore((s) => s.removeTarget);
  const selectTarget = useStore((s) => s.selectTarget);
  const setPage = useStore((s) => s.setPage);
  const [confirming, setConfirming] = useState(false);
  const checkId = useId();
  const start = trim?.[0] ?? 0;
  const frames = trim ? trim[1] - trim[0] : target.frames;
  const duration = target.fps > 0 ? `${(frames / target.fps).toFixed(1)} sec` : "Photo";
  const sourceName = sources.find((source) => source.id === setup?.sourceId)?.name ?? "No face yet";
  const enhancer = modelCards("enhancers", catalogue?.enhancers ?? []).find((model) => model.id === setup?.options.enhancer)?.name ?? setup?.options.enhancer ?? "Loading";
  const who = setup?.options.mode === "all" ? "Everyone" : setup?.options.mode === "first" ? "First face" :
    setup?.options.mode === "in_order" ? "Faces in order" : "Chosen people";
  const format = target.kind === "video" ? setup?.options.video_format.toUpperCase() : setup?.options.image_format.toUpperCase();
  const summary = setup
    ? `${who} · ${sourceName} · ${enhancer} at ${setup.options.resolution} · ${setup.options.expression === "none" ? "No expression" : setup.options.expression} · ${format}${target.kind === "video" && setup.options.steady_video ? " · Steady video" : ""}`
    : "Settings are loading";
  const openStudio = () => {
    selectTarget(target.id);
    setPage("studio");
  };

  return (
    <li className="bat-clip" data-selected={selected} data-skipped={skipped}>
      <label className="bat-clip-check">
        <input id={checkId} type="checkbox" checked={selected} onChange={(event) => onSelect(event.target.checked)} aria-label={`Select ${target.name} to edit together`} />
      </label>
      <label htmlFor={checkId}><img className="bat-thumb" src={frameUrl(target.id, start, 320)} alt="" loading="lazy" /></label>
      <div className="bat-clip-main">
        <div className="bat-clip-title">
          <strong title={target.name}>{target.name}</strong>
          <span className="bat-clip-length">{duration} · {frames} {frames === 1 ? "frame" : "frames"}</span>
        </div>
        <div className="bat-clip-state">
          <span className={`bat-setup-badge${own ? " is-own" : ""}`}>{own ? "Own settings" : "Shared settings"}</span>
          {painted && <span className="bat-painted-chip" role="status">🖌️ Painted</span>}
          <button type="button" className="bat-participation" aria-pressed={!skipped} onClick={() => setSkipped(target.id, !skipped)}>
            <span aria-hidden>{skipped ? "⏭️" : "✅"}</span> {skipped ? "Skipped" : "In batch"}
          </button>
          {missing ? <span className="bat-missing" role="status">Needs a face</span> : <span className="bat-ready-chip">Ready</span>}
        </div>
        <p className="bat-setup-summary" title={summary}>{summary}</p>
        {missing && <p className="bat-missing-line">{missing}</p>}
        <div className="bat-clip-actions">
          <Button look="ghost" emoji={own ? "🔗" : "🧩"} disabled={!own && !hasShared}
            onClick={() => setOwnSetup(target.id, !own)}>{own ? "Use shared settings" : "Make own settings"}</Button>
          <Button look="ghost" emoji="🪞" onClick={() => void duplicateTarget(target.id)}>Duplicate</Button>
          <Button look="ghost" emoji="🎛️" onClick={openStudio}>Open in studio</Button>
          {confirming ? (
            <span className="bat-delete-confirm">
              <span>Delete this clip?</span>
              <Button look="ghost" emoji="🗑️" onClick={() => { setConfirming(false); void removeTarget(target.id); }}>Delete for good</Button>
              <Button look="ghost" onClick={() => setConfirming(false)}>Keep</Button>
            </span>
          ) : (
            <Button look="ghost" emoji="🗑️" onClick={() => setConfirming(true)}>Remove</Button>
          )}
        </div>
      </div>
    </li>
  );
}
