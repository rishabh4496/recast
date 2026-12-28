import { create } from "zustand";
import { api, ApiError, listen } from "./api/client";
import type {
  Catalogue, EditJob, EngineInfo, Faceset, Gpu, Job, JobRequest, ModelsState, Night, Paint, Preset, ProblemScan, Queue, Result, Selection, ServerSettings, Source, Stroke, SwapOptions, Target, TargetFace,
} from "./api/types";
import { usefulPaint } from "./paint/strokes";
import { effects, type EffectId } from "./effects/effects";
import { LAYOUT, type LayoutSizes } from "./layout/sizes";
import { themes, type ThemeId } from "./theme/themes";

export type Toast = { id: number; kind: "info" | "success" | "error"; text: string };
export type Preview = {
  url: string | null; // object URL of the swapped frame
  key: string | null; // `${targetId}:${frame}` that `url` shows
  loading: boolean; error: string | null; seconds: number | null;
};
export type Trim = [start: number, end: number]; // frames from 0, `end` exclusive
export type Page = "studio" | "editor" | "batch" | "facesets" | "settings";
/** Everything about how one clip is swapped, apart from its trim. */
export type Setup = { options: SwapOptions; sourceId: string | null };
/** Choices about the app itself, kept in this browser. */
export type Prefs = {
  labels: boolean; // words under or next to emojis
  textSize: number; // 0.85 to 1.3
  effect: EffectId; effectSpeed: number; effectStrength: number; // 0.25 to 2 each
  notify: boolean; // tell the desktop when a swap is done
  chime: boolean; // play a short sound then
  showResults: boolean; // open a finished swap on the stage
};
const PREFS: Prefs = {
  labels: true, textSize: 1, effect: "mask", effectSpeed: 1, effectStrength: 1, notify: false, chime: true, showResults: true,
};

/** What painting does. `size` is the diameter, 1 is the whole face square. */
export type Brush = { kind: Stroke["kind"]; size: number; visible: boolean };
/** The faces of one frame, `key` is `target:frame`. */
export type PaintFaces = { key: string; faces: TargetFace[]; state: "finding" | "ready" | "failed"; error?: string };

