import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import { modelsApi } from "../api/models";
import type { ManagedModel, ModelKind, ModelsState, SwapOptions } from "../api/types";
import { modelCards } from "../controls/modelInfo";
import { useStore } from "../store";
import { Button, Segmented } from "../ui/ui";
import { errorText, formatBytes } from "./format";
import { ModelCard } from "./ModelCard";
import "./models.css";

const GROUPS: { kind: ModelKind; title: string; emoji: string; hint: string }[] = [
  { kind: "swappers", title: "Face swappers", emoji: "🪪", hint: "Puts the new face onto the person." },
  { kind: "enhancers", title: "Enhancers", emoji: "✨", hint: "Sharpens and repairs the swapped face." },
  { kind: "masks", title: "Masks", emoji: "🎭", hint: "Decides what is kept untouched: hair, hands, glasses." },
];

type Filter = "all" | "installed" | "missing";

const FILTER_OPTIONS: { value: Filter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "installed", label: "On this computer" },
  { value: "missing", label: "Not downloaded" },
];

type Segment = { key: string; label: string; bytes: number; pct: number; kind: "swappers" | "enhancers" | "masks" | "finder" | "leftovers" };

function buildDiskSummary(data: ModelsState): {
  segments: Segment[];
  sharedOverlap: boolean;
  totalUsed: number;
  freeSpace: number;
  ariaLabel: string;
} {
  const sumKind = (kind: ModelKind) =>
    data.models.reduce((sum, model) => sum + (model.installed && model.kind === kind ? Math.max(0, model.bytes) : 0), 0);

  const rawSwappers = sumKind("swappers");
  const rawEnhancers = sumKind("enhancers");
  const rawMasks = sumKind("masks");
  const rawFinder = Math.max(0, data.face_finder.bytes);
  const rawLeftovers = Math.max(0, data.leftovers.bytes);
  const totalUsed = Math.max(0, data.disk.models);
  const freeSpace = Math.max(0, data.disk.free);

  const rawModelSum = rawSwappers + rawEnhancers + rawMasks;
  const nonModelSum = rawFinder + rawLeftovers;
  const rawTotal = rawModelSum + nonModelSum;

  let swappers = rawSwappers;
  let enhancers = rawEnhancers;
  let masks = rawMasks;
  let finder = rawFinder;
  let leftovers = rawLeftovers;
  let sharedOverlap = false;

  if (totalUsed > 0 && rawTotal > totalUsed) {
    sharedOverlap = true;
    const modelBudget = Math.max(0, totalUsed - nonModelSum);
    if (nonModelSum <= totalUsed && rawModelSum > 0) {
      const scale = modelBudget / rawModelSum;
      swappers = rawSwappers * scale;
      enhancers = rawEnhancers * scale;
      masks = rawMasks * scale;
    } else if (rawTotal > 0) {
      const scale = totalUsed / rawTotal;
      swappers = rawSwappers * scale;
      enhancers = rawEnhancers * scale;
      masks = rawMasks * scale;
      finder = rawFinder * scale;
      leftovers = rawLeftovers * scale;
    }
  }

  const barTotal = totalUsed > 0 ? totalUsed : Math.max(0, swappers + enhancers + masks + finder + leftovers);
  const parts: Omit<Segment, "pct">[] = [
    { key: "swappers", label: "Face swappers", bytes: swappers, kind: "swappers" },
    { key: "enhancers", label: "Enhancers", bytes: enhancers, kind: "enhancers" },
    { key: "masks", label: "Masks", bytes: masks, kind: "masks" },
    { key: "finder", label: "Face finder", bytes: finder, kind: "finder" },
    { key: "leftovers", label: "Leftovers", bytes: leftovers, kind: "leftovers" },
  ];

  let usedPct = 0;
  const segments: Segment[] = parts.map((part) => {
    const rawPct = barTotal > 0 ? (part.bytes / barTotal) * 100 : 0;
    const pct = Math.max(0, Math.min(100 - usedPct, rawPct));
    usedPct += pct;
    return { ...part, pct };
  });

  const nonZero = segments.filter((seg) => seg.bytes > 0);
  const ariaLabel = nonZero.length
    ? `Model disk space: ${formatBytes(totalUsed)} used, ${formatBytes(freeSpace)} free. ${nonZero.map((seg) => `${seg.label} ${formatBytes(seg.bytes)}`).join(", ")}.`
    : `Model disk space: ${formatBytes(totalUsed)} used, ${formatBytes(freeSpace)} free.`;

  return { segments, sharedOverlap, totalUsed, freeSpace, ariaLabel };
}

