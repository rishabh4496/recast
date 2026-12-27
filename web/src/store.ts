import { create } from "zustand";
import { api, ApiError, listen } from "./api/client";
import type { Catalogue, EngineInfo, Gpu, Job, Result, Selection, Source, SwapOptions, Target, TargetFace } from "./api/types";
import { themes, type ThemeId } from "./theme/themes";

export type Toast = { id: number; kind: "info" | "success" | "error"; text: string };
export type Preview = {
  url: string | null; // object URL of the swapped frame
  key: string | null; // `${targetId}:${frame}` that `url` shows
  loading: boolean; error: string | null; seconds: number | null;
};
export type Trim = [start: number, end: number]; // frames from 0, `end` exclusive

type State = {
  connected: boolean; engine: EngineInfo; gpu: Gpu | null; catalogue: Catalogue | null;
  sources: Source[]; sourceId: string | null;
  targets: Target[]; targetId: string | null;
  frame: number; // current frame of the current target, from 0
  playing: boolean; // the stage plays the original video and keeps `frame` up to date
  trims: Record<string, Trim>;
  people: Record<string, TargetFace[]>; // faces found per target
  peopleFrame: Record<string, number>; // the frame their boxes belong to
  assignments: Record<string, string>; // target face id -> source id
  options: SwapOptions | null; // null until the server has sent its defaults
  livePreview: boolean; preview: Preview;
  jobs: Job[]; results: Result[]; viewing: string | null; // result shown on the stage instead of the target
  uploading: "sources" | "targets" | null; findingFaces: boolean;
  themeId: ThemeId; calm: boolean; // calm: little or no motion
  toasts: Toast[];
};

type Actions = {
  init(): () => void;
  toast(text: string, kind?: Toast["kind"]): void;
  dismissToast(id: number): void;
  setTheme(id: ThemeId): void;
  setCalm(calm: boolean): void;
  addSources(files: File[]): Promise<void>;
  removeSource(id: string): Promise<void>;
  selectSource(id: string): void;
  moveSource(id: string, to: number): Promise<void>;
  addTargets(files: File[]): Promise<void>;
  removeTarget(id: string): Promise<void>;
  selectTarget(id: string): void;
  setFrame(frame: number): void; // clamped to the target
  setPlaying(playing: boolean): void;
  setTrim(id: string, trim: Trim): void; // clamped, at least one frame long
  findFaces(): Promise<void>; // in the current frame; also switches to mode "selected"
  assign(faceId: string, sourceId: string | null): void;
  setOption<K extends keyof SwapOptions>(key: K, value: SwapOptions[K]): void;
  setOptions(patch: Partial<SwapOptions>): void;
  resetOptions(): void;
  setLivePreview(on: boolean): void;
  refreshPreview(): Promise<void>;
  startJob(scope: "current" | "all"): Promise<void>;
  cancelJob(id: string): Promise<void>;
  view(result: string | null): void;
  deleteResult(name: string): Promise<void>;
};

const NO_PREVIEW: Preview = { url: null, key: null, loading: false, error: null, seconds: null };
const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const saved = <T,>(key: string, fallback: T): T => {
  try {
    return JSON.parse(localStorage.getItem(`recast.${key}`) ?? "null") ?? fallback;
  } catch {
    return fallback;
  }
};
const save = (key: string, value: unknown) => {
  try {
    localStorage.setItem(`recast.${key}`, JSON.stringify(value));
  } catch { /* private window */ }
};
const savedTheme = saved<ThemeId>("theme", themes[0].id);

let toastId = 0;
let previewTimer = 0;
let previewRequest: AbortController | null = null;