type State = {
  connected: boolean; engine: EngineInfo; gpu: Gpu | null; catalogue: Catalogue | null; modelsState: ModelsState | null;
  sources: Source[]; sourceId: string | null;
  targets: Target[]; targetId: string | null;
  frame: number; // current frame of the current target, from 0
  playing: boolean; // the stage plays the original video and keeps `frame` up to date
  trims: Record<string, Trim>;
  people: Record<string, TargetFace[]>; // faces found per target
  peopleFrame: Record<string, number>; // the frame their boxes belong to
  paint: Record<string, Paint[]>; // painted masks per target
  paintPast: Record<string, Paint[][]>; paintFuture: Record<string, Paint[][]>; // for undo and redo
  paintMode: boolean;
  brush: Brush;
  paintFaces: PaintFaces | null; // the faces that can be painted right now
  paintPeople: Record<string, TargetFace[]>; // everyone met while painting, as first seen
  paintPerson: string | null; // whose masks the tools show
  assignments: Record<string, string>; // target face id -> source id
  // `options` and `sourceId` are the setup of the clip on the stage. Clips without a setup of their own share one.
  options: SwapOptions | null; // null until the server has sent its defaults
  shared: Setup | null; setups: Record<string, Setup>; // target id -> its own setup
  skipped: Record<string, boolean>; // targets left out of a batch
  presets: Preset[]; facesets: Faceset[] | null; settings: ServerSettings | null;
  queue: Queue; page: Page; prefs: Prefs; layout: LayoutSizes;
  comparing: boolean;
  livePreview: boolean; preview: Preview;
  edits: EditJob[]; // files made by the editor
  night: Night | null;
  problems: Record<string, ProblemScan>; // result name -> what is wrong with it
  phonesChanged: number; // counts up when something about the phones is new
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
  setPage(page: Page): void;
  setPrefs(patch: Partial<Prefs>): void;
  setLayout(patch: Partial<LayoutSizes>): void; // what you want; layout/sizes.ts fits it to the window
  addSources(files: File[]): Promise<void>;
  removeSource(id: string): Promise<void>;
  selectSource(id: string): void;
  moveSource(id: string, to: number): Promise<void>;
  addTargets(files: File[]): Promise<void>;
  uploadTargets(files: File[]): Promise<Target[]>; // like addTargets, for the caller to go on with
  acceptTargets(added: Target[]): void; // files that the server has made
  acceptSources(added: Source[]): void;
  /** Put a result among the files to swap or edit. Null after telling the user about an error. */
  useResult(name: string): Promise<Target | null>;
  /** The same, and show it in the Studio. */
  swapResult(name: string): Promise<void>;
  updateEdit(edit: EditJob): void;
  removeTarget(id: string): Promise<void>;
  selectTarget(id: string): void;
  setFrame(frame: number): void; // clamped to the target
  setPlaying(playing: boolean): void;
  setTrim(id: string, trim: Trim): void; // clamped, at least one frame long
  findFaces(): Promise<void>; // in the current frame; also switches to mode "selected"
  setPaintMode(on: boolean): void;
  setBrush(patch: Partial<Brush>): void; // the size is clamped
  findPaintFaces(): Promise<void>; // in the current frame
  changePaint(change: (paint: Paint[]) => Paint[]): void; // of the clip on the stage; can be undone
  undoPaint(): void;
  redoPaint(): void;
  assign(faceId: string, sourceId: string | null): void;
  setOption<K extends keyof SwapOptions>(key: K, value: SwapOptions[K]): void;
  setOptions(patch: Partial<SwapOptions>): void;
  resetOptions(): void;
  setLivePreview(on: boolean): void;
  refreshPreview(): Promise<void>;

  /** Give a clip its own copy of the shared setup, or (off) go back to the shared one. */
  setOwnSetup(targetId: string, own: boolean): void;
  /** Change only these clips: the ones that share get their own setup, unless every clip that shares is in the list. No clips: the shared setup. */
  editClips(targetIds: string[], patch: { options?: Partial<SwapOptions>; sourceId?: string }): void;
  /** Give other clips their own copy of this clip's setup. */
  copySetup(from: string, to: string[]): void;
  setSkipped(targetId: string, skipped: boolean): void;
  /** The same file once more, with its own setup. */
  duplicateTarget(id: string): Promise<void>;
  savePreset(name: string, emoji: string, options: SwapOptions): Promise<void>;
  changePreset(preset: Preset): Promise<void>;
  deletePreset(id: string): Promise<void>;

  /** One job per clip, in list order. Clips that miss something are named in a message, and nothing starts. */
  startBatch(targetIds: string[], name?: string, draft?: boolean): Promise<boolean>;
  startJob(scope: "current" | "all"): Promise<void>;
  startDraft(): Promise<void>; // a quick try of the video on the stage
  fullJob(id: string): Promise<void>; // what a draft job did, in full quality
  cancelJob(id: string): Promise<void>;
  retryJob(id: string): Promise<void>;
  resumeJob(id: string): Promise<void>; // go on where it stopped
  setComparing(on: boolean): void; // the window that tries all models on the frame of the stage
  forgetJob(id: string): Promise<void>;
  moveJob(id: string, to: number): Promise<void>; // among the waiting jobs
  setPaused(paused: boolean, now?: boolean): Promise<void>; // `now`: do not wait for the running job
  changeNight(patch: Parameters<typeof api.changeNight>[0]): Promise<void>;
  stayAwake(): Promise<void>;
  findProblems(name: string): Promise<void>;
  stopProblems(name: string): Promise<void>;
  /** True when the job is in the queue. */
  redoProblems(name: string, ranges: [number, number][], options: SwapOptions): Promise<boolean>;

  loadFacesets(): Promise<void>;
  /** Run a change to the face sets, then update the list. Returns null after telling the user about an error. */
  changeFacesets<T>(change: () => Promise<T>): Promise<T | null>;
  useFaceset(id: string): Promise<void>;
  changeSettings(patch: Partial<Omit<ServerSettings, "output_folder">>): Promise<void>;
  setModelsState(modelsState: ModelsState): void;
  refreshCatalogue(): Promise<void>;
  view(result: string | null): void;
  deleteResult(name: string): Promise<void>;
  deleteResults(): Promise<void>;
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
/** The saved options. A saved model that was the default moves over to the one that replaced it, once. */
const savedOptions = () => {
  const options = saved<Partial<SwapOptions>>("options", {});
  if (saved("optionsVersion", 1) < 2) {
    if (options.enhancer === "gpen") save("options", { ...options, enhancer: "gpen_zero" });
  }
  if (saved("optionsVersion", 1) < 3) {
    const now = saved<Partial<SwapOptions>>("options", {});
    if (now.swapper === "hyperswap") save("options", { ...now, swapper: "hyperswap_zero" });
  }
  if (saved("optionsVersion", 1) < 4) {
    const now = saved<Partial<SwapOptions>>("options", {});
    if (now.mask === "xseg") save("options", { ...now, mask: "xseg_zero" });
    save("optionsVersion", 4);
  }
  return saved<Partial<SwapOptions>>("options", {});
};
const savedPrefs = (() => {
  const prefs = { ...PREFS, ...saved<Partial<Prefs>>("prefs", {}) };
  return effects.some((effect) => effect.id === prefs.effect) ? prefs : { ...prefs, effect: PREFS.effect };
})();

let toastId = 0;
let previewTimer = 0;
let previewRequest: AbortController | null = null;
let catalogueTicket = 0;

const installedKey = (data: ModelsState) =>
  data.models.map((model) => `${model.kind}/${model.id}:${model.installed ? 1 : 0}`).sort().join(",");

const catalogueDiffers = (catalogue: Catalogue | null, data: ModelsState) =>
  !!catalogue && data.models.some((model) => {
    const entry = catalogue[model.kind].find((item) => item.id === model.id);
    return entry !== undefined && entry.installed !== model.installed;
  });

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
    if (get().livePreview && !get().playing && !get().comparing) previewTimer = window.setTimeout(() => void get().refreshPreview(), delay);
  };
  /** Put the setup of `targetId` on the stage. */
  const showSetup = (targetId: string | null) => {
    const setup = (targetId && get().setups[targetId]) || get().shared;
    if (setup) set({ options: setup.options, sourceId: setup.sourceId });
  };
  const change = (targetId: string | null, patch: { options?: Partial<SwapOptions>; sourceId?: string | null }) => {
    const { shared, setups, catalogue } = get();
    const old = (targetId && setups[targetId]) || shared;
    if (!old || !catalogue) return;
    const options = { ...old.options, ...patch.options }, codecs = catalogue.codecs[options.video_format];
    if (!codecs.includes(options.video_codec)) options.video_codec = codecs[0];
    const setup: Setup = { options, sourceId: patch.sourceId === undefined ? old.sourceId : patch.sourceId };
    if (targetId && setups[targetId]) set({ setups: { ...setups, [targetId]: setup } });
    else {
      save("options", setup.options);
      set({ shared: setup });
    }
    showSetup(get().targetId);
    touch();
  };
  /** Undo and redo: take the last state from one pile and put the present one on the other. */
  const stepPaint = (from: "paintPast" | "paintFuture", to: "paintPast" | "paintFuture") => {
    const { targetId, paint } = get(), state = targetId && get()[from][targetId]?.at(-1);
    if (!targetId || !state) return;
    set({
      [from]: { ...get()[from], [targetId]: get()[from][targetId].slice(0, -1) }, paint: { ...paint, [targetId]: state },
      [to]: { ...get()[to], [targetId]: [...(get()[to][targetId] ?? []), paint[targetId] ?? []] },
    } as Partial<State>);
    touch();
  };
  /** Setups must not point at faces that are gone. */
  const checkSources = (sources: Source[]) => {
    const fix = (setup: Setup): Setup =>
      sources.some((source) => source.id === setup.sourceId) ? setup : { ...setup, sourceId: sources[0]?.id ?? null };
    const { shared, setups, assignments } = get();
    const ids = new Set(sources.map((source) => source.id));
    set({
      sources, shared: shared && fix(shared), setups: Object.fromEntries(Object.entries(setups).map(([id, setup]) => [id, fix(setup)])),
      assignments: Object.fromEntries(Object.entries(assignments).filter(([, source]) => ids.has(source))),
    });
    showSetup(get().targetId);
  };
  const updateJob = (job: Job) => {
    const known = get().jobs.some((other) => other.id === job.id);
    const before = get().jobs.find((other) => other.id === job.id)?.state;
    set({ jobs: known ? get().jobs.map((other) => (other.id === job.id ? job : other)) : [...get().jobs, job] });
    if (before === job.state) return;
    if (job.state === "done") {
      const { prefs, page } = get();
      const more = get().queue.order.length > 0 && !get().queue.paused;
      const text = job.message === "Finished" ? `${job.targets.length === 1 ? job.targets[0] : "Your swap"} is ready 🎉` : job.message;
      get().toast(text, "success");
      if (!more) announce(text, prefs);
      api.results().then((results) => set({
        results, ...(prefs.showResults && page === "studio" && !more ? { viewing: job.results[0] ?? null } : {}),
      })).catch(fail);
    } else if (job.state === "error") get().toast(job.message, "error");
    if (["done", "error", "cancelled"].includes(job.state)) touch();
  };

  return {
    connected: false, engine: { state: "starting", message: "Connecting", provider: null }, gpu: null, catalogue: null, modelsState: null,
    sources: [], sourceId: null, targets: [], targetId: null, frame: 0, playing: false, trims: {},
    people: {}, peopleFrame: {}, assignments: {},
    paint: {}, paintPast: {}, paintFuture: {}, paintMode: false, brush: { kind: "original", size: 0.08, visible: true }, paintFaces: null, paintPeople: {}, paintPerson: null,
    options: null, shared: null, setups: {}, skipped: {},
    presets: [], facesets: null, settings: null, queue: { paused: false, order: [] }, page: "studio",
    prefs: savedPrefs, layout: { ...LAYOUT, ...saved<Partial<LayoutSizes>>("layout", {}) }, comparing: false, livePreview: true, preview: NO_PREVIEW,
    night: null, problems: {}, phonesChanged: 0, edits: [], jobs: [], results: [], viewing: null, uploading: null, findingFaces: false,
    themeId: themes.some((t) => t.id === savedTheme) ? savedTheme : themes[0].id,
    calm: saved("calm", matchMedia("(prefers-reduced-motion: reduce)").matches),
    toasts: [],

    init() {
      const load = async () => {
        const [catalogue, sources, targets, results, presets, settings] = await Promise.all([
          api.options(), api.sources(), api.targets(), api.results(), api.presets(), api.settings()]);
        const { targetId } = get();
        const trims = Object.fromEntries(targets.map((t) => [t.id, get().trims[t.id] ?? ([0, t.frames] as Trim)]));
        set({
          catalogue, targets, results, trims, presets, settings, facesets: null,
          shared: get().shared ?? { options: { ...catalogue.defaults, ...pick(savedOptions(), catalogue.defaults) }, sourceId: null },
          targetId: targets.some((t) => t.id === targetId) ? targetId : (targets[0]?.id ?? null),
        });
        checkSources(sources);
        touch();
      };
      const stopListening = listen(
        (event) => {
          if (event.type === "job") return updateJob(event.job);
          if (event.type === "edit") return get().updateEdit(event.edit);
          if (event.type === "queue") return set({ queue: event.queue });
          if (event.type === "night") return set({ night: event.night });
          if (event.type === "problems") return set({ problems: { ...get().problems, [event.scan.result]: event.scan } });
          if (event.type === "problems_removed") return set({ problems: Object.fromEntries(Object.entries(get().problems).filter(([name]) => name !== event.result)) });
          if (event.type === "phone") return set({ phonesChanged: get().phonesChanged + 1 });
          if (event.type === "models") return get().setModelsState(event.models);
          if (event.type === "job_removed") return set({ jobs: get().jobs.filter((job) => job.id !== event.id) });
          set({ engine: event.engine });
          if (event.type === "hello") {
            set({
              jobs: event.jobs, queue: event.queue, edits: event.edits, night: event.night ?? null, phonesChanged: get().phonesChanged + 1,
              problems: Object.fromEntries((event.problems ?? []).map((scan) => [scan.result, scan])),
            });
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
    setPage(page) {
      set({ page, playing: false });
      if (page === "studio") touch(0);
    },
    setPrefs(patch) {
      const prefs = { ...get().prefs, ...patch };
      save("prefs", prefs);
      set({ prefs });
    },
    setLayout(patch) {
      const layout = { ...get().layout, ...patch };
      save("layout", layout);
      set({ layout });
    },

    async addSources(files) {
      if (!files.length) return;
      set({ uploading: "sources" });
      try {
        get().acceptSources(await api.addSources(files));
      } catch (error) { fail(error); } finally { set({ uploading: null }); }
    },
    async removeSource(id) {
      try {
        await api.deleteSource(id);
        const sources = get().sources.filter((source) => source.id !== id);
        checkSources(sources);
        if (sources.length) touch(); else dropPreview();
      } catch (error) { fail(error); }
    },
    selectSource: (sourceId) => change(get().targetId, { sourceId }),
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
      const [first] = await get().uploadTargets(files);
      if (first) get().selectTarget(first.id);
    },
    async uploadTargets(files) {
      if (!files.length) return [];
      set({ uploading: "targets" });
      try {
        const added = await api.addTargets(files);
        get().acceptTargets(added);
        return added;
      } catch (error) {
        fail(error);
        api.targets().then((targets) => set({ // some files of the batch may have made it
          targets, trims: Object.fromEntries(targets.map((t) => [t.id, get().trims[t.id] ?? ([0, t.frames] as Trim)])),
        })).catch(() => {});
        return [];
      } finally { set({ uploading: null }); }
    },
    acceptTargets(added) {
      set({
        targets: [...get().targets, ...added],
        trims: { ...get().trims, ...Object.fromEntries(added.map((t) => [t.id, [0, t.frames] as Trim])) },
      });
      if (added[0] && !get().targetId) get().selectTarget(added[0].id);
    },
    acceptSources(added) {
      set({ sources: [...get().sources, ...added] });
      if (added[0]) change(get().targetId, { sourceId: added[0].id });
    },
    async useResult(name) {
      try {
        const target = await api.useResult(name);
        get().acceptTargets([target]);
        return target;
      } catch (error) { fail(error); return null; }
    },
    async swapResult(name) {
      const target = await get().useResult(name);
      if (!target) return;
      get().selectTarget(target.id);
      get().setPage("studio");
    },
    updateEdit(edit) {
      const before = get().edits.find((other) => other.id === edit.id);
      if (before && ["done", "error", "cancelled"].includes(before.state)) return; // an answer that came late
      set({ edits: before ? get().edits.map((other) => (other.id === edit.id ? edit : other)) : [...get().edits, edit] });
      if (edit.state === "done") {
        get().toast(`${edit.result} is ready 🎉`, "success");
        announce(`${edit.name} is ready 🎉`, get().prefs);
        api.results().then((results) => set({ results })).catch(fail);
      } else if (edit.state === "error") get().toast(edit.message, "error");
    },
    async removeTarget(id) {
      try {
        await api.deleteTarget(id);
        const targets = get().targets.filter((target) => target.id !== id);
        const gone = new Set((get().people[id] ?? []).map((face) => face.id));
        const { [id]: _, ...setups } = get().setups;
        const without = <T,>(items: Record<string, T>) => Object.fromEntries(Object.entries(items).filter(([key]) => key !== id));
        const { paint, paintPast, paintFuture, paintPeople } = get();
        set({ paint: without(paint), paintPast: without(paintPast), paintFuture: without(paintFuture), paintPeople: without(paintPeople) });
        set({ targets, setups, assignments: Object.fromEntries(Object.entries(get().assignments).filter(([face]) => !gone.has(face))) });
        if (get().targetId !== id) return;
        if (targets[0]) get().selectTarget(targets[0].id);
        else { dropPreview(); set({ targetId: null, frame: 0, playing: false }); showSetup(null); }
      } catch (error) { fail(error); }
    },
    selectTarget(targetId) {
      if (targetId !== get().targetId) dropPreview();
      set({ targetId, frame: get().trims[targetId]?.[0] ?? 0, playing: false, viewing: null });
      showSetup(targetId);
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
    setOptions: (options) => change(get().targetId, { options }),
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
        const { blob, seconds } = await api.preview(selection, targetId, frame, request.signal, usefulPaint(get().paint[targetId]));
        if (request !== previewRequest || request.signal.aborted) return;
        const old = get().preview.url;
        set({ preview: { url: URL.createObjectURL(blob), key: `${targetId}:${frame}`, loading: false, error: null, seconds } });
        if (old) window.setTimeout(() => URL.revokeObjectURL(old), 1000); // it may still be fading out
      } catch (error) {
        if (request !== previewRequest || request.signal.aborted) return;
        set({ preview: { ...get().preview, loading: false, error: error instanceof ApiError ? error.message : String(error) } });
      }
    },

    setPaintMode(on) {
      if (on && (!get().targetId || get().viewing)) return;
      if (on && get().playing) get().setPlaying(false);
      set({ paintMode: on });
    },
    setBrush: (patch) => {
      const brush = { ...get().brush, ...patch };
      set({ brush: { ...brush, size: clamp(brush.size, 0.01, 0.5) } });
    },
    async findPaintFaces() {
      const { targetId, frame } = get(), key = `${targetId}:${frame}`;
      if (!targetId) return;
      set({ paintFaces: { key, faces: [], state: "finding" } });
      const current = () => get().paintFaces?.key === key;
      try {
        const faces = await api.findFaces(targetId, frame);
        const met = get().paintPeople[targetId] ?? [];
        const people = [...met, ...faces.filter((face) => !met.some((other) => other.person === face.person))];
        set({ paintPeople: { ...get().paintPeople, [targetId]: people } });
        if (current()) set({ paintFaces: { key, faces, state: "ready" } });
      } catch (error) {
        if (!current()) return;
        set({ paintFaces: { key, faces: [], state: "failed", error: error instanceof Error ? error.message : String(error) } });
      }
    },
    changePaint(change) {
      const { targetId, paint, paintPast, paintFuture } = get();
      if (!targetId) return;
      const before = paint[targetId] ?? [], after = change(before);
      if (after === before) return;
      set({
        paint: { ...paint, [targetId]: after }, paintFuture: { ...paintFuture, [targetId]: [] },
        paintPast: { ...paintPast, [targetId]: [...(paintPast[targetId] ?? []), before].slice(-100) },
      });
      touch();
    },
    undoPaint() { stepPaint("paintPast", "paintFuture"); },
    redoPaint() { stepPaint("paintFuture", "paintPast"); },
    setOwnSetup(id, own) {
      const { shared, setups } = get(), { [id]: old, ...rest } = setups;
      if (!shared || own === Boolean(old)) return;
      set({ setups: own ? { ...setups, [id]: shared } : rest });
      if (id === get().targetId) { showSetup(id); touch(); }
    },
    editClips(ids, patch) {
      const { targets, setups } = get(), own = targets.some((target) => !setups[target.id] && !ids.includes(target.id));
      if (!ids.length || (!own && ids.some((id) => !setups[id]))) change(null, patch); // all that share, once
      for (const id of ids) {
        if (own) get().setOwnSetup(id, true);
        if (get().setups[id]) change(id, patch);
      }
    },
    copySetup(from, to) {
      const { shared, setups } = get(), setup = setups[from] ?? shared;
      if (!setup) return;
      set({ setups: { ...setups, ...Object.fromEntries(to.filter((id) => id !== from).map((id) => [id, setup])) } });
      showSetup(get().targetId);
      touch();
    },
    setSkipped: (id, skipped) => set({ skipped: { ...get().skipped, [id]: skipped } }),
    async duplicateTarget(id) {
      try {
        const copy = await api.copyTarget(id);
        const { targets, trims, setups, shared, paint } = get(), at = targets.findIndex((target) => target.id === id) + 1;
        set({
          targets: [...targets.slice(0, at), copy, ...targets.slice(at)], trims: { ...trims, [copy.id]: trims[id] },
          setups: shared ? { ...setups, [copy.id]: setups[id] ?? shared } : setups,
          paint: paint[id] ? { ...paint, [copy.id]: paint[id] } : paint, // never changed in place, so both can share it
        });
      } catch (error) { fail(error); }
    },
    async savePreset(name, emoji, options) {
      try { set({ presets: [...get().presets, await api.addPreset({ name, emoji, options })] }); } catch (error) { fail(error); }
    },
    async changePreset(preset) {
      try {
        const saved = await api.changePreset(preset);
        set({ presets: get().presets.map((other) => (other.id === saved.id ? saved : other)) });
      } catch (error) { fail(error); }
    },
    async deletePreset(id) {
      try {
        await api.deletePreset(id);
        set({ presets: get().presets.filter((preset) => preset.id !== id) });
      } catch (error) { fail(error); }
    },

    async startBatch(ids, name, draft) {
      const chosen = get().targets.filter((target) => ids.includes(target.id));
      if (!chosen.length) { get().toast("Add a photo or video first 🎬"); return false; }
      const taken = new Set(get().jobs.map((job) => job.batch));
      let batch = name;
      for (let n = 2; batch && taken.has(batch); n++) batch = `${name} ${n}`; // the queue groups by name
      const jobs: JobRequest[] = [];
      for (const target of chosen) {
        const missing = missingFor(get(), target.id);
        if (missing) { get().toast(chosen.length > 1 ? `${target.name}: ${missing}` : missing); return false; }
        const [start, end] = get().trims[target.id];
        const paint = usefulPaint(get().paint[target.id]);
        jobs.push({ ...selectionFor(get(), target.id)!, targets: [{ target_id: target.id, start, end, ...(paint.length ? { paint } : {}) }], ...(batch ? { batch } : {}), ...(draft ? { draft } : {}) });
      }
      set({ playing: false });
      try {
        (await api.startJobs(jobs)).forEach(updateJob);
        return true;
      } catch (error) { fail(error); return false; }
    },
    async startJob(scope) {
      const { targets, targetId } = get();
      if (scope === "all") await get().startBatch(targets.map((target) => target.id), "Swap all");
      else await get().startBatch(targetId ? [targetId] : []);
    },
    async startDraft() {
      const { targetId } = get();
      if (targetId) await get().startBatch([targetId], undefined, true);
    },
    async fullJob(id) {
      try { updateJob(await api.fullJob(id)); } catch (error) { fail(error); }
    },
    async cancelJob(id) {
      try { updateJob(await api.cancelJob(id)); } catch (error) { fail(error); }
    },
    async retryJob(id) {
      try { updateJob(await api.retryJob(id)); } catch (error) { fail(error); }
    },
    async resumeJob(id) {
      try { updateJob(await api.resumeJob(id)); } catch (error) { fail(error); }
    },
    setComparing(on) {
      set({ comparing: on });
      if (on) { previewRequest?.abort(); clearTimeout(previewTimer); set({ preview: { ...get().preview, loading: false } }); } else touch(0);
    },
    async forgetJob(id) {
      try { await api.forgetJob(id); } catch (error) { fail(error); }
    },
    async moveJob(id, to) {
      const before = get().queue, order = before.order.filter((other) => other !== id);
      order.splice(clamp(to, 0, order.length), 0, id);
      set({ queue: { ...before, order } });
      try { set({ queue: await api.orderJobs(order) }); } catch (error) { set({ queue: before }); fail(error); }
    },
    async changeNight(patch) {
      try { set({ night: await api.changeNight(patch) }); } catch (error) { fail(error); }
    },
    async stayAwake() {
      try { set({ night: await api.stayAwake() }); } catch (error) { fail(error); }
    },
    async findProblems(name) {
      try { const scan = await api.findProblems(name); set({ problems: { ...get().problems, [name]: scan } }); } catch (error) { fail(error); }
    },
    async stopProblems(name) {
      try { await api.stopProblems(name); } catch (error) { fail(error); }
    },
    async redoProblems(name, ranges, options) {
      try { updateJob(await api.redoProblems(name, ranges, options)); return true; } catch (error) { fail(error); return false; }
    },
    async setPaused(paused, now) {
      try { set({ queue: await api.pauseQueue(paused, now) }); } catch (error) { fail(error); }
    },

    async loadFacesets() {
      try { set({ facesets: await api.facesets() }); } catch (error) { fail(error); }
    },
    async changeFacesets(change) {
      try {
        const answer = await change();
        set({ facesets: await api.facesets() });
        return answer;
      } catch (error) { fail(error); return null; }
    },
    async useFaceset(id) {
      try {
        const old = get().sources.find((item) => item.faceset_id === id), source = await api.useFaceset(id);
        if (old) { // a changed set: the fresh copy takes the old one's place everywhere
          const swap = (value: string) => (value === old.id ? source.id : value);
          const fix = (setup: Setup): Setup => ({ ...setup, sourceId: setup.sourceId && swap(setup.sourceId) });
          const { shared, setups, assignments } = get(), sources = get().sources.map((item) => (item.id === old.id ? source : item));
          set({
            shared: shared && fix(shared), setups: Object.fromEntries(Object.entries(setups).map(([key, setup]) => [key, fix(setup)])),
            assignments: Object.fromEntries(Object.entries(assignments).map(([face, value]) => [face, swap(value)])),
          });
          checkSources(sources);
          await api.deleteSource(old.id);
          await api.orderSources(sources.map((item) => item.id));
          touch();
        } else {
          set({ sources: [...get().sources, source] });
          change(get().targetId, { sourceId: source.id });
        }
        get().toast(`${source.name} is ready to swap 🎭`, "success");
      } catch (error) { fail(error); }
    },
    async changeSettings(patch) {
      try {
        set({ settings: await api.changeSettings(patch) });
        if (patch.output_dir !== undefined) set({ results: await api.results(), viewing: null });
      } catch (error) { fail(error); }
    },
    setModelsState(next) {
      const before = get().modelsState;
      set({ modelsState: next });
      const changed = before ? installedKey(before) !== installedKey(next) : catalogueDiffers(get().catalogue, next);
      if (changed) void get().refreshCatalogue();
    },
    async refreshCatalogue() {
      const ticket = ++catalogueTicket;
      try {
        const catalogue = await api.options();
        if (ticket === catalogueTicket) set({ catalogue });
      } catch { /* keep the previous catalogue until the next answer */ }
    },
    view: (viewing) => set({ viewing, playing: false }),
    async deleteResult(name) {
      try {
        await api.deleteResult(name);
        set({ results: get().results.filter((r) => r.name !== name), viewing: get().viewing === name ? null : get().viewing });
      } catch (error) { fail(error); }
    },
    async deleteResults() {
      try { await api.deleteResults(); set({ results: [], viewing: null }); } catch (error) { fail(error); }
    },
  };
});

