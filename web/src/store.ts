import { useSyncExternalStore } from "react";
import { create } from "zustand";
import { api, ApiError, listen } from "./api/client";
import type {
  Catalogue, ConvertJob, ConvertRequest, EditJob, EngineInfo, Faceset, Gpu, Job, JobRequest, ModelsState, Night, Paint, Preset, PreviewTimings, ProblemScan, ProjectSummary, Queue, Result, Selection, ServerSettings, SettingsPatch, Source, Stroke, SwapOptions, Target, TargetFace, UpdateStatus,
} from "./api/types";
import { errorText, formatBytes } from "./settings/format";
import { isOnlineInstaller, readDismissedUpdateVersion, writeDismissedUpdateVersion } from "./updates/helpers";
import { usefulPaint, validStrokePoints, validStrokeSize } from "./paint/strokes";
import { effects, type EffectId } from "./effects/effects";
import { LAYOUT, type LayoutSizes } from "./layout/sizes";
import { themes, type ThemeId } from "./theme/themes";
import { onPhone } from "./phone/onPhone";
import { acceptHdrEvent } from "./hdr/store";
import { formatConvertRatio } from "./convert/helpers";

export type Toast = { id: number; kind: "info" | "success" | "error"; text: string };
export type Preview = {
  url: string | null; // object URL of the swapped frame
  key: string | null; // `${targetId}:${frame}` that `url` shows
  loading: boolean; error: string | null; seconds: number | null; timings: PreviewTimings | null;
};
export type Trim = [start: number, end: number]; // frames from 0, `end` exclusive
export type Page = "studio" | "editor" | "batch" | "convert" | "facesets" | "terminal" | "audit" | "settings";
export type SettingsSection = "look" | "layout" | "notify" | "engine" | "converter" | "files" | "backup" | "phone" | "presets" | "models" | "keys" | "about";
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
  projectId: string | null; projectName: string; projects: ProjectSummary[]; projectDirty: boolean;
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
  queue: Queue; page: Page; settingsSection: SettingsSection; prefs: Prefs; layout: LayoutSizes;
  updateStatus: UpdateStatus | null; updateError: string | null; updateBusy: boolean; updateLoading: boolean; updateRunning: "fetching" | "restarting" | null; dismissedUpdateVersion: string | null;
  comparing: boolean;
  livePreview: boolean; scrubbing: boolean; preview: Preview;
  edits: EditJob[]; // files made by the editor
  night: Night | null;
  problems: Record<string, ProblemScan>; // result name -> what is wrong with it
  phonesChanged: number; // counts up when something about the phones is new
  jobs: Job[]; results: Result[]; viewing: string | null; // result shown on the stage instead of the target
  converts: ConvertJob[]; convertSource: { kind: "target" | "result"; id: string } | null;
  uploading: "sources" | "targets" | null; findingFaces: boolean; starting: boolean;
  cancelPending: Record<string, boolean>;
  queueActionPending: "pause-after" | "pause-now" | "resume" | null;
  themeId: ThemeId; calm: boolean; // calm: little or no motion
  toasts: Toast[];
};

type Actions = {
  init(): () => void;
  saveProject(name?: string): Promise<void>;
  saveProjectAs(name: string): Promise<boolean>;
  openProject(id: string): Promise<void>;
  renameProject(name: string): Promise<boolean>;
  deleteProject(id: string): Promise<void>;
  newProject(): Promise<void>;
  toast(text: string, kind?: Toast["kind"]): void;
  dismissToast(id: number): void;
  setTheme(id: ThemeId): void;
  setCalm(calm: boolean): void;
  setPage(page: Page): void;
  setSettingsSection(section: SettingsSection): void;
  openSettings(section: SettingsSection): void;
  loadUpdates(check?: boolean, silent?: boolean): Promise<UpdateStatus | null>;
  setUpdateStatus(status: UpdateStatus | null): void;
  setUpdateError(error: string | null): void;
  dismissUpdateNotice(version: string): void;
  startUpdateDownload(): Promise<UpdateStatus | null>;
  /** Download the update, then install it without asking anything more. */
  updateNow(): Promise<void>;
  installUpdate(): Promise<boolean>;
  setPrefs(patch: Partial<Prefs>): void;
  setLayout(patch: Partial<LayoutSizes>): void; // what you want; layout/sizes.ts fits it to the window
  addSources(files: File[]): Promise<void>;
  keepSource(id: string): Promise<void>; // save a face of the cast for the next starts
  facesetToOpen: string | null; // the set that the face set page shows first
  editFaceset(id: string): void;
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
  updateConvert(job: ConvertJob): void;
  openInConverter(kind: "target" | "result", id: string): void;
  startConvert(req: ConvertRequest): Promise<ConvertJob | null>;
  cancelConvert(id: string): Promise<void>;
  forgetConvert(id: string): Promise<void>;
  removeTarget(id: string): Promise<void>;
  selectTarget(id: string): void;
  setFrame(frame: number, immediate?: boolean): void; // clamped to the target
  setPlaying(playing: boolean): void;
  setScrubbing(scrubbing: boolean): void;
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
  findProblems(name: string): Promise<boolean>; // true when the check started and its scan is stored
  stopProblems(name: string): Promise<void>;
  /** True when the job is in the queue. */
  redoProblems(name: string, ranges: [number, number][], options: SwapOptions): Promise<boolean>;

  loadFacesets(): Promise<void>;
  /** Run a change to the face sets, then update the list. Returns null after telling the user about an error. */
  changeFacesets<T>(change: () => Promise<T>): Promise<T | null>;
  useFaceset(id: string): Promise<void>;
  changeSettings(patch: SettingsPatch): Promise<void>;
  setModelsState(modelsState: ModelsState): void;
  refreshCatalogue(): Promise<void>;
  view(result: string | null): void;
  deleteResult(name: string): Promise<void>;
  deleteResults(): Promise<void>;
};

const NO_PREVIEW: Preview = { url: null, key: null, loading: false, error: null, seconds: null, timings: null };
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
  }
  if (saved("optionsVersion", 1) < 5) {
    const now = saved<Partial<SwapOptions>>("options", {});
    if (now.video_codec === "libx264") save("options", { ...now, video_codec: "h264_nvenc" });
  }
  if (saved("optionsVersion", 1) < 6) {
    const now = saved<Partial<SwapOptions>>("options", {});
    if (now.enhancer_blend === 0.8) save("options", { ...now, enhancer_blend: 1 });
    save("optionsVersion", 6);
  }
  return saved<Partial<SwapOptions>>("options", {});
};
const savedPrefs = (() => {
  const prefs = { ...PREFS, ...saved<Partial<Prefs>>("prefs", {}) };
  return effects.some((effect) => effect.id === prefs.effect) ? prefs : { ...prefs, effect: PREFS.effect };
})();

type ProjectPage = {
  version: 1; shared: Setup | null; setups: Record<string, Setup>; trims: Record<string, Trim>;
  assignments: Record<string, string>; people: Record<string, TargetFace[]>; peopleFrame: Record<string, number>;
  paint: Record<string, Paint[]>; paintPeople: Record<string, TargetFace[]>; skipped: Record<string, boolean>;
  targetId: string | null; frame: number; sourceId: string | null; projectId: string | null; projectName: string;
  sourceOrder: string[]; targetOrder: string[];
};
const isRecord = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const isHexId = (value: unknown): value is string => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const projectPage = (state: State): ProjectPage => ({
  version: 1, shared: state.shared, setups: state.setups, trims: state.trims, assignments: state.assignments,
  people: state.people, peopleFrame: state.peopleFrame, paint: state.paint, paintPeople: state.paintPeople,
  skipped: state.skipped, targetId: state.targetId, frame: state.frame, sourceId: state.sourceId,
  projectId: state.projectId, projectName: state.projectName,
  sourceOrder: state.sources.map((source) => source.id), targetOrder: state.targets.map((target) => target.id),
});
const sessionState = (state: State) => ({ version: 1, project: projectPage(state), dirty: state.projectDirty });
type ProjectMark = Pick<State, "sources" | "targets" | "shared" | "setups" | "trims" | "assignments" | "paint" | "skipped">;
type SessionMark = ProjectMark & Pick<State,
  "people" | "peopleFrame" | "paintPeople" | "targetId" | "frame" | "sourceId" | "projectId" | "projectName" | "projectDirty">;