export const useStore = create<State & Actions>()((set, get) => {
  const fail = (error: unknown) => {
    if (error instanceof DOMException && error.name === "AbortError") return;
    get().toast(error instanceof Error ? error.message : String(error), "error");
  };
  const dropPreview = () => {
    previewRequest?.abort();
    const { url } = get().preview;
    if (url) URL.revokeObjectURL(url);
    set({ preview: NO_PREVIEW });
  };
  /** Ask for a fresh preview once things have been quiet for a moment. */
  const touch = (delay = 280) => {
    clearTimeout(previewTimer);
    if (get().livePreview && !get().playing) previewTimer = window.setTimeout(() => void get().refreshPreview(), delay);
  };
  const updateJob = (job: Job) => {
    const known = get().jobs.some((other) => other.id === job.id);
    const before = get().jobs.find((other) => other.id === job.id)?.state;
    set({ jobs: known ? get().jobs.map((other) => (other.id === job.id ? job : other)) : [...get().jobs, job] });
    if (before === job.state) return;
    if (job.state === "done") {
      get().toast(job.message === "Finished" ? "Your swap is ready 🎉" : job.message, "success");
      api.results().then((results) => set({ results, viewing: job.results[0] ?? null })).catch(fail);
    } else if (job.state === "error") get().toast(job.message, "error");
    if (["done", "error", "cancelled"].includes(job.state)) touch();
  };

  return {
    connected: false, engine: { state: "starting", message: "Connecting", provider: null }, gpu: null, catalogue: null,
    sources: [], sourceId: null, targets: [], targetId: null, frame: 0, playing: false, trims: {},
    people: {}, peopleFrame: {}, assignments: {}, options: null, livePreview: true, preview: NO_PREVIEW,
    jobs: [], results: [], viewing: null, uploading: null, findingFaces: false,
    themeId: themes.some((t) => t.id === savedTheme) ? savedTheme : themes[0].id,
    calm: saved("calm", matchMedia("(prefers-reduced-motion: reduce)").matches),
    toasts: [],

    init() {
      const load = async () => {
        const [catalogue, sources, targets, results] = await Promise.all([api.options(), api.sources(), api.targets(), api.results()]);
        const { sourceId, targetId } = get();
        const trims = Object.fromEntries(targets.map((t) => [t.id, get().trims[t.id] ?? ([0, t.frames] as Trim)]));
        set({
          catalogue, sources, targets, results, trims,
          options: get().options ?? { ...catalogue.defaults, ...pick(saved("options", {}), catalogue.defaults) },
          sourceId: sources.some((s) => s.id === sourceId) ? sourceId : (sources[0]?.id ?? null),
          targetId: targets.some((t) => t.id === targetId) ? targetId : (targets[0]?.id ?? null),
        });
        touch();
      };
      const stopListening = listen(
        (event) => {
          if (event.type === "job") return updateJob(event.job);
          set({ engine: event.engine });
          if (event.type === "hello") {
            set({ jobs: event.jobs });
            load().catch(fail);
          } else touch();
        },
        (connected) => set({ connected }),
      );
      const poll = () => {
        if (!document.hidden && get().connected) api.status().then(({ engine, gpu }) => set({ engine, gpu })).catch(() => {});
      };
      const timer = window.setInterval(poll, 3000);
      return () => { stopListening(); clearInterval(timer); clearTimeout(previewTimer); };
    },

    toast(text, kind = "info") {
      if (get().toasts.some((toast) => toast.text === text)) return;
      const id = ++toastId;
      set({ toasts: [...get().toasts.slice(-3), { id, kind, text }] });
      window.setTimeout(() => get().dismissToast(id), kind === "error" ? 9000 : 4500);
    },
    dismissToast: (id) => set({ toasts: get().toasts.filter((toast) => toast.id !== id) }),
    setTheme(themeId) { save("theme", themeId); set({ themeId }); },
    setCalm(calm) { save("calm", calm); set({ calm }); },

    async addSources(files) {
      if (!files.length) return;
      set({ uploading: "sources" });
      try {
        const added = await api.addSources(files);
        set({ sources: [...get().sources, ...added], sourceId: added[0]?.id ?? get().sourceId });
        touch();
      } catch (error) { fail(error); } finally { set({ uploading: null }); }
    },
    async removeSource(id) {
      try {
        await api.deleteSource(id);
        const sources = get().sources.filter((source) => source.id !== id);
        set({
          sources, sourceId: get().sourceId === id ? (sources[0]?.id ?? null) : get().sourceId,
          assignments: Object.fromEntries(Object.entries(get().assignments).filter(([, source]) => source !== id)),
        });
        if (sources.length) touch(); else dropPreview();
      } catch (error) { fail(error); }
    },
    selectSource(sourceId) { set({ sourceId }); touch(); },
    async moveSource(id, to) {
      const before = get().sources, sources = before.filter((source) => source.id !== id);
      sources.splice(clamp(to, 0, sources.length), 0, before.find((source) => source.id === id)!);
      set({ sources });
      try {
        await api.orderSources(sources.map((source) => source.id));
        if (get().options?.mode === "in_order") touch();
      } catch (error) { set({ sources: before }); fail(error); }
    },

    async addTargets(files) {
      if (!files.length) return;
      set({ uploading: "targets" });
      try {
        const added = await api.addTargets(files);
        set({
          targets: [...get().targets, ...added],
          trims: { ...get().trims, ...Object.fromEntries(added.map((t) => [t.id, [0, t.frames] as Trim])) },
        });
        if (added[0]) get().selectTarget(added[0].id);
      } catch (error) {
        fail(error);
        api.targets().then((targets) => set({ // some files of the batch may have made it
          targets, trims: Object.fromEntries(targets.map((t) => [t.id, get().trims[t.id] ?? ([0, t.frames] as Trim)])),
        })).catch(() => {});
      } finally { set({ uploading: null }); }
    },
    async removeTarget(id) {
      try {
        await api.deleteTarget(id);
        const targets = get().targets.filter((target) => target.id !== id);
        const gone = new Set((get().people[id] ?? []).map((face) => face.id));
        set({ targets, assignments: Object.fromEntries(Object.entries(get().assignments).filter(([face]) => !gone.has(face))) });
        if (get().targetId !== id) return;
        if (targets[0]) get().selectTarget(targets[0].id);
        else { dropPreview(); set({ targetId: null, frame: 0, playing: false }); }
      } catch (error) { fail(error); }
    },
    selectTarget(targetId) {
      if (targetId !== get().targetId) dropPreview();
      set({ targetId, frame: get().trims[targetId]?.[0] ?? 0, playing: false, viewing: null });
      touch(0);
    },
    setFrame(frame) {
      const target = get().targets.find((t) => t.id === get().targetId);
      if (!target) return;
      const next = clamp(Math.round(frame), 0, target.frames - 1);
      if (next === get().frame) return;
      set({ frame: next });
      touch();
    },
    setPlaying(playing) {
      const target = get().targets.find((t) => t.id === get().targetId);
      set({ playing: playing && target?.kind === "video", viewing: playing ? null : get().viewing });
      if (!playing) touch();
    },
    setTrim(id, [start, end]) {
      const frames = get().targets.find((target) => target.id === id)?.frames ?? 1;
      const low = clamp(Math.round(start), 0, frames - 1);
      set({ trims: { ...get().trims, [id]: [low, clamp(Math.round(end), low + 1, frames)] } });
    },

    async findFaces() {
      const { targetId, frame, assignments, people } = get();
      if (!targetId) return;
      set({ findingFaces: true });
      try {
        const found = await api.findFaces(targetId, frame);
        const kept = (people[targetId] ?? []).filter((face) => assignments[face.id]);
        set({
          people: { ...get().people, [targetId]: [...kept, ...found] },
          peopleFrame: { ...get().peopleFrame, [targetId]: frame },
        });
        if (found.length) get().setOption("mode", "selected");
        else get().toast("No faces in this frame. Try another one 👀");
      } catch (error) { fail(error); } finally { set({ findingFaces: false }); }
    },
    assign(faceId, sourceId) {
      const { [faceId]: _, ...rest } = get().assignments;
      set({ assignments: sourceId ? { ...rest, [faceId]: sourceId } : rest });
      touch();
    },

    setOption: (key, value) => get().setOptions({ [key]: value } as Partial<SwapOptions>),
    setOptions(patch) {
      const { options, catalogue } = get();
      if (!options || !catalogue) return;
      const next = { ...options, ...patch };
      const codecs = catalogue.codecs[next.video_format];
      if (!codecs.includes(next.video_codec)) next.video_codec = codecs[0];
      save("options", next);
      set({ options: next });
      touch();
    },
    resetOptions() {
      const defaults = get().catalogue?.defaults;
      if (defaults) get().setOptions(defaults);
    },
    setLivePreview(livePreview) {
      set({ livePreview });
      if (livePreview) touch(0); else dropPreview();
    },
    async refreshPreview() {
      const { engine, targetId, frame, jobs } = get();
      const selection = currentSelection(get());
      if (engine.state !== "ready" || !targetId || !selection) return dropPreview();
      if (jobs.some((job) => job.state === "running")) return;
      previewRequest?.abort();
      const request = (previewRequest = new AbortController());
      set({ preview: { ...get().preview, loading: true, error: null } });
      try {
        const { blob, seconds } = await api.preview(selection, targetId, frame, request.signal);
        if (request !== previewRequest || request.signal.aborted) return;
        const old = get().preview.url;
        set({ preview: { url: URL.createObjectURL(blob), key: `${targetId}:${frame}`, loading: false, error: null, seconds } });
        if (old) window.setTimeout(() => URL.revokeObjectURL(old), 1000); // it may still be fading out
      } catch (error) {
        if (request !== previewRequest || request.signal.aborted) return;
        set({ preview: { ...get().preview, loading: false, error: error instanceof ApiError ? error.message : String(error) } });
      }
    },

    async startJob(scope) {
      const { targets, targetId, trims } = get();
      const selection = currentSelection(get());
      const chosen = targets.filter((target) => scope === "all" || target.id === targetId);
      if (!chosen.length) return get().toast("Add a photo or video first 🎬");
      if (!selection) {
        return get().toast(get().options?.mode === "selected" ? "Choose who gets which face first 🎯" : "Add a source face first 🙂");
      }
      set({ playing: false });
      try {
        updateJob(await api.startJob(selection, chosen.map((t) => ({ target_id: t.id, start: trims[t.id][0], end: trims[t.id][1] }))));
      } catch (error) { fail(error); }
    },
    async cancelJob(id) {
      try { updateJob(await api.cancelJob(id)); } catch (error) { fail(error); }
    },
    view: (viewing) => set({ viewing, playing: false }),
    async deleteResult(name) {
      try {
        await api.deleteResult(name);
        set({ results: get().results.filter((r) => r.name !== name), viewing: get().viewing === name ? null : get().viewing });
      } catch (error) { fail(error); }
    },
  };
});

/** Only the saved options that still exist, so an old browser setting cannot break requests. */
function pick(options: Partial<SwapOptions>, defaults: SwapOptions): Partial<SwapOptions> {
  return Object.fromEntries(Object.entries(options).filter(([key, value]) =>
    key in defaults && typeof value === typeof defaults[key as keyof SwapOptions]));
}

/** What to send to the server, or null while something is still missing. */
export function currentSelection(state: State): Selection | null {
  const { options, sources, sourceId, assignments } = state;
  if (!options) return null;
  if (options.mode === "selected") {
    const list = Object.entries(assignments).map(([face_id, source_id]) => ({ face_id, source_id }));
    return list.length ? { options, source_ids: [], assignments: list } : null;
  }
  if (!sourceId) return null;
  return { options, source_ids: options.mode === "in_order" ? sources.map((s) => s.id) : [sourceId], assignments: [] };
}

export const useTarget = () => useStore((s) => s.targets.find((target) => target.id === s.targetId) ?? null);
export const useRunningJob = () => useStore((s) => s.jobs.find((job) => job.state === "running") ?? null);