/** Only the saved options that still exist, so an old browser setting cannot break requests. */
function pick(options: Partial<SwapOptions>, defaults: SwapOptions): Partial<SwapOptions> {
  return Object.fromEntries(Object.entries(options).filter(([key, value]) =>
    key in defaults && typeof value === typeof defaults[key as keyof SwapOptions]));
}

/** Tell somebody who is looking elsewhere that the work is done. */
function announce(text: string, prefs: Prefs) {
  if (prefs.notify && document.hidden && "Notification" in window && Notification.permission === "granted") new Notification("Recast", { body: text });
  if (!prefs.chime) return;
  try {
    const audio = new AudioContext(), start = audio.currentTime;
    [660, 880, 1320].forEach((pitch, i) => {
      const tone = audio.createOscillator(), volume = audio.createGain(), at = start + i * 0.11;
      tone.frequency.value = pitch;
      volume.gain.setValueAtTime(0, at);
      volume.gain.linearRampToValueAtTime(0.09, at + 0.02);
      volume.gain.exponentialRampToValueAtTime(0.0001, at + 0.5);
      tone.connect(volume).connect(audio.destination);
      tone.start(at);
      tone.stop(at + 0.55);
      if (i === 2) tone.onended = () => void audio.close();
    });
  } catch { /* no sound device */ }
}