function isModelInUse(options: SwapOptions | null, kind: ModelKind, id: string): boolean {
  if (!options) return false;
  if (kind === "swappers") return options.swapper === id;
  if (kind === "enhancers") return options.enhancer === id;
  return options.mask === id;
}

const refKey = (kind: ModelKind, id: string) => `${kind}/${id}`;

export function ModelsSection() {
  const modelsState = useStore((s) => s.modelsState);
  const setModelsState = useStore((s) => s.setModelsState);
  const options = useStore((s) => s.options);
  const toast = useStore((s) => s.toast);

  const [filter, setFilter] = useState<Filter>("all");
  const [readOnly, setReadOnly] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [cleaning, setCleaning] = useState(false);
  const [cleanError, setCleanError] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const diskHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const mountedRef = useRef(true);
  const modelsSeenRef = useRef(modelsState);
  modelsSeenRef.current = modelsState;

  const loadModels = useCallback(async () => {
    const before = modelsSeenRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await modelsApi.list();
      if (!mountedRef.current) return;
      // Do not overwrite a fresher live update that arrived while the request was in flight.
      if (useStore.getState().modelsState === before) setModelsState(data);
    } catch (caught) {
      if (mountedRef.current) setLoadError(errorText(caught));
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, [setModelsState]);

  useEffect(() => {
    mountedRef.current = true;
    void loadModels();
    api.me().then(
      (me) => { if (mountedRef.current) setReadOnly(!me.local); },
      () => { if (mountedRef.current) setReadOnly(false); },
    );
    return () => { mountedRef.current = false; };
  }, [loadModels]);

  const cardLookup = useMemo(() => {
    const map = new Map<string, ReturnType<typeof modelCards>[number]>();
    if (!modelsState) return map;
    for (const group of GROUPS) {
      const items = modelsState.models
        .filter((model) => model.kind === group.kind)
        .map((model) => ({ id: model.id, installed: model.installed, download_mb: model.download_mb }));
      for (const card of modelCards(group.kind, items)) map.set(refKey(group.kind, card.id), card);
    }
    return map;
  }, [modelsState]);

  const disk = useMemo(() => (modelsState ? buildDiskSummary(modelsState) : null), [modelsState]);

  const totals = useMemo(() => {
    const all = modelsState?.models ?? [];
    return {
      all: all.length,
      installed: all.filter((model) => model.installed).length,
      missing: all.filter((model) => !model.installed).length,
    };
  }, [modelsState]);

  const grouped = useMemo(() => {
    if (!modelsState) return [];
    const matches = (model: ManagedModel) =>
      filter === "all" ? true : filter === "installed" ? model.installed : !model.installed;
    return GROUPS.map((group) => ({
      ...group,
      models: modelsState.models.filter((model) => model.kind === group.kind && matches(model)),
    })).filter((group) => group.models.length > 0);
  }, [filter, modelsState]);

  const applyServerState = useCallback((next: ModelsState) => {
    setModelsState(next);
  }, [setModelsState]);

  const handleDownload = useCallback(async (kind: ModelKind, id: string) => {
    const next = await modelsApi.download(kind, id);
    applyServerState(next);
    const name = cardLookup.get(refKey(kind, id))?.name ?? id;
    setAnnouncement(`Started downloading ${name}.`);
  }, [applyServerState, cardLookup]);

  const handleStop = useCallback(async (kind: ModelKind, id: string) => {
    const next = await modelsApi.stop(kind, id);
    applyServerState(next);
    const name = cardLookup.get(refKey(kind, id))?.name ?? id;
    setAnnouncement(`Stopped downloading ${name}.`);
  }, [applyServerState, cardLookup]);

  const handleRemove = useCallback(async (kind: ModelKind, id: string) => {
    const beforeBytes = modelsSeenRef.current?.models.find((m) => m.kind === kind && m.id === id)?.bytes ?? 0;
    const next = await modelsApi.remove(kind, id);
    applyServerState(next);
    const name = cardLookup.get(refKey(kind, id))?.name ?? id;
    const msg = beforeBytes > 0 ? `Deleted ${name}. Freed ${formatBytes(beforeBytes)}.` : `Deleted ${name}.`;
    setAnnouncement(msg);
    toast(msg);
    if (filter === "installed") window.requestAnimationFrame(() => diskHeadingRef.current?.focus());
  }, [applyServerState, cardLookup, filter, toast]);

  const handleClean = async () => {
    if (cleaning || !modelsState) return;
    const freed = modelsState.leftovers.bytes;
    setCleaning(true);
    setCleanError(null);
    try {
      const next = await modelsApi.clean();
      applyServerState(next);
      const msg = freed > 0 ? `Cleaned up ${formatBytes(freed)} of leftovers.` : "Leftovers cleaned up.";
      setAnnouncement(msg);
      toast(msg, "success");
      diskHeadingRef.current?.focus();
    } catch (caught) {
      if (mountedRef.current) setCleanError(errorText(caught));
    } finally {
      if (mountedRef.current) setCleaning(false);
    }
  };

  const hasLeftovers = !!modelsState && (modelsState.leftovers.bytes > 0 || modelsState.leftovers.count > 0);
  const leftoverLabel = modelsState && modelsState.leftovers.bytes > 0
    ? `Clean up (${formatBytes(modelsState.leftovers.bytes)})`
    : "Clean up";

  return (
    <section className="set-section mod-section" aria-labelledby="set-h-models">
      <header className="set-section-head">
        <h2 id="set-h-models"><span aria-hidden>🧠</span> Models</h2>
        <p>Manage the AI models on this computer. Download what you want, or delete extras to free up space.</p>
      </header>

      <div className="set-sr" role="status" aria-live="polite">{announcement}</div>

      {readOnly && (
        <p className="set-note" role="status">
          <span aria-hidden>📱</span>
          <span>You can look at models here. To download or delete them, open Settings on your computer.</span>
        </p>
      )}

      {!modelsState ? (
        loadError ? (
          <div className="set-error" role="alert">
            <span aria-hidden>⚠️</span>
            <span>{loadError}</span>
            <Button look="ghost" emoji="🔄" disabled={loading} onClick={() => void loadModels()}>
              Try again
            </Button>
          </div>
        ) : (
          <div className="set-card set-empty" role="status">
            <p>Waiting for the engine to send the list of models. This page fills in as soon as the engine answers.</p>
          </div>
        )
      ) : (
        <>
          {loadError && (
            <div className="set-error" role="alert">
              <span aria-hidden>⚠️</span>
              <span>{loadError}</span>
              <Button look="ghost" emoji="🔄" disabled={loading} onClick={() => void loadModels()}>
                Try again
              </Button>
            </div>
          )}

          {disk && (
            <div className="set-card mod-disk" aria-labelledby="mod-disk-heading">
              <div className="mod-disk-head">
                <div className="mod-disk-title">
                  <h3 id="mod-disk-heading" ref={diskHeadingRef} className="set-h3" tabIndex={-1}>
                    <span aria-hidden>💽</span> Disk space
                  </h3>
                  <p className="mod-disk-numbers mono">
                    <strong>{formatBytes(disk.totalUsed)}</strong> used · <span>{formatBytes(disk.freeSpace)}</span> free
                  </p>
                </div>
                {hasLeftovers && !readOnly && (
                  <Button
                    emoji="🧹"
                    disabled={cleaning}
                    onClick={() => void handleClean()}
                  >
                    {cleaning ? "Cleaning…" : leftoverLabel}
                  </Button>
                )}
              </div>

              <div className="mod-disk-bar" role="img" aria-label={disk.ariaLabel}>
                {disk.segments.map((seg) =>
                  seg.pct > 0 ? (
                    <span
                      key={seg.key}
                      className={`mod-disk-seg mod-seg-${seg.kind}`}
                      style={{ width: `${seg.pct}%` }}
                      title={`${seg.label}: ${formatBytes(seg.bytes)}`}
                    />
                  ) : null,
                )}
              </div>

              <ul className="mod-disk-legend">
                {disk.segments.map((seg) => (
                  <li key={seg.key} className="mod-legend-item" data-empty={seg.bytes <= 0 || undefined}>
                    <span className={`mod-legend-dot mod-seg-${seg.kind}`} aria-hidden />
                    <span className="mod-legend-label">{seg.label}</span>
                    <span className="mod-legend-size mono">{formatBytes(seg.bytes)}</span>
                  </li>
                ))}
              </ul>

              {disk.sharedOverlap && (
                <p className="set-hint">Some models share files, so the bar scales them to match real space on disk.</p>
              )}

              {modelsState.models_dir && (
                <p className="set-current">
                  <span className="set-current-label"><span aria-hidden>📌</span> Models folder</span>
                  <code className="mono">{modelsState.models_dir}</code>
                </p>
              )}

              {cleanError && (
                <div className="set-error" role="alert">
                  <span aria-hidden>⚠️</span>
                  <span>{cleanError}</span>
                  <Button look="ghost" emoji="🔄" disabled={cleaning} onClick={() => void handleClean()}>
                    Try again
                  </Button>
                </div>
              )}
            </div>
          )}

          <div className="mod-toolbar">
            <div className="mod-filter">
              <Segmented
                label="Show models"
                value={filter}
                options={FILTER_OPTIONS}
                onChange={setFilter}
              />
            </div>
            <p className="mod-summary" role="status">
              <span aria-hidden>💾</span> {totals.installed} of {totals.all} on this computer
            </p>
          </div>

          {grouped.length > 0 ? (
            grouped.map((group) => (
              <div key={group.kind} className="set-block">
                <h3 className="set-h3">
                  <span aria-hidden>{group.emoji}</span> {group.title}{" "}
                  <span className="set-count">{group.models.length}</span>
                </h3>
                <p className="set-hint">{group.hint}</p>
                <ul className="mod-grid">
                  {group.models.map((model) => {
                    const copy = cardLookup.get(refKey(group.kind, model.id)) ?? {
                      id: model.id,
                      installed: model.installed,
                      download_mb: model.download_mb,
                      emoji: "🧩",
                      name: model.id,
                      line: "",
                    };
                    const takesAlongNames = model.takes_along.map(
                      (ref) => cardLookup.get(refKey(ref.kind, ref.id))?.name ?? ref.id,
                    );
                    return (
                      <ModelCard
                        key={refKey(group.kind, model.id)}
                        model={model}
                        copy={copy}
                        inUse={isModelInUse(options, group.kind, model.id)}
                        takesAlongNames={takesAlongNames}
                        readOnly={readOnly}
                        onDownload={handleDownload}
                        onStop={handleStop}
                        onRemove={handleRemove}
                      />
                    );
                  })}
                </ul>
              </div>
            ))
          ) : (
            <div className="set-card set-empty" role="status">
              <span className="set-empty-emoji" aria-hidden>{filter === "missing" ? "🎉" : "📦"}</span>
              <h3 className="set-h3">
                {filter === "missing" ? "Nothing left to download" : "No models on this computer yet"}
              </h3>
              <p>
                {filter === "missing"
                  ? "Every model in the list is already ready on this computer."
                  : "Switch to All or Not downloaded to pick a model to fetch."}
              </p>
              <Button onClick={() => setFilter("all")}>Show all models</Button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