const projectMark = (state: State): ProjectMark => ({
  sources: state.sources, targets: state.targets, shared: state.shared, setups: state.setups, trims: state.trims,
  assignments: state.assignments, paint: state.paint, skipped: state.skipped,
});
const sameOrder = (a: { id: string }[], b: { id: string }[]) =>
  a === b || (a.length === b.length && a.every((item, index) => item.id === b[index].id));
const sameProjectMark = (a: ProjectMark, b: ProjectMark) =>
  sameOrder(a.sources, b.sources) && sameOrder(a.targets, b.targets) && a.shared === b.shared && a.setups === b.setups &&
  a.trims === b.trims && a.assignments === b.assignments && a.paint === b.paint && a.skipped === b.skipped;
const sessionMark = (state: State): SessionMark => ({
  ...projectMark(state), people: state.people, peopleFrame: state.peopleFrame, paintPeople: state.paintPeople,
  targetId: state.targetId, frame: state.frame, sourceId: state.sourceId, projectId: state.projectId,
  projectName: state.projectName, projectDirty: state.projectDirty,
});
const sameSessionMark = (a: SessionMark, b: SessionMark) =>
  sameOrder(a.sources, b.sources) && sameOrder(a.targets, b.targets) && a.shared === b.shared && a.setups === b.setups && a.trims === b.trims &&
  a.assignments === b.assignments && a.paint === b.paint && a.skipped === b.skipped && a.people === b.people &&
  a.peopleFrame === b.peopleFrame && a.paintPeople === b.paintPeople && a.targetId === b.targetId && a.frame === b.frame &&
  a.sourceId === b.sourceId && a.projectId === b.projectId && a.projectName === b.projectName && a.projectDirty === b.projectDirty;
const faceRow = (value: unknown): value is TargetFace => {
  if (!isRecord(value) || !isHexId(value.id) || !isHexId(value.person) || !Array.isArray(value.box) ||
      !Array.isArray(value.to_face) || typeof value.thumb !== "string" || typeof value.score !== "number") return false;
  return value.box.length === 4 && value.to_face.length === 6 &&
    [...value.box, ...value.to_face, value.score].every((number) => typeof number === "number" && Number.isFinite(number));
};
function readProjectPage(raw: unknown, sources: Source[], targets: Target[], defaults: SwapOptions, id?: string | null, name?: string): ProjectPage | null {
  if (!isRecord(raw) || raw.version !== 1) return null;
  const sourceIds = new Set(sources.map((source) => source.id)), targetIds = new Set(targets.map((target) => target.id));
  const readSetup = (value: unknown): Setup | null => {
    if (!isRecord(value)) return null;
    const source = typeof value.sourceId === "string" && sourceIds.has(value.sourceId) ? value.sourceId : sources[0]?.id ?? null;
    const options = isRecord(value.options) ? value.options as Partial<SwapOptions> : {};
    return { options: { ...defaults, ...pick(options, defaults) }, sourceId: source };
  };
  const shared = readSetup(raw.shared) ?? { options: { ...defaults }, sourceId: sources[0]?.id ?? null };
  const setups = Object.fromEntries(Object.entries(isRecord(raw.setups) ? raw.setups : {})
    .filter(([key, value]) => targetIds.has(key) && readSetup(value))
    .map(([key, value]) => [key, readSetup(value)!]));
  const trims = Object.fromEntries(Object.entries(isRecord(raw.trims) ? raw.trims : {}).flatMap(([key, value]) => {
    const target = targets.find((item) => item.id === key);
    if (!target || !Array.isArray(value) || value.length !== 2 || !value.every((n) => typeof n === "number" && Number.isFinite(n))) return [];
    const start = clamp(Math.round(value[0] as number), 0, Math.max(0, target.frames - 1));
    const end = clamp(Math.round(value[1] as number), start + 1, target.frames);
    return [[key, [start, end] as Trim]];
  }));
  const readFaces = (value: unknown) => Object.fromEntries(Object.entries(isRecord(value) ? value : {})
    .filter(([key, list]) => targetIds.has(key) && Array.isArray(list))
    .map(([key, list]) => [key, (list as unknown[]).filter(faceRow)]));
  const people = readFaces(raw.people), paintPeople = readFaces(raw.paintPeople);
  const knownFaces = new Set([...Object.values(people), ...Object.values(paintPeople)].flat().map((face) => face.id));
  const knownPeople = new Map<string, Set<string>>();
  for (const target of targets) {
    knownPeople.set(target.id, new Set([...(people[target.id] ?? []), ...(paintPeople[target.id] ?? [])].map((face) => face.person)));
  }
  const assignments = Object.fromEntries(Object.entries(isRecord(raw.assignments) ? raw.assignments : {})
    .filter(([face, source]) => knownFaces.has(face) && typeof source === "string" && sourceIds.has(source))) as Record<string, string>;
  const paint = Object.fromEntries(Object.entries(isRecord(raw.paint) ? raw.paint : {}).flatMap(([targetId, items]) => {
    if (!targetIds.has(targetId) || !Array.isArray(items)) return [];
    const valid = (items as unknown[]).filter((item): item is Paint => {
      if (!isRecord(item) || !isHexId(item.person) || !knownPeople.get(targetId)?.has(item.person) || !Array.isArray(item.keys)) return false;
      return item.keys.every((key) => isRecord(key) && typeof key.frame === "number" && Number.isInteger(key.frame) && key.frame >= 0 &&
        Array.isArray(key.strokes) && key.strokes.every((stroke) => isRecord(stroke) &&
          ["original", "swapped", "erase"].includes(String(stroke.kind)) && validStrokeSize(stroke.size) &&
          validStrokePoints(stroke.points)));
    });
    return valid.length ? [[targetId, valid]] : [];
  }));
  const peopleFrame = Object.fromEntries(Object.entries(isRecord(raw.peopleFrame) ? raw.peopleFrame : {})
    .filter(([key, value]) => targetIds.has(key) && typeof value === "number" && Number.isFinite(value))
    .map(([key, value]) => [key, Math.max(0, Math.round(value as number))]));
  const skipped = Object.fromEntries(Object.entries(isRecord(raw.skipped) ? raw.skipped : {})
    .filter(([key, value]) => targetIds.has(key) && typeof value === "boolean")) as Record<string, boolean>;
  const savedTarget = typeof raw.targetId === "string" && targetIds.has(raw.targetId) ? raw.targetId : targets[0]?.id ?? null;
  const savedSource = typeof raw.sourceId === "string" && sourceIds.has(raw.sourceId) ? raw.sourceId : sources[0]?.id ?? null;
  const order = (value: unknown, ids: Set<string>, fallback: string[]) => {
    if (!Array.isArray(value)) return fallback;
    const first = value.filter((key): key is string => typeof key === "string" && ids.has(key));
    return [...new Set([...first, ...fallback])];
  };
  return {
    version: 1, shared, setups, trims, assignments, people, peopleFrame, paint, paintPeople, skipped,
    targetId: savedTarget, frame: typeof raw.frame === "number" && Number.isFinite(raw.frame) ? Math.max(0, Math.round(raw.frame)) : 0,
    sourceId: savedSource, projectId: id !== undefined ? id : (isHexId(raw.projectId) ? raw.projectId : null),
    projectName: name ?? (typeof raw.projectName === "string" && raw.projectName ? raw.projectName : "Untitled project"),
    sourceOrder: order(raw.sourceOrder, sourceIds, sources.map((source) => source.id)),
    targetOrder: order(raw.targetOrder, targetIds, targets.map((target) => target.id)),
  };
}
function sessionPage(raw: unknown, sources: Source[], targets: Target[], defaults: SwapOptions, info?: { id: string; name: string }) {
  if (!isRecord(raw) || raw.version !== 1) return null;
  const page = readProjectPage(raw.project, sources, targets, defaults, info?.id, info?.name);
  return page ? { page, dirty: raw.dirty === true } : null;
}

const JOB_PROGRESS_MS = 750;     // Running progress updates (~1.33 Hz; responsive without churning React)
const JOB_STORE_SYNC_MS = 3000;  // Sync running progress into `useStore().jobs` on Studio (keeps 3D env.progress moving without R3F commit spam)
const REPEATED_ACTION_WINDOW_MS = 750;
type RepeatedAction = { promise: Promise<unknown>; settledAt: number | null };
const repeatedActions = new Map<string, RepeatedAction>();