/** The setup a clip uses: its own, or the shared one. */
export const setupFor = (state: State, targetId: string | null): Setup | null => (targetId && state.setups[targetId]) || state.shared;

/** What to send to the server for a clip, or null while something is still missing. */
export function selectionFor(state: State, targetId: string | null): Selection | null {
  const { sources, assignments, people, setups } = state, setup = setupFor(state, targetId);
  if (!setup) return null;
  const { options, sourceId } = setup;
  if (options.mode === "selected") {
    let list = Object.entries(assignments).map(([face_id, source_id]) => ({ face_id, source_id }));
    // People found in one clip are recognised in the others too, unless a clip has choices of its own.
    const own = new Set(targetId && setups[targetId] ? (people[targetId] ?? []).map((face) => face.id) : []);
    if (list.some((item) => own.has(item.face_id))) list = list.filter((item) => own.has(item.face_id));
    return list.length ? { options, source_ids: [], assignments: list } : null;
  }
  if (!sourceId) return null;
  return { options, source_ids: options.mode === "in_order" ? sources.map((s) => s.id) : [sourceId], assignments: [] };
}
export const currentSelection = (state: State) => selectionFor(state, state.targetId);

/** What a clip still needs before it can be swapped, or null when it is ready. */
export function missingFor(state: State, targetId: string): string | null {
  const setup = setupFor(state, targetId);
  if (!setup) return "Loading the settings";
  if (selectionFor(state, targetId)) return null;
  return setup.options.mode === "selected" ? "Choose who gets which face first 🎯" : "Add a source face first 🙂";
}