/** A quick second click should not launch the same render or retry twice. */
function oncePerClick<T>(key: string, run: () => Promise<T>): Promise<T> {
  const now = performance.now();
  const previous = repeatedActions.get(key);
  if (previous && (previous.settledAt === null || now - previous.settledAt < REPEATED_ACTION_WINDOW_MS)) {
    return previous.promise as Promise<T>;
  }

  const entry: RepeatedAction = { promise: Promise.resolve(undefined), settledAt: null };
  const promise = run().finally(() => {
    entry.settledAt = performance.now();
    window.setTimeout(() => {
      if (repeatedActions.get(key) === entry) repeatedActions.delete(key);
    }, REPEATED_ACTION_WINDOW_MS);
  });
  entry.promise = promise;
  repeatedActions.set(key, entry);
  return promise;
}

const pendingJobs = new Map<string, Job>();
const emittedJobs = new Map<string, Job>();
const jobProgressListeners = new Set<() => void>();
let jobProgressTimer = 0;
let jobProgressEmittedAt = 0;
let jobStoreSyncedAt = 0;

const notifyJobProgress = () => {
  for (const listener of jobProgressListeners) listener();
};
const clearJobProgressTimer = () => {
  clearTimeout(jobProgressTimer);
  jobProgressTimer = 0;
};
const sameStringList = (a: string[], b: string[]) =>
  a.length === b.length && a.every((item, index) => item === b[index]);
const sameJobItems = (a: Job["items"], b: Job["items"]) =>
  a.length === b.length && a.every((item, index) => {
    const other = b[index];
    return item.target_id === other.target_id && item.name === other.name &&
      item.kind === other.kind && item.start === other.start && item.end === other.end;
  });
const sameStageStates = (a: Job["stages"], b: Job["stages"]) => {
  if (!a?.length && !b?.length) return true;
  if (!a || !b || a.length !== b.length) return false;
  return a.every((stage, index) => {
    const other = b[index];
    return stage.id === other.id && stage.label === other.label && stage.state === other.state;
  });
};
const sameStageProgress = (a: Job["stages"], b: Job["stages"]) => {
  if (!a?.length && !b?.length) return true;
  if (!a || !b || a.length !== b.length) return false;
  return a.every((stage, index) => {
    const other = b[index];
    return stage.progress === other.progress && stage.detail === other.detail;
  });
};
const sameJobReport = (a: Job["report"], b: Job["report"]) => {
  if (a === b) return true;
  if (!a || !b) return false;
  return a.active_ranges === b.active_ranges &&
    a.active_frames === b.active_frames &&
    a.total_frames === b.total_frames &&
    a.skipped_frames_pct === b.skipped_frames_pct &&
    a.effective_fps === b.effective_fps &&
    a.verified === b.verified &&
    a.wall_s?.scan === b.wall_s?.scan &&
    a.wall_s?.prepass === b.wall_s?.prepass &&
    a.wall_s?.swap === b.wall_s?.swap &&
    a.wall_s?.finalize === b.wall_s?.finalize &&
    sameStringList(a.warnings ?? [], b.warnings ?? []);
};
const hasDiscreteJobChange = (before: Job, after: Job) =>
  before.state !== after.state ||
  before.message !== after.message ||
  (before.preview_frames === 0 && after.preview_frames > 0) ||
  before.partial_result !== after.partial_result ||
  before.can_resume !== after.can_resume ||
  before.can_cancel !== after.can_cancel ||
  before.total !== after.total ||
  before.batch !== after.batch ||
  before.kind !== after.kind ||
  before.created !== after.created ||
  (before.stage ?? null) !== (after.stage ?? null) ||
  !sameStageStates(before.stages, after.stages) ||
  !sameJobReport(before.report, after.report) ||
  !sameStringList(before.results, after.results) ||
  !sameStringList(before.targets, after.targets) ||
  !sameJobItems(before.items, after.items);
const sameJobProgress = (before: Job, after: Job) =>
  before.done === after.done &&
  before.progress === after.progress &&
  before.fps === after.fps &&
  before.elapsed === after.elapsed &&
  before.seconds_left === after.seconds_left &&
  before.kept === after.kept &&
  before.preview_frames === after.preview_frames &&
  sameStageProgress(before.stages, after.stages);
const subscribeJobProgress = (listener: () => void) => {
  jobProgressListeners.add(listener);
  return () => { jobProgressListeners.delete(listener); };
};

let toastId = 0;
let previewTimer = 0;
let previewRequest: AbortController | null = null;
let catalogueTicket = 0;
let projectBaseline: ProjectMark | null = null;
let projectBaselineSticky = false;
let projectGeneration = 0;
let projectOpenSeq = 0;
let sessionTimer = 0;
let sessionMute = false;
let sessionPending = false;
let sessionInFlight = false;
let sessionQueued = false;
let sessionObserved: SessionMark | null = null;
let sessionRetryState: ReturnType<typeof sessionState> | null = null;
let sessionRevision = 0;
let sessionUnsubscribe: (() => void) | null = null;
let sessionVisibilityCleanup: (() => void) | null = null;
let sessionRequest: Promise<{ state: Record<string, unknown> | null }> | null = null;
let sessionApplied = false;
let initGeneration = 0;
let updateCheckInFlight: { promise: Promise<UpdateStatus | null>; notifyError: boolean } | null = null;
let updateReadInFlight: { promise: Promise<UpdateStatus | null>; notifyError: boolean } | null = null;
let updateStatusSeq = 0;

const installedKey = (data: ModelsState) =>
  data.models.map((model) => `${model.kind}/${model.id}:${model.installed ? 1 : 0}`).sort().join(",");

const catalogueDiffers = (catalogue: Catalogue | null, data: ModelsState) =>
  !!catalogue && data.models.some((model) => {
    const entry = catalogue[model.kind].find((item) => item.id === model.id);
    return entry !== undefined && entry.installed !== model.installed;
  });