export const useTarget = () => useStore((s) => s.targets.find((target) => target.id === s.targetId) ?? null);
export const useRunningJob = () => useStore((s) => s.jobs.find((job) => job.state === "running") ?? null);

// A file whose frames are not evenly timed gets their real times when it first shows up in the list, and again from here
// when the list is loaded anew.
const frameTimes = new Map<string, number[] | null>(), asked = new Set<string>();
const askTimes = (id: string, wait = 1000) => {
  asked.add(id);
  api.frameTimes(id).then(
    (times) => { frameTimes.set(id, times); fillTimes(); },
    () => window.setTimeout(() => {
      if (useStore.getState().targets.some((target) => target.id === id)) askTimes(id, Math.min(wait * 2, 30000));
      else asked.delete(id);
    }, wait),
  );
};
const fillTimes = () => {
  const { targets } = useStore.getState();
  const known = (target: Target) => target.timed && target.times === undefined && frameTimes.has(target.id);
  if (targets.some(known)) useStore.setState({ targets: targets.map((target) => (known(target) ? { ...target, times: frameTimes.get(target.id) } : target)) });
};
useStore.subscribe((state, before) => {
  if (state.targets === before.targets) return;
  for (const target of state.targets) if (target.timed && !asked.has(target.id)) askTimes(target.id);
  fillTimes();
});