export const useStore = create<State & Actions>()((set, get) => {
  let findFacesActive = 0;
  let paintFacesSeq = 0;
  let sourcesUploading = 0;
  let targetsUploading = 0;
  const syncUploading = (preferred?: "sources" | "targets") => {
    if (preferred === "sources" && sourcesUploading > 0) set({ uploading: "sources" });
    else if (preferred === "targets" && targetsUploading > 0) set({ uploading: "targets" });
    else set({ uploading: sourcesUploading > 0 ? "sources" : targetsUploading > 0 ? "targets" : null });
  };
  const findFacesSeq = new Map<string, number>();
  const fail = (error: unknown) => {
    if (error instanceof DOMException && error.name === "AbortError") return;
    get().toast(error instanceof Error ? error.message : String(error), "error");
  };
  const dropPreview = () => {
    clearTimeout(previewTimer);
    previewRequest?.abort();
    previewRequest = null;
    const { url } = get().preview;
    if (url) URL.revokeObjectURL(url);
    set({ preview: NO_PREVIEW });
  };
  /** Clear stale timing/error text and abort any in-flight preview that no longer matches the stage. */
  const stalePreview = () => {
    previewRequest?.abort();
    previewRequest = null;
    const { preview } = get();
    if (preview.loading || preview.error !== null || preview.seconds !== null) {
      set({ preview: { ...preview, loading: false, error: null, seconds: null, timings: null } });
    }
  };
  /** Ask for a fresh preview once things have been quiet for a moment, or immediately when `delay <= 0`. */
  const touch = (delay = 280) => {
    clearTimeout(previewTimer);
    if (!get().livePreview || get().playing || get().comparing || get().scrubbing) return;
    if (delay <= 0) void get().refreshPreview();
    else previewTimer = window.setTimeout(() => void get().refreshPreview(), delay);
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
    const changed = setup.sourceId !== old.sourceId ||
      (Object.keys(options) as (keyof SwapOptions)[]).some((key) => options[key] !== old.options[key]);
    if (targetId && setups[targetId]) set({ setups: { ...setups, [targetId]: setup } });
    else {
      save("options", setup.options);
      set({ shared: setup });
    }
    showSetup(get().targetId);
    if (!changed) return;
    const current = get().targetId;
    const affectsCurrent = targetId ? targetId === current : !current || !get().setups[current];
    if (affectsCurrent) {
      stalePreview();
      touch();
    }
  };
  /** Undo and redo: take the last state from one pile and put the present one on the other. */
  const stepPaint = (from: "paintPast" | "paintFuture", to: "paintPast" | "paintFuture") => {
    const { targetId, paint } = get(), state = targetId && get()[from][targetId]?.at(-1);
    if (!targetId || !state) return;
    set({
      [from]: { ...get()[from], [targetId]: get()[from][targetId].slice(0, -1) }, paint: { ...paint, [targetId]: state },
      [to]: { ...get()[to], [targetId]: [...(get()[to][targetId] ?? []), paint[targetId] ?? []] },
    } as Partial<State>);
    stalePreview();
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
  const flushPendingJobs = (forceStore = false) => {
    clearJobProgressTimer();
    if (!pendingJobs.size) return;
    const now = performance.now();
    const entries = [...pendingJobs.values()];
    pendingJobs.clear();
    for (const job of entries) emittedJobs.set(job.id, job);
    jobProgressEmittedAt = now;
    const syncStore = forceStore || onPhone() || get().page === "batch" || now - jobStoreSyncedAt >= JOB_STORE_SYNC_MS;
    if (syncStore) {
      const updates = new Map(entries.map((job) => [job.id, job]));
      const jobs = get().jobs;
      const next = jobs.map((other) => updates.get(other.id) ?? other);
      for (const job of entries) if (!jobs.some((other) => other.id === job.id)) next.push(job);
      jobStoreSyncedAt = now;
      set({ jobs: next });
    }
    notifyJobProgress();
  };
  const syncStoreJobs = () => {
    clearJobProgressTimer();
    const now = performance.now();
    let emitted = false;
    if (pendingJobs.size) {
      for (const job of pendingJobs.values()) emittedJobs.set(job.id, job);
      pendingJobs.clear();
      jobProgressEmittedAt = now;
      emitted = true;
    }
    const jobs = get().jobs;
    let changed = false;
    const next = jobs.map((job) => {
      const live = emittedJobs.get(job.id);
      if (live && live !== job) { changed = true; return live; }
      return job;
    });
    if (changed) {
      jobStoreSyncedAt = now;
      set({ jobs: next });
    }
    if (emitted || changed) notifyJobProgress();
  };
  const updateJob = (job: Job, fromResponse = false, fromResume = false) => {
    const jobs = get().jobs;
    const prev = jobs.find((other) => other.id === job.id);
    const latest = pendingJobs.get(job.id) ?? emittedJobs.get(job.id) ?? prev;
    if (fromResponse && latest) {
      const latestFinished = ["done", "cancelled", "error"].includes(latest.state);
      const canRequeue = fromResume && (latest.state === "cancelled" || latest.state === "error");
      if ((latestFinished && (job.state === "queued" || job.state === "running") && !canRequeue) ||
          (latest.state === "running" && job.state === "queued") ||
          (latest.state === "running" && job.state === "running" &&
            (latest.done > job.done || (latest.can_cancel === false && job.can_cancel !== false)))) return;
    }
    // A reply and the events use separate connections: the older "waiting" event of
    // a quick job can arrive after its result and must not put it back in the queue.
    if (prev?.state === "done" && job.state !== "done") return;
    if (prev && latest && job.state === "running" && !hasDiscreteJobChange(prev, job)) {
      if (sameJobProgress(latest, job)) return;
      pendingJobs.set(job.id, job);
      const wait = JOB_PROGRESS_MS - (performance.now() - jobProgressEmittedAt);
      if (wait <= 0) flushPendingJobs();
      else if (!jobProgressTimer) jobProgressTimer = window.setTimeout(() => flushPendingJobs(), wait);
      return;
    }
    const before = prev?.state;
    const now = performance.now();
    pendingJobs.delete(job.id);
    if (!pendingJobs.size) clearJobProgressTimer();
    emittedJobs.set(job.id, job);
    jobProgressEmittedAt = now;
    jobStoreSyncedAt = now;
    set({ jobs: prev ? jobs.map((other) => (other.id === job.id ? job : other)) : [...jobs, job] });
    notifyJobProgress();
    if (before === job.state) return;
    if (job.state === "done") {
      const more = get().queue.order.length > 0 && !get().queue.paused;
      const text = job.message === "Finished" ? `${job.targets.length === 1 ? job.targets[0] : "Your swap"} is ready 🎉` : job.message;
      get().toast(text, "success");
      if (!more) announce(text, get().prefs);
      api.results().then((results) => {
        const current = get();
        const show = current.prefs.showResults && current.page === "studio" && !more && Boolean(job.results[0]);
        set({ results, ...(show ? { viewing: job.results[0] } : {}) });
      }).catch(fail);
    } else if (job.state === "error") get().toast(job.message, "error");
    if (["done", "error", "cancelled"].includes(job.state)) touch();
  };
  const applyProjectPage = (page: ProjectPage, sources: Source[], targets: Target[], dirty = false) => {
    const ordered = <T extends { id: string }>(items: T[], ids: string[]) => {
      const byId = new Map(items.map((item) => [item.id, item]));
      return [...ids.map((id) => byId.get(id)).filter((item): item is T => !!item), ...items.filter((item) => !ids.includes(item.id))];
    };
    const orderedSources = ordered(sources, page.sourceOrder), orderedTargets = ordered(targets, page.targetOrder);
    const trims = Object.fromEntries(orderedTargets.map((target) => [target.id, page.trims[target.id] ?? [0, target.frames] as Trim]));
    const targetId = page.targetId && orderedTargets.some((target) => target.id === page.targetId) ? page.targetId : orderedTargets[0]?.id ?? null;
    const target = orderedTargets.find((item) => item.id === targetId);
    const setup = (targetId && page.setups[targetId]) || page.shared;
    sessionMute = true;
    dropPreview();
    set({
      sources: orderedSources, targets: orderedTargets, sourceId: page.sourceId, targetId,
      frame: target ? clamp(page.frame, 0, Math.max(0, target.frames - 1)) : 0, playing: false, trims,
      shared: page.shared, setups: page.setups, options: setup?.options ?? null,
      assignments: page.assignments, people: page.people, peopleFrame: page.peopleFrame,
      paint: page.paint, paintPeople: page.paintPeople, skipped: page.skipped,
      paintPast: {}, paintFuture: {}, paintMode: false, paintFaces: null, paintPerson: null,
      projectId: page.projectId, projectName: page.projectName, projectDirty: dirty, viewing: null,
    });
    projectGeneration += 1;
    projectBaseline = projectMark(get());
    projectBaselineSticky = dirty;
    sessionObserved = sessionMark(get());
    sessionPending = false;
    sessionRetryState = null;
    sessionMute = false;
  };
  const sendSession = (urgent = false) => {
    clearTimeout(sessionTimer);
    if (!urgent && sessionInFlight) {
      sessionQueued = true;
      sessionPending = true;
      return;
    }
    sessionPending = false;
    sessionQueued = false;
    try {
      const state = sessionRetryState ?? sessionState(get()), revision = sessionRevision;
      sessionRetryState = state;
      if (!urgent) sessionInFlight = true;
      api.saveSession(state, urgent).then(() => {
        if (sessionRetryState === state) sessionRetryState = null;
        if (revision === sessionRevision) sessionPending = false;
      }).catch(() => {
        if (revision === sessionRevision) sessionPending = true;
      }).finally(() => {
        if (!urgent) {
          sessionInFlight = false;
          if (sessionQueued && !document.hidden) {
            sessionQueued = false;
            sendSession();
          }
        }
      });
    } catch {
      if (!urgent) sessionInFlight = false;
    }
  };
  const scheduleSession = () => {
    if (onPhone() || document.hidden) return;
    sessionRevision++;
    sessionRetryState = null;
    sessionPending = true;
    clearTimeout(sessionTimer);
    sessionTimer = window.setTimeout(() => { if (!document.hidden) sendSession(); }, 800);
  };
  const watchSession = () => {
    sessionUnsubscribe?.();
    sessionVisibilityCleanup?.();
    sessionObserved = sessionMark(get());
    sessionPending = false;
    const changed = () => {
      if (sessionMute || onPhone()) return;
      const state = get(), next = sessionMark(state);
      if (sessionObserved && sameSessionMark(next, sessionObserved)) return;
      sessionObserved = next;
      sessionRevision++;
      sessionRetryState = null;
      const dirty = projectBaselineSticky || (projectBaseline !== null && !sameProjectMark(projectMark(state), projectBaseline));
      if (dirty !== state.projectDirty) {
          sessionMute = true;
          set({ projectDirty: dirty });
          sessionMute = false;
          sessionObserved = sessionMark(get());
      }
      sessionPending = true;
      if (document.hidden) return;
      clearTimeout(sessionTimer);
      sessionTimer = window.setTimeout(() => { if (!document.hidden) sendSession(); }, 800);
    };
    sessionUnsubscribe = useStore.subscribe(changed);
    const visibility = () => {
      if (!sessionPending) return;
      if (document.hidden) sendSession(true);
      else sendSession();
    };
    const pageHide = () => { if (sessionPending) sendSession(true); };
    document.addEventListener("visibilitychange", visibility);
    window.addEventListener("pagehide", pageHide);
    sessionVisibilityCleanup = () => {
      document.removeEventListener("visibilitychange", visibility);
      window.removeEventListener("pagehide", pageHide);
    };
  };
  let saving: Promise<void> = Promise.resolve();
  // One after the other: the last click saves the last state.
  const persistProject = (asNew: boolean, name?: string): Promise<boolean> => {
    const result = saving.then(() => persistNow(asNew, name));
    saving = result.then(() => undefined);
    return result;
  };
  const persistNow = async (asNew: boolean, name?: string) => {
    const current = get(), projectName = name?.trim() || current.projectName;
    if (!projectName.trim()) {
      get().toast("Give the project a name first", "info");
      return false;
    }
    if (asNew && !name?.trim()) {
      get().toast("Type a name for the new project", "info");
      return false;
    }
    try {
      const captured = projectMark(current);
      const gen = projectGeneration;
      const state: ProjectPage = { ...projectPage(current), projectId: asNew ? null : current.projectId, projectName };
      const saved = !asNew && current.projectId
        ? await api.saveProject(current.projectId, state, projectName)
        : await api.createProject(projectName, state);
      if (gen === projectGeneration) {
        projectBaseline = captured;
        projectBaselineSticky = false;
        const dirty = !sameProjectMark(projectMark(get()), captured);
        set({ projectId: saved.id, projectName: saved.name, projectDirty: dirty });
      }
      set({ projects: await api.projects() });
      get().toast("Project saved \u{1F4BE}", "success");
      return true;
    } catch (error) { fail(error); return false; }
  };

  return {
    connected: false, engine: { state: "starting", message: "Connecting", provider: null }, gpu: null, catalogue: null, modelsState: null,
    projectId: null, projectName: "Untitled project", projects: [], projectDirty: false,
    sources: [], sourceId: null, targets: [], targetId: null, frame: 0, playing: false, trims: {},
    people: {}, peopleFrame: {}, assignments: {},
    paint: {}, paintPast: {}, paintFuture: {}, paintMode: false, brush: { kind: "original", size: 0.08, visible: true }, paintFaces: null, paintPeople: {}, paintPerson: null,
    options: null, shared: null, setups: {}, skipped: {},
    presets: [], facesets: null, facesetToOpen: null, settings: null, queue: { paused: false, order: [] }, page: "studio", settingsSection: "look",
    updateStatus: null, updateError: null, updateBusy: false, updateLoading: false, updateRunning: null, dismissedUpdateVersion: readDismissedUpdateVersion(),
    prefs: savedPrefs, layout: { ...LAYOUT, ...saved<Partial<LayoutSizes>>("layout", {}) }, comparing: false, livePreview: true, scrubbing: false, preview: NO_PREVIEW,
    night: null, problems: {}, phonesChanged: 0, edits: [], jobs: [], results: [], viewing: null, converts: [], convertSource: null, uploading: null, findingFaces: false, starting: false,
    cancelPending: {}, queueActionPending: null,
    themeId: themes.some((t) => t.id === savedTheme) ? savedTheme : themes[0].id,
    calm: saved("calm", matchMedia("(prefers-reduced-motion: reduce)").matches),
    toasts: [],

    init() {
      const generation = ++initGeneration, desktop = !onPhone();
      let retryTimer: number | undefined, asked = 0;
      const load = async (mine: number) => {
        const takeSession = desktop && !sessionApplied;
        const session = takeSession
          ? (sessionRequest ??= api.session().catch((error) => {
            if (error instanceof ApiError && error.status === 404) return { state: null };
            sessionRequest = null;
            throw error;
          }))
          : Promise.resolve({ state: null });
        const [catalogue, sources, targets, results, presets, settings, projects, savedSession] = await Promise.all([
          api.options(), api.sources(), api.targets(), api.results(), api.presets(), api.settings(),
          desktop ? api.projects().catch(() => []) : Promise.resolve([]), session,
        ]);
        if (mine !== asked || generation !== initGeneration) return;
        const { targetId, facesets } = get();
        const before = saved("optionsVersion", 1);  // read before savedOptions() moves it on
        const trims = Object.fromEntries(targets.map((t) => [t.id, get().trims[t.id] ?? ([0, t.frames] as Trim)]));
        const nextTargetId = targets.some((t) => t.id === targetId) ? targetId : (targets[0]?.id ?? null);
        const targetLost = targetId !== null && nextTargetId !== targetId;
        set({
          catalogue, targets, results, trims, presets, settings, facesets, projects,
          shared: get().shared ?? { options: { ...catalogue.defaults, ...pick(savedOptions(), catalogue.defaults) }, sourceId: null },
          targetId: nextTargetId,
          ...(targetLost ? { paintFaces: null, paintPerson: null } : {}),
        });
        checkSources(sources);
        if (facesets !== null) void get().loadFacesets();
        if (targetLost) {
          dropPreview();
          showSetup(nextTargetId);
        }
        if (takeSession) {
          sessionApplied = true;
          const restored = sessionPage(savedSession.state, sources, targets, catalogue.defaults);
          if (restored) {
            // the last session keeps its own setups, which still hold the old defaults
            for (const setup of [restored.page.shared, ...Object.values(restored.page.setups)]) {
              if (before < 5 && setup?.options.video_codec === "libx264") setup.options.video_codec = "h264_nvenc";
              if (before < 6 && setup?.options.enhancer_blend === 0.8) setup.options.enhancer_blend = 1;
            }
            if (restored.page.projectId && !projects.some((item) => item.id === restored.page.projectId)) {
              restored.page.projectId = null;
              restored.page.projectName = "Untitled project";
              restored.dirty = false;
            }
            applyProjectPage(restored.page, sources, targets, restored.dirty);
          } else {
            projectBaseline = projectMark(get());
            projectBaselineSticky = false;
            sessionObserved = sessionMark(get());
            sessionPending = false;
            sessionMute = true;
            set({ projectId: null, projectName: "Untitled project", projectDirty: false });
            sessionMute = false;
            sessionObserved = sessionMark(get());
          }
        }
        if (desktop) watchSession();
        touch();
      };
      // One failed request must not leave the studio empty until the page is reloaded: the whole answer is asked again.
      // A new "hello" starts over, and a studio that was torn down asks no more.
      const loadWithRetry = (attempt = 1): void => {
        clearTimeout(retryTimer);
        const mine = ++asked;
        load(mine).catch((error) => {
          if (mine !== asked || generation !== initGeneration) return;
          if (attempt < 4) { retryTimer = window.setTimeout(() => loadWithRetry(attempt + 1), 1500 * attempt); return; }
          fail(error);
        });
      };
      const stopListening = listen(
        (event) => {
          if (event.type === "converting") return acceptHdrEvent(event);
          if (event.type === "convert_job") return get().updateConvert(event.job);
          if (event.type === "job") return updateJob(event.job);
          if (event.type === "edit") return get().updateEdit(event.edit);
          if (event.type === "queue") return set({ queue: event.queue });
          if (event.type === "night") return set({ night: event.night });
          if (event.type === "problems") return set({ problems: { ...get().problems, [event.scan.result]: event.scan } });
          if (event.type === "problems_removed") return set({ problems: Object.fromEntries(Object.entries(get().problems).filter(([name]) => name !== event.result)) });
          if (event.type === "phone") return set({ phonesChanged: get().phonesChanged + 1 });
          if (event.type === "sources") {
            checkSources(event.sources);
            touch();
            return;
          }
          if (event.type === "facesets") return void (get().facesets && get().loadFacesets());
          if (event.type === "result_replaced") {
            const { old, new: name } = event;
            return void api.results().then((results) => set({ results, ...(get().viewing === old ? { viewing: name } : {}) })).catch(fail);
          }
          if (event.type === "models") return get().setModelsState(event.models);
          if (event.type === "job_removed") {
            pendingJobs.delete(event.id);
            emittedJobs.delete(event.id);
            if (!pendingJobs.size) clearJobProgressTimer();
            set({ jobs: get().jobs.filter((job) => job.id !== event.id) });
            notifyJobProgress();
            return;
          }
          if (event.type === "backup") return;
          if (event.type === "engine") {
            set({ engine: event.engine });
            touch();
            return;
          }
          if (event.type !== "hello") return;
          clearJobProgressTimer();
          pendingJobs.clear();
          emittedJobs.clear();
          for (const job of event.jobs) emittedJobs.set(job.id, job);
          jobStoreSyncedAt = performance.now();
          set({
            engine: event.engine, jobs: event.jobs, queue: event.queue, edits: event.edits, night: event.night ?? null,
            converts: event.converts ?? [],
            phonesChanged: get().phonesChanged + 1,
            problems: Object.fromEntries((event.problems ?? []).map((scan) => [scan.result, scan])),
          });
          notifyJobProgress();
          loadWithRetry();
        },
        (connected) => set({ connected }),
        () => {
          set({ connected: false });
          if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
            window.dispatchEvent(new Event("recast-unauthorized"));
          }
        },
      );
      const poll = () => {
        if (document.hidden || !get().connected) return;
        api.status().then(({ engine, gpu }) => {
          if (generation !== initGeneration || !get().connected) return;
          const prev = get(), sameEngine = prev.engine.state === engine.state && prev.engine.message === engine.message &&
            prev.engine.provider === engine.provider && prev.engine.standalone === engine.standalone && prev.engine.offline === engine.offline;
          const sameGpu = prev.gpu === gpu || (!!prev.gpu && !!gpu && prev.gpu.name === gpu.name &&
            prev.gpu.memory_used === gpu.memory_used && prev.gpu.memory_total === gpu.memory_total);
          if (sameEngine && sameGpu) return;
          set({ ...(sameEngine ? {} : { engine }), ...(sameGpu ? {} : { gpu }) });
        }).catch(() => {});
      };
      const timer = window.setInterval(poll, 3000);
      return () => {
        stopListening();
        clearInterval(timer);
        clearTimeout(retryTimer);
        clearTimeout(previewTimer);
        if (generation === initGeneration) {
          initGeneration++;
          clearJobProgressTimer();
          sessionUnsubscribe?.();
          sessionVisibilityCleanup?.();
          clearTimeout(sessionTimer);
        }
      };
    },

    saveProject: async (name) => { await persistProject(false, name); },
    saveProjectAs: (name) => persistProject(true, name),
    async openProject(id) {
      const seq = ++projectOpenSeq;
      try {
        const opened = await api.openProject(id), defaults = get().catalogue?.defaults ?? get().shared?.options;
        if (seq !== projectOpenSeq) return;
        if (!defaults) throw new Error("Project settings are still loading");
        const fallback = readProjectPage({ version: 1 }, opened.sources, opened.targets, defaults, opened.id, opened.name)!;
        const page = readProjectPage(opened.state, opened.sources, opened.targets, defaults, opened.id, opened.name) ?? fallback;
        applyProjectPage(page, opened.sources, opened.targets);
        scheduleSession();
        const projects = await api.projects();
        if (seq === projectOpenSeq) set({ projects });
        get().toast(`Opened ${opened.name} \u{1F4C2}`, "success");
      } catch (error) { fail(error); }
    },
    async renameProject(name) {
      const current = get(), next = name.trim();
      if (!current.projectId || !next) return false;
      try {
        const saved = await api.renameProject(current.projectId, next);
        const projects = await api.projects();
        set(get().projectId === saved.id
          ? { projectName: saved.name, projectDirty: get().projectDirty, projects }
          : { projects });
        return true;
      } catch (error) { fail(error); return false; }
    },
    async deleteProject(id) {
      const project = get().projects.find((item) => item.id === id);
      if (!project) return;
      try {
        await api.deleteProject(id);
        const active = get().projectId === id;
        if (active) {
          projectGeneration += 1;
          projectBaselineSticky = true;
          set({ projectId: null, projectName: "Untitled project", projectDirty: true });
        }
        set({ projects: get().projects.filter((item) => item.id !== id) });
      } catch (error) { fail(error); }
    },
    async newProject() {
      const seq = ++projectOpenSeq;
      try {
        const { defaults } = get().catalogue ?? { defaults: get().shared?.options };
        if (!defaults) throw new Error("Project settings are still loading");
        await api.newProject();
        if (seq !== projectOpenSeq) return;
        const page = readProjectPage({ version: 1 }, [], [], defaults, null, "Untitled project")!;
        applyProjectPage(page, [], []);
        scheduleSession();
        get().toast("Ready for a new project \u{1F3AC}", "success");
      } catch (error) { fail(error); }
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
      if (page === "batch") syncStoreJobs();
      set({ page, playing: false });
      if (page === "studio") touch(0);
    },
    setSettingsSection: (settingsSection) => set({ settingsSection }),
    openSettings(settingsSection) {
      set({ page: "settings", settingsSection, playing: false });
    },
    setUpdateStatus: (updateStatus) => { updateStatusSeq += 1; set({ updateStatus }); },
    setUpdateError: (updateError) => set({ updateError }),
    dismissUpdateNotice(version) {
      writeDismissedUpdateVersion(version);
      set({ dismissedUpdateVersion: version });
    },
    async loadUpdates(check = false, silent = false) {
      const existing = check ? updateCheckInFlight : updateReadInFlight;
      if (existing) {
        if (!silent) {
          existing.notifyError = true;
          set({ updateError: null, updateLoading: true });
        }
        return existing.promise;
      }
      if (!silent) set({ updateError: null, updateLoading: true });
      const seq = ++updateStatusSeq;
      const entry = {
        notifyError: !silent,
        promise: Promise.resolve<UpdateStatus | null>(null),
      };
      entry.promise = (async () => {
        try {
          const status = check ? await api.checkUpdates() : await api.updates();
          if (seq === updateStatusSeq) {
            set({ updateStatus: status, ...(entry.notifyError ? { updateError: null } : {}) });
          } else if (entry.notifyError) {
            set({ updateError: null });
          }
          return status;
        } catch (caught) {
          if (entry.notifyError) set({ updateError: errorText(caught) });
          return null;
        } finally {
          if (check && updateCheckInFlight === entry) updateCheckInFlight = null;
          if (!check && updateReadInFlight === entry) updateReadInFlight = null;
          set({ updateLoading: Boolean(updateCheckInFlight?.notifyError || updateReadInFlight?.notifyError) });
        }
      })();
      if (check) updateCheckInFlight = entry;
      else updateReadInFlight = entry;
      return entry.promise;
    },
    async startUpdateDownload() {
      if (get().updateBusy) return get().updateStatus;
      const seq = ++updateStatusSeq;
      set({ updateBusy: true, updateError: null });
      try {
        const status = await api.downloadUpdate();
        if (seq === updateStatusSeq) set({ updateStatus: status });
        return status;
      } catch (caught) {
        const message = errorText(caught);
        set({ updateError: message });
        get().toast(message, "error");
        return null;
      } finally {
        set({ updateBusy: false });
      }
    },
    async installUpdate() {
      if (get().updateBusy) return false;
      set({ updateBusy: true, updateError: null });
      try {
        await api.installUpdate();
        const update = get().updateStatus?.update;
        const alone = !!update && isOnlineInstaller(update);
        if (alone) set({ updateRunning: "restarting" });
        get().toast(alone ? "Recast is closing to update. It opens again by itself."
          : "The verified Recast installer is opening. Follow its prompts to finish the update.", "success");
        return true;
      } catch (caught) {
        set({ updateError: errorText(caught), updateRunning: null });
        return false;
      } finally {
        set({ updateBusy: false });
      }
    },
    async updateNow() {
      if (get().updateRunning) return;
      set({ updateRunning: "fetching" });
      let status = get().updateStatus;
      if (status?.download.state !== "ready") status = await get().startUpdateDownload();
      while (status?.download.state === "downloading") {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        status = (await get().loadUpdates(false, true)) ?? status; // one missed answer does not end the update
      }
      if (status?.download.state === "ready") await get().installUpdate();
      // Only the online installer closes Recast by itself; anything else leaves the button to be used again.
      if (get().updateRunning !== "restarting") set({ updateRunning: null });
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
      sourcesUploading += 1;
      syncUploading("sources");
      try {
        get().acceptSources(await api.addSources(files));
      } catch (error) { fail(error); } finally {
        sourcesUploading = Math.max(0, sourcesUploading - 1);
        syncUploading();
      }
    },
    async keepSource(id) {
      const saved = await get().changeFacesets(() => api.keepSource(id));
      if (!saved) return;
      try { checkSources(await api.sources()); } catch (error) { fail(error); }
      get().toast(`${saved.name} is saved. It will be in the cast every time Recast starts.`, "success");
    },
    editFaceset(facesetToOpen) {
      set({ facesetToOpen });
      get().setPage("facesets");
    },
    async removeSource(id) {
      try {
        await api.deleteSource(id);
        const sources = get().sources.filter((source) => source.id !== id);
        checkSources(sources);
        if (sources.length) { stalePreview(); touch(); } else dropPreview();
      } catch (error) { fail(error); }
    },
    selectSource: (sourceId) => change(get().targetId, { sourceId }),
    async moveSource(id, to) {
      const before = get().sources, moved = before.find((source) => source.id === id);
      if (!moved) return;
      const sources = before.filter((source) => source.id !== id);
      sources.splice(clamp(to, 0, sources.length), 0, moved);
      set({ sources });
      try {
        await api.orderSources(sources.map((source) => source.id));
        if (get().options?.mode === "in_order") { stalePreview(); touch(); }
      } catch (error) {
        if (get().sources === sources) set({ sources: before });
        fail(error);
      }
    },

    async addTargets(files) {
      const [first] = await get().uploadTargets(files);
      if (first) get().selectTarget(first.id);
    },
    async uploadTargets(files) {
      if (!files.length) return [];
      targetsUploading += 1;
      syncUploading("targets");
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
      } finally {
        targetsUploading = Math.max(0, targetsUploading - 1);
        syncUploading();
      }
    },
    acceptTargets(added) {
      const known = new Set(get().targets.map((target) => target.id));
      const fresh = added.filter((target) => (known.has(target.id) ? false : (known.add(target.id), true)));
      if (!fresh.length) return;
      set({
        targets: [...get().targets, ...fresh],
        trims: { ...get().trims, ...Object.fromEntries(fresh.map((t) => [t.id, [0, t.frames] as Trim])) },
      });
      if (!get().targetId) get().selectTarget(fresh[0].id);
    },
    acceptSources(added) {
      const known = new Set(get().sources.map((source) => source.id));
      const fresh = added.filter((source) => (known.has(source.id) ? false : (known.add(source.id), true)));
      if (fresh.length) set({ sources: [...get().sources, ...fresh] });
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
    updateConvert(job) {
      const before = get().converts.find((other) => other.id === job.id);
      if (before && ["done", "error", "cancelled"].includes(before.state)) return;
      if (before?.state === "running" && job.state === "queued") return;
      if (before?.state === "running" && job.state === "running" && job.progress < before.progress && job.stage === before.stage) return;
      set({ converts: [job, ...get().converts.filter((other) => other.id !== job.id)] });
      if (job.state === "done" && before?.state !== "done") {
        const after = job.output_bytes;
        const ratio = after !== null && after > 0 ? ` (${formatConvertRatio(job.input_bytes, after)})` : "";
        const sizes = after !== null && after > 0 ? ` — ${formatBytes(job.input_bytes)} → ${formatBytes(after)}${ratio}` : "";
        if (job.replaces && job.result === job.replaces) get().toast(job.message, "info");
        else get().toast(`${job.name} compressed${sizes}${job.message === "Finished" ? "" : `. ${job.message}`}`, "success");
        api.results().then((results) => set({ results })).catch(fail);
      } else if (job.state === "error" && before?.state !== "error") {
        get().toast(job.message || `${job.name} could not be compressed`, "error");
      }
    },
    openInConverter(kind, id) {
      set({ convertSource: { kind, id }, page: "convert", playing: false });
    },
    async startConvert(req) {
      try {
        const job = await api.startConvert(req);
        get().updateConvert(job);
        return job;
      } catch (error) { fail(error); return null; }
    },
    async cancelConvert(id) {
      return oncePerClick(`cancelConvert:${id}`, async () => {
        try { get().updateConvert(await api.cancelConvert(id)); } catch (error) { fail(error); }
      });
    },
    async forgetConvert(id) {
      return oncePerClick(`forgetConvert:${id}`, async () => {
        try {
          await api.deleteConvert(id);
          set({ converts: get().converts.filter((job) => job.id !== id) });
        } catch (error) { fail(error); }
      });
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
        else { dropPreview(); set({ targetId: null, frame: 0, playing: false, paintFaces: null, paintPerson: null }); showSetup(null); }
      } catch (error) { fail(error); }
    },
    selectTarget(targetId) {
      if (targetId !== get().targetId) dropPreview();
      const changed = targetId !== get().targetId;
      set({
        targetId, frame: get().trims[targetId]?.[0] ?? 0, playing: false, viewing: null,
        ...(changed ? { paintFaces: null, paintPerson: null } : {}),
      });
      showSetup(targetId);
      touch(0);
    },
    setFrame(frame, immediate = false) {
      const target = get().targets.find((t) => t.id === get().targetId);
      if (!target) return;
      const next = clamp(Math.round(frame), 0, target.frames - 1);
      if (next === get().frame) return;
      stalePreview();
      set({ frame: next });
      touch(immediate ? 0 : undefined);
    },
    setPlaying(playing) {
      const target = get().targets.find((t) => t.id === get().targetId);
      const next = playing && target?.kind === "video";
      if (next) stalePreview();
      set({ playing: next, viewing: playing ? null : get().viewing });
      if (!playing) touch();
    },
    setScrubbing(scrubbing) {
      if (scrubbing === get().scrubbing) return;
      if (scrubbing) stalePreview();
      set({ scrubbing });
      if (!scrubbing) touch(0);
    },
    setTrim(id, [start, end]) {
      const frames = get().targets.find((target) => target.id === id)?.frames ?? 1;
      const low = clamp(Math.round(start), 0, frames - 1);
      set({ trims: { ...get().trims, [id]: [low, clamp(Math.round(end), low + 1, frames)] } });
    },

    async findFaces() {
      const { targetId, frame } = get();
      if (!targetId) return;
      const seq = (findFacesSeq.get(targetId) ?? 0) + 1;
      findFacesSeq.set(targetId, seq);
      findFacesActive += 1;
      set({ findingFaces: true });
      try {
        const found = await api.findFaces(targetId, frame);
        const current = get();
        if (findFacesSeq.get(targetId) !== seq) return;
        if (!current.targets.some((target) => target.id === targetId)) return;
        const kept = (current.people[targetId] ?? []).filter((face) => current.assignments[face.id]);
        const keptIds = new Set(kept.map((face) => face.id));
        set({
          people: { ...current.people, [targetId]: [...kept, ...found.filter((face) => !keptIds.has(face.id))] },
          peopleFrame: { ...current.peopleFrame, [targetId]: frame },
        });
        if (get().targetId === targetId) {
          if (found.length) get().setOption("mode", "selected");
          else get().toast("No faces in this frame. Try another one 👀");
        }
      } catch (error) { fail(error); } finally {
        findFacesActive = Math.max(0, findFacesActive - 1);
        if (findFacesActive === 0) set({ findingFaces: false });
      }
    },
    assign(faceId, sourceId) {
      const { [faceId]: _, ...rest } = get().assignments;
      set({ assignments: sourceId ? { ...rest, [faceId]: sourceId } : rest });
      stalePreview();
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
      if (get().scrubbing || jobs.some((job) => job.state === "running")) return;
      previewRequest?.abort();
      const request = (previewRequest = new AbortController());
      set({ preview: { ...get().preview, loading: true, error: null, seconds: null, timings: null } });
      try {
        const { blob, seconds, timings } = await api.preview(selection, targetId, frame, request.signal, usefulPaint(get().paint[targetId]));
        if (request !== previewRequest || request.signal.aborted) return;
        const old = get().preview.url;
        set({ preview: { url: URL.createObjectURL(blob), key: `${targetId}:${frame}`, loading: false, error: null, seconds: seconds ?? null, timings } });
        if (old) window.setTimeout(() => URL.revokeObjectURL(old), 1000); // it may still be fading out
      } catch (error) {
        if (request !== previewRequest || request.signal.aborted) return;
        if (error instanceof ApiError && error.status === 499) {
          set({ preview: { ...get().preview, loading: false, error: null, seconds: null, timings: null } });
          return;
        }
        set({ preview: { ...get().preview, loading: false, error: error instanceof ApiError ? error.message : String(error), seconds: null, timings: null } });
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
      const seq = ++paintFacesSeq;
      set({ paintFaces: { key, faces: [], state: "finding" } });
      const current = () => seq === paintFacesSeq && get().paintFaces?.key === key;
      try {
        const faces = await api.findFaces(targetId, frame);
        if (!get().targets.some((target) => target.id === targetId)) return;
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
      stalePreview();
      touch();
    },
    undoPaint() { stepPaint("paintPast", "paintFuture"); },
    redoPaint() { stepPaint("paintFuture", "paintPast"); },
    setOwnSetup(id, own) {
      const { shared, setups } = get(), { [id]: old, ...rest } = setups;
      if (!shared || own === Boolean(old)) return;
      const beforeOptions = get().options, beforeSource = get().sourceId;
      set({ setups: own ? { ...setups, [id]: shared } : rest });
      if (id === get().targetId) {
        showSetup(id);
        if (get().options !== beforeOptions || get().sourceId !== beforeSource) stalePreview();
        touch();
      }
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
      const beforeOptions = get().options, beforeSource = get().sourceId;
      set({ setups: { ...setups, ...Object.fromEntries(to.filter((id) => id !== from).map((id) => [id, setup])) } });
      showSetup(get().targetId);
      if (get().options !== beforeOptions || get().sourceId !== beforeSource) {
        stalePreview();
        touch();
      }
    },
    setSkipped: (id, skipped) => set({ skipped: { ...get().skipped, [id]: skipped } }),
    async duplicateTarget(id) {
      try {
        const copy = await api.copyTarget(id);
        const { targets, trims, setups, shared, paint, paintPeople, people } = get(), at = targets.findIndex((target) => target.id === id) + 1;
        const copiedPaint = paint[id];
        let nextPaintPeople = paintPeople;
        if (copiedPaint?.length) {
          const base = paintPeople[id] ?? [];
          const seen = new Set(base.map((face) => face.person));
          const extra = (people[id] ?? []).filter((face) => {
            if (seen.has(face.person)) return false;
            seen.add(face.person);
            return true;
          });
          const merged = [...base, ...extra];
          if (merged.length) nextPaintPeople = { ...paintPeople, [copy.id]: merged };
        }
        set({
          targets: [...targets.slice(0, at), copy, ...targets.slice(at)],
          trims: { ...trims, [copy.id]: trims[id] ?? [0, copy.frames] },
          setups: shared ? { ...setups, [copy.id]: setups[id] ?? shared } : setups,
          paint: copiedPaint ? { ...paint, [copy.id]: copiedPaint } : paint, // never changed in place, so both can share it
          paintPeople: nextPaintPeople,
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
        const [start, end] = get().trims[target.id] ?? [0, target.frames];
        const paint = usefulPaint(get().paint[target.id]);
        jobs.push({ ...selectionFor(get(), target.id)!, targets: [{ target_id: target.id, start, end, ...(paint.length ? { paint } : {}) }], ...(batch ? { batch } : {}), ...(draft ? { draft } : {}) });
      }
      // The generated batch name may gain a suffix after the first click reaches the server.
      // Leave it out of the key so the second click still matches the first submission.
      const key = JSON.stringify([name?.trim() || null, Boolean(draft), jobs.map(({ batch: _batch, ...job }) => job)]);
      return oncePerClick(`start:${key}`, async () => {
        set({ playing: false, starting: true });
        try {
          (await api.startJobs(jobs)).forEach((job) => updateJob(job, true));
          return true;
        } catch (error) { fail(error); return false; }
        finally { set({ starting: false }); }
      });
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
      return oncePerClick(`full:${id}`, async () => {
        try { updateJob(await api.fullJob(id), true); } catch (error) { fail(error); }
      });
    },
    async cancelJob(id) {
      return oncePerClick(`cancel:${id}`, async () => {
        set((state) => ({ cancelPending: { ...state.cancelPending, [id]: true } }));
        try { updateJob(await api.cancelJob(id), true); } catch (error) { fail(error); }
        finally {
          set((state) => {
            const cancelPending = { ...state.cancelPending };
            delete cancelPending[id];
            return { cancelPending };
          });
        }
      });
    },
    async retryJob(id) {
      return oncePerClick(`retry:${id}`, async () => {
        try { updateJob(await api.retryJob(id), true); } catch (error) { fail(error); }
      });
    },
    async resumeJob(id) {
      return oncePerClick(`resume:${id}`, async () => {
        try { updateJob(await api.resumeJob(id), true, true); } catch (error) { fail(error); }
      });
    },
    setComparing(on) {
      set({ comparing: on });
      if (on) { previewRequest?.abort(); previewRequest = null; clearTimeout(previewTimer); set({ preview: { ...get().preview, loading: false } }); } else touch(0);
    },
    async forgetJob(id) {
      return oncePerClick(`forget:${id}`, async () => {
        try { await api.forgetJob(id); } catch (error) { fail(error); }
      });
    },
    async moveJob(id, to) {
      const before = get().queue, order = before.order.filter((other) => other !== id);
      order.splice(clamp(to, 0, order.length), 0, id);
      const next = { ...before, order };
      set({ queue: next });
      try { set({ queue: await api.orderJobs(order) }); } catch (error) {
        if (get().queue === next) set({ queue: before });
        else if (get().queue.order === order) set({ queue: { ...get().queue, order: before.order } });
        fail(error);
      }
    },
    async changeNight(patch) {
      try { set({ night: await api.changeNight(patch) }); } catch (error) { fail(error); }
    },
    async stayAwake() {
      try { set({ night: await api.stayAwake() }); } catch (error) { fail(error); }
    },
    async findProblems(name) {
      try {
        const scan = await api.findProblems(name);
        set({ problems: { ...get().problems, [name]: scan } });
        return true;
      } catch (error) { fail(error); return false; }
    },
    async stopProblems(name) {
      try { await api.stopProblems(name); } catch (error) { fail(error); }
    },
    async redoProblems(name, ranges, options) {
      try { updateJob(await api.redoProblems(name, ranges, options), true); return true; } catch (error) { fail(error); return false; }
    },
    async setPaused(paused, now) {
      if (get().queueActionPending) return;
      const pending = !paused ? "resume" : now ? "pause-now" : "pause-after";
      set({ queueActionPending: pending });
      try { set({ queue: await api.pauseQueue(paused, now) }); } catch (error) { fail(error); }
      finally { set({ queueActionPending: null }); }
    },

    async loadFacesets() {
      try { set({ facesets: await api.facesets() }); } catch (error) { fail(error); }
    },
    async changeFacesets<T>(change: () => Promise<T>): Promise<T | null> {
      let answer: T;
      try { answer = await change(); } catch (error) { fail(error); return null; }
      // The change is saved: a list that cannot be read again must not look like a failed change.
      try { set({ facesets: await api.facesets() }); } catch (error) { fail(error); }
      return answer;
    },
    async useFaceset(id) {
      try {
        const old = get().sources.find((item) => item.faceset_id === id), source = await api.useFaceset(id);
        if (old && old.id !== source.id) { // a changed set: the fresh copy takes the old one's place everywhere
          const swap = (value: string) => (value === old.id ? source.id : value);
          const fix = (setup: Setup): Setup => ({ ...setup, sourceId: setup.sourceId && swap(setup.sourceId) });
          const { shared, setups, assignments, sources: currentSources } = get();
          const hadOld = currentSources.some((item) => item.id === old.id);
          const replaced = hadOld
            ? currentSources.filter((item) => item.id !== source.id).map((item) => (item.id === old.id ? source : item))
            : currentSources.some((item) => item.id === source.id) ? currentSources : [...currentSources, source];
          set({
            shared: shared && fix(shared), setups: Object.fromEntries(Object.entries(setups).map(([key, setup]) => [key, fix(setup)])),
            assignments: Object.fromEntries(Object.entries(assignments).map(([face, value]) => [face, swap(value)])),
          });
          checkSources(replaced);
          if (hadOld) {
            try { await api.deleteSource(old.id); } catch (error) { fail(error); }
          }
          try { await api.orderSources(replaced.map((item) => item.id)); } catch (error) { fail(error); }
          stalePreview();
          touch();
        } else if (!old) {
          const sources = get().sources.some((item) => item.id === source.id) ? get().sources : [...get().sources, source];
          set({ sources });
          change(get().targetId, { sourceId: source.id });
        }
        get().toast(`${source.name} is ready to swap 🎭`, "success");
      } catch (error) { fail(error); }
    },
    async changeSettings(patch) {
      let saved: ServerSettings;
      try {
        saved = await api.changeSettings(patch);
        set({ settings: saved });
      } catch (error) { fail(error); return; }
      if (patch.output_dir !== undefined) {
        set({ viewing: null });
        try { set({ results: await api.results() }); } catch (error) { fail(error); }
      }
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
  if (prefs.notify && document.hidden && "Notification" in window && Notification.permission === "granted") {
    // Chrome on Android refuses this constructor. The news still arrives on the page.
    try { new Notification("Recast", { body: text }); } catch { /* no system notification */ }
  }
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
export const useJobProgress = (jobId: string | null): Job | null =>
  useSyncExternalStore(
    subscribeJobProgress,
    () => (jobId ? emittedJobs.get(jobId) ?? useStore.getState().jobs.find((job) => job.id === jobId) ?? null : null),
  );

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
