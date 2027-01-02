// Mirrors server/app.py and server/options.py.
export type EngineInfo = { state: "starting" | "ready" | "error"; message: string; provider: string | null; standalone?: boolean; offline?: boolean };
export type Gpu = { name: string; memory_used: number; memory_total: number }; // bytes
export type Status = { engine: EngineInfo; gpu: Gpu | null };

/** A face to put on somebody. `thumb` is a URL. */
export type Source = { id: string; name: string; pictures: number; thumb: string; faceset_id: string | null };
/** A picture or video to change. `frames` is 1 and `fps` 0 for pictures. */
export type Target = {
  id: string; name: string; kind: "image" | "video"; width: number; height: number;
  frames: number; fps: number; duration: number;
  hdr?: boolean;
  /** Set when the frames are not evenly timed. `times` is then the start of each frame, from the start of the file, once loaded. */
  timed?: boolean; times?: number[] | null;
};
export type ProjectSummary = {
  id: string; name: string; created: number; updated: number; bytes: number; files: string[]; faces: number; thumb: string;
};
export type ProjectRecord = Pick<ProjectSummary, "id" | "name" | "created" | "updated">;
export type OpenedProject = { id: string; name: string; sources: Source[]; targets: Target[]; state: Record<string, unknown> };
/** A face found in a target. `box` is x1, y1, x2, y2 in target pixels. */
export type TargetFace = {
  id: string; person: string; box: [number, number, number, number]; score: number; thumb: string;
  to_face: [number, number, number, number, number, number];
};

export type Stroke = { kind: "original" | "swapped" | "erase"; size: number; points: [number, number][] };
export type PaintKey = { frame: number; strokes: Stroke[] };
export type Paint = { person: string; keys: PaintKey[] };

export type SwapOptions = {
  mode: "all" | "first" | "in_order" | "selected";
  max_face_distance: number; // 0.01 to 1
  detection_threshold: number; // 0.3 to 0.8
  auto_rotate: boolean;
  no_face: "keep" | "retry_rotated" | "skip" | "skip_if_other_person" | "repeat_last";
  skip_faceless: boolean;
  swapper: "hyperswap_zero" | "inswapper" | "hyperswap" | "alphaface";
  enhancer: "none" | "gpen_zero" | "gpen_256" | "gpen" | "gpen_1024" | "gfpgan" | "codeformer" | "restoreformer" | "dmdnet";
  enhancer_blend: number; // 0 to 1
  match_light: number; // 0 to 1
  steady_video: boolean;
  resolution: 128 | 256 | 512;
  swap_steps: number; // 1 to 5
  mask: "none" | "xseg_zero" | "xseg" | "clip";
  mask_text: string;
  mask_top: number; mask_bottom: number; mask_left: number; mask_right: number; // 0 to 2
  face_edge_blend: number; // 0 to 200
  restore_mouth: boolean;
  mouth_edge_blend: number; // 0 to 200
  mouth_top: number; mouth_bottom: number; mouth_left: number; mouth_right: number; // 0 to 2
  inner_mouth_blend: number; // 0 to 1
  expression: "none" | "Happy" | "Sad" | "Angry" | "Surprised" | "Fear" | "Disgusted" | "Pain" | "Terror" | "Ecstasy";
  expression_strength: number; // 0 to 1
  match_pose: boolean;
  source_bank: boolean;
  image_format: "png" | "jpg" | "webp";
  video_format: "mp4" | "mkv" | "webm";
  video_codec: "libx264" | "libx265" | "h264_nvenc" | "hevc_nvenc" | "libvpx-vp9";
  video_quality: number; // 0 (best) to 51
  keep_audio: boolean;
};

export type ModelInfo = { id: string; installed: boolean; download_mb: number };
export type ModelKind = "swappers" | "enhancers" | "masks";
export type ModelRef = { kind: ModelKind; id: string };
export type ModelDownload = {
  state: "waiting" | "downloading" | "building";
  done: number; // bytes
  total: number; // bytes
  speed: number; // bytes per second
};
export type ManagedModel = {
  kind: ModelKind;
  id: string;
  installed: boolean;
  bytes: number;
  download_mb: number; // still to download
  standard: boolean; // belongs to the standard setup, cannot be deleted
  takes_along: ModelRef[]; // other models removed too because they share a file
  busy: string | null; // why it cannot be deleted now
  download: ModelDownload | null;
  error: string | null;
};
export type ModelsState = {
  models: ManagedModel[];
  face_finder: { bytes: number };
  leftovers: { bytes: number; count: number };
  disk: { models: number; free: number };
  models_dir?: string;
};
export type Catalogue = {
  defaults: SwapOptions;
  swappers: ModelInfo[]; enhancers: ModelInfo[]; masks: ModelInfo[];
  codecs: Record<SwapOptions["video_format"], SwapOptions["video_codec"][]>;
};

export type JobState = "queued" | "running" | "done" | "cancelled" | "error";
export type StageId = "scan" | "prepass" | "swap" | "finalize";
export type StageState = "pending" | "running" | "done" | "skipped" | "failed";
export type JobStage = {
  id: StageId; label: string; state: StageState; progress: number; // 0 to 1
  detail: string;
};
export type JobReport = {
  active_ranges: number; active_frames: number; total_frames: number; skipped_frames_pct: number;
  wall_s: Record<StageId, number>; effective_fps: number;
  verified: boolean; warnings: string[];
};
export type Job = {
  id: string; state: JobState; message: string; done: number; total: number; progress: number; // 0 to 1
  fps: number; elapsed: number; seconds_left: number | null; targets: string[]; results: string[]; created: number;
  items: { target_id: string; name: string; kind: Target["kind"]; start: number; end: number }[];
  batch: string | null; // jobs started together share this name
  kind: "swap" | "draft" | "redo"; // a quick try, or only the bad frames of an earlier result again
  can_resume: boolean; kept: number; // stopped or failed, but can go on after the first `kept` frames
  can_cancel: boolean; // false after the result handoff starts
  preview_frames: number; // checkpointed video frames available in the live preview
  partial_result: string | null; // full-length video with the processed frames and untouched remainder
  stages?: JobStage[] | null; // 4-stage render pipeline telemetry; absent for older jobs or images
  stage?: StageId | null;
  report?: JobReport | null;
};
/** `order` holds the ids of the waiting jobs, next one first. */
export type Queue = { paused: boolean; order: string[] };
export type Result = { name: string; size: number; created: number; kind: "image" | "video"; draft: boolean };

export type Selection = {
  options: SwapOptions; source_ids: string[]; assignments: { face_id: string; source_id: string }[];
};
/** Server request wall-time partition plus accumulated per-face pipeline stage time, in milliseconds. */
export type PreviewTimings = {
  setup: number; decode: number; engine: number; encode: number; other: number; total: number;
  stages: Partial<Record<"analysis" | "swap" | "mask" | "enhance" | "composite", number>>;
};
export type JobRequest = Selection & { targets: { target_id: string; start: number; end: number; paint?: Paint[] }[]; batch?: string; draft?: boolean };

/** Pictures of one person, saved on disk. The first picture is the cover. */
export type Faceset = {
  id: string; name: string; created: number; updated: number; pictures: { id: string; url: string }[];
  favourite: boolean; tags: string[]; note: string;
  used: number; // Unix time of the last "use in the studio", 0 for never
  in_cast: boolean; // kept: in the studio again at every start
  folder: string; // where the pictures are on this computer
  quality: { score: number; grade: "good" | "ok" | "poor"; checked: number } | null; // the last picture check, while the pictures are the same
};
export type CaptureAnglesResult = {
  faceset: Faceset;
  scanned: number;
  added: number;
  views: string[];
  missing: string[];
  timed_out: boolean;
};
/** A background scan for face angles. `error_status` is the HTTP status for a failed scan (409: engine busy). */
export type CaptureAnglesJob = {
  id: string;
  faceset_id: string;
  state: "queued" | "running" | "done" | "error" | "cancelled";
  stage: string;
  message: string;
  scanned: number;
  total: number;
  progress: number; // 0 to 1
  elapsed: number;
  seconds_left: number | null;
  result?: CaptureAnglesResult | null;
  error?: string | null;
  error_status?: number | null;
};
export type SwapAudit = {
  id: string;
  created: number;
  started: number | null;
  finished: number;
  outcome: "running" | "done" | "cancelled" | "error";
  kind: "swap" | "draft" | "redo";
  targets: { name: string; kind: "image" | "video"; start: number; end: number; frames: number }[];
  frame_counts: { done: number; total: number; saved: number };
  run_frame_counts?: { done: number; total: number }; // video frames of the last attempt only
  models: { swapper: string; enhancer: string; mask: string };
  provider: string | null;
  runtime?: {
    engine_choice: "cuda" | "tensorrt";
    precision: "mixed" | "fp32" | "fp16";
    threads: number;
    keep_models: boolean;
    faster_note: string;
  };
  settings: Record<string, unknown>;
  stage_wall_s: Record<string, number>;
  model_timings_ms: Record<string, number>;
  model_calls: Record<string, number>;
  timing_basis: string;
  stage_details: { id: string; label: string; state: string; progress: number; detail: string; done?: number; total?: number | null; rate?: number | null; eta_s?: number | null }[];
  results: string[];
  conversion?: { source: string; result: string; input_bytes: number; output_bytes: number; encoder: string | null; kept_original: boolean; seconds?: number | null; vmaf?: number | null }[];
  /* Newer records also say where the time went and what it means, see server/audit_record.py. */
  video?: { width: number | null; height: number | null; fps: number | null } | null;
  prepare_s?: number | null;
  stage_spans?: Record<string, [number, number]>;
  model_names?: Record<string, string>;
  active_step?: string | null;
  pipeline?: Record<string, AuditTiming>;
  failed_frames?: number;
  host?: AuditHost;
  telemetry?: { interval_s?: number; columns?: string[]; rows?: (number | null)[][] };
  analysis?: AuditAnalysis;
  report: Record<string, unknown>;
  batch?: string | null;
  format?: string;
  version?: number;
};
export type AuditTiming = { calls: number; ms: number; avg_ms: number | null; p50_ms: number | null; p95_ms: number | null; max_ms: number };
export type AuditHost = {
  gpu_name?: string | null; vram_total_gb?: number | null; vram_peak_gb?: number; vram_start_gb?: number | null;
  outside_peak_gb?: number; shared_peak_gb?: number; others?: [string, number][]; temp_peak?: number | null;
  thermal_s?: number; hardware_throttle_s?: number; cpu_avg?: number; ram_free_min_gb?: number | null;
  disk_free_gb?: number | null; longest_stall_s?: number;
};
export type AuditModel = {
  id: string; label: string; model: string | null; calls: number; total_ms: number; avg_ms: number | null;
  p50_ms: number | null; p95_ms: number | null; max_ms: number | null; usual_ms: number | null; ratio: number | null;
  verdict: "normal" | "slow" | "very_slow" | "fast" | "no_reference"; share: number;
};
export type AuditFinding = { level: "bad" | "warn" | "info" | "ok"; id: string; title: string; detail: string; action: string };
export type AuditBottleneck = { id: string; label: string; detail: string; share: number; workers_busy: number; shares: Record<string, number> };
export type AuditForecast = { eta_s: number | null; total_s: number | null; parts: Record<string, number>; unknown: string[]; basis: string | null };
export type AuditAnalysis = {
  models: AuditModel[]; bottleneck: AuditBottleneck | null; findings: AuditFinding[];
  usual: { runs: number; fps: number | null };
  forecast?: AuditForecast | null;
  live?: { t?: number; done?: number; fps?: number | null; stalled_s?: number; gpu?: number | null; vram_gb?: number | null; temp?: number | null; watts?: number | null; cpu?: number | null };
};
/** Answer of an import of many files: the sets made, and the files that could not be read. */
export type FacesetImport = { facesets: Faceset[]; failed: { name: string; why: string }[] };
export type Preset = { id: string; name: string; emoji: string; options: SwapOptions };
export type ServerSettings = {
  threads: number; // 1 to 8
  keep_models: boolean;
  output_dir: string; // what was typed; empty for the standard folder
  output_folder: string; // the folder in use, read only
  engine: "cuda" | "tensorrt"; // tensorrt: the optional faster engine, once installed; applies after a restart
  precision: "mixed" | "fp32" | "fp16"; // of the faster engine; applies after a restart
  converter_profile: ConvertProfileId;
  auto_convert: boolean;
  faster_installed: boolean; // the faster engine files are in place
  faster_busy: boolean; // installing or removing right now
  faster_note: string; // "on", "off", or why the faster engine is not used
  faster_can_remove: boolean; // startup is settled and the engine cannot create TensorRT sessions
};
export type SettingsPatch = Partial<Omit<ServerSettings,
  "output_folder" | "faster_installed" | "faster_busy" | "faster_note" | "faster_can_remove"
>>;
type Size = { count: number; bytes: number };
export type Storage = { results: Size; uploads: Size; facesets: Size; models: Size; free: number };

/** Backup and restore. What a backup holds, a backup being made, and what a checked file holds. */
export type BackupPart = "facesets" | "presets" | "settings" | "projects";
export type BackupSummary = { parts: Record<BackupPart, { count: number; bytes: number }>; free: number };
export type BackupJob = {
  id: string; kind: "make" | "check"; state: "making" | "ready" | "stopped" | "failed" | "checked";
  name: string; message: string; progress: number; bytes: number; created: number;
};
export type BackupState = "new" | "same" | "newer" | "older" | "different";
export type BackupDamage = { name: string; why: string };
export type BackupCheck = {
  id: string; file: string; app: string; created: number | null;
  parts: {
    facesets: { items: { id: string; name: string; pictures: number; bytes: number; state: BackupState }[]; damaged: BackupDamage[] };
    presets: { items: { id: string; name: string; emoji: string; state: BackupState }[]; damaged: BackupDamage[] };
    settings: { found: boolean; state: "same" | "different" | null; output_dir: string; output_here: boolean; damaged: BackupDamage[] };
    projects: { items: { id: string; name: string; bytes: number; state: BackupState }[]; damaged: BackupDamage[] };
  };
};
export type BackupOutcome = { added: string[]; replaced: string[]; skipped: string[]; damaged: BackupDamage[] };
export type BackupResult = { parts: Partial<Record<BackupPart, BackupOutcome>>; notes: string[] };
export type Commit = { hash: string; date: string; title: string };
export type About = { version: string; commit: Commit | null; python: string; torch: string | null; onnxruntime: string | null; provider: string | null };
export type InstallMode = "standalone" | "portable" | "pinokio";
export type UpdateSignatureStatus =
  | "valid"
  | "unsigned"
  | "invalid"
  | "untrusted"
  | "revoked"
  | "mismatch"
  | "error";

export interface UpdateSignature {
  status: UpdateSignatureStatus;
  signed: boolean;
  trusted: boolean;
  publisher: string | null;
  thumbprint: string | null;
  message: string;
}

export type UpdateDownload = {
  state: "idle" | "downloading" | "ready" | "error";
  done: number;
  total: number;
  filename: string | null;
  message: string | null;
  signature?: UpdateSignature | null;
};
/** What one version added and fixed, as headed lists of points. */
export type ReleaseSection = { title: string; items: string[] };
export type ReleaseEntry = { version: string; date: string | null; sections: ReleaseSection[]; installed?: boolean; newer?: boolean };
export type UpdateHistory = { current_version: string; versions: ReleaseEntry[] };
export type UpdateOffer = {
  available?: boolean;
  version: string;
  tag?: string;
  method: "patch" | "full" | "portable";
  executable?: string; // the installer file; not there for portable copies
  size: number;
  release_url: string;
  notes: string;
  published_at?: string;
  releases?: ReleaseEntry[]; // every version this copy does not have, newest first
};
export type UpdateStatus = {
  current_version: string;
  install_mode?: InstallMode;
  can_install_in_app?: boolean;
  checked_at?: string | null;
  update: UpdateOffer | null;
  download: UpdateDownload;
};

/** A stretch of a file in an edit. Order: turn (clockwise), mirror and flip, crop (shares of the turned picture), speed. */
export type EditPart = {
  target_id: string; start: number; end: number; speed: number; volume: number; // 0.25 to 4, 0 to 2
  turn: 0 | 90 | 180 | 270; mirror: boolean; flip: boolean; crop: [number, number, number, number] | null;
};
export type EditRequest = {
  parts: EditPart[]; width: number | null; height: number | null; fit: "bars" | "fill"; keep_sound: boolean;
  music: { sound_id: string; volume: number; loop: boolean } | null;
  format: "mp4" | "webm" | "gif" | "png" | "jpg" | "webp"; quality: "high" | "medium" | "small";
};
/** A file being made by the editor. `result` is its name among the results. */
export type EditJob = { id: string; name: string; state: JobState; message: string; progress: number; result: string | null; created: number };
export type Sound = { id: string; name: string; duration: number };

export type ConvertPreset = "everywhere" | "smallest" | "older";
export type ConvertGoal = "auto" | "max_quality" | "target_size";
export type ConvertProfileId = "a" | "b" | "c";
export type ConvertCapabilities = {
  nvenc_av1: boolean;
  nvenc_hevc: boolean;
  nvenc_h264: boolean;
  svtav1: boolean;
  x265: boolean;
  x264: boolean;
  vmaf: boolean;
  gpu_name: string | null;
};
export type ConvertRequest = {
  source_kind: "target" | "result";
  source_id: string;
  preset: ConvertPreset;
  goal: ConvertGoal;
  target_mb?: number | null;
  max_shrink?: boolean;
  smooth_gradients?: boolean;
};
export type ConvertEstimate = {
  input_bytes: number;
  duration: number;
  width: number;
  height: number;
  fps: number;
  codec: string;
  is_hdr: boolean;
  has_audio: boolean;
  encoder_label: string;
  estimated_bytes: number;
  estimated_ratio: number;
  warning: string | null;
};
export type ConvertJob = {
  id: string;
  name: string;
  source_kind: "target" | "result";
  source_id: string;
  preset: ConvertPreset;
  goal: ConvertGoal;
  target_mb: number | null;
  max_shrink: boolean;
  smooth_gradients: boolean;
  state: JobState;
  stage: "waiting" | "analyzing" | "encoding" | "verifying" | "done";
  message: string;
  progress: number;
  input_bytes: number;
  output_bytes: number | null;
  vmaf: number | null;
  encoder: string | null;
  chosen_cq: number | null;
  warning: string | null;
  result: string | null;
  replaces: string | null; // set for the conversion that follows a swap and takes its place
  created: number;
  elapsed: number;
};

/** How good one picture of a face set is. Angles are in degrees, the other numbers 0 to 1. */
export type PictureCheck = {
  id: string; grade: "good" | "ok" | "poor";
  sharpness: number; light: number; size: number; // `size`: how large the face is, 1 is large enough
  yaw: number; pitch: number; roll: number; // yaw below 0: the person looks to the left side of the picture
  view: "front" | "left" | "right" | "up" | "down" | "unknown";
  likeness: number; // to the rest of the set; low means that it may be somebody else
  duplicate_of: string | null; // id of a nearly identical, better picture
  share: number; // 0 to 1: how much this picture counts for the new face; all pictures together make 1
  notes: string[]; // short, for people: "Blurry", "Too dark"
};
export type FacesetCheck = {
  id: string; score: number; // 0 to 100 for the whole set
  pictures: PictureCheck[];
  views: Record<"front" | "left" | "right" | "up" | "down", number>; // usable pictures per view
  advice: string[]; // what to add or remove, most useful first
};

/** A stretch of a result that looks wrong. `end` is exclusive, frames count from the start of the result. */
export type Problem = {
  id: string; kind: "missing" | "unswapped" | "likeness" | "flicker"; start: number; end: number;
  score: number; // 0 to 1, how bad
  note: string;
};
export type ProblemScan = {
  result: string; state: "running" | "done" | "cancelled" | "error"; message: string; progress: number;
  frames: number; fps: number; problems: Problem[];
  compared: boolean; // looked at together with the original
  can_redo: boolean; why_not: string | null; // why single stretches cannot be swapped again
  options: SwapOptions | null; // what the result was made with
};

/** What happens to the queue at night. Times are seconds since the epoch. */
export type Night = {
  after: "nothing" | "sleep" | "shutdown"; // when everything in the queue is done; goes back to nothing afterwards
  stop_at: number | null; stop_how: "finish" | "now"; // pause then: after the running job, or at once
  start_at: number | null; // let a paused queue go on then
  countdown: { action: "sleep" | "shutdown"; at: number } | null; // can still be called off
  keep_awake: boolean; // Windows does not go to sleep while Recast works
  can: { sleep: boolean; shutdown: boolean };
  last_error?: string;
};

/** Recast on phones in the home network. Only a page on the computer itself can see or change this. */
export type PhoneAccess = {
  on: boolean; available: boolean; error: string | null;
  addresses: string[]; // "https://192.168.1.5:8601", the most likely one first
  fingerprint: string; // SHA-256 of the certificate, "AB:CD:…"
  devices: { id: string; name: string; created: number; last_seen: number; online: boolean }[];
  pairing: Pairing | null;
};
/** `url` holds everything a phone needs, `qr` shows it as a picture (data URL). `code` can be typed instead. */
export type Pairing = { code: string; url: string; qr: string; expires: number };
/** Who is asking: the computer itself, or a phone. */
export type Me = { local: boolean; device: { id: string; name: string } | null; computer: string };

/** A folder of the computer that phones may look into. `path` is only sent to the computer itself. */
export type SharedFolder = { id: string; name: string; path?: string; missing: boolean };
export type SharedFile = { name: string; kind: "folder" | "image" | "video" | "faceset"; size: number; modified: number };
export type SharedList = { folder: string; path: string; entries: SharedFile[]; total: number; offset: number };

/** The terminal inside the app. `frame` is a whole picture with colour codes, lines joined by "\r\n". */
export type TerminalKey = "o" | "p" | "s" | "r" | "t" | "d";
export type TerminalFrame = { frame: string; cols: number; rows: number };
export type TerminalLine = { t: number; stream: "out" | "err"; text: string };
export type TerminalLogFile = { name: string; size: number; modified: number };
/** What the launcher menu can do. `confirm` is the question to ask first. */
export type LauncherAction = { id: string; label: string; enabled: boolean; confirm: string | null };
export type Launcher = { standalone: boolean; actions: LauncherAction[] };

export type ServerEvent =
  | { type: "hello"; engine: EngineInfo; jobs: Job[]; queue: Queue; edits: EditJob[]; night?: Night; problems?: ProblemScan[]; backup?: BackupJob | null; converts?: ConvertJob[] }
  | { type: "night"; night: Night }
  | { type: "problems"; scan: ProblemScan }
  | { type: "problems_removed"; result: string }
  | { type: "phone" } // something about the phones changed, ask again
  | { type: "edit"; edit: EditJob }
  | { type: "queue"; queue: Queue }
  | { type: "job_removed"; id: string }
  | { type: "engine"; engine: EngineInfo }
  | { type: "models"; models: ModelsState }
  | { type: "job"; job: Job }
  | { type: "backup"; backup: BackupJob }
  | { type: "convert_job"; job: ConvertJob }
  | { type: "sources"; sources: Source[] } // the server changed the cast, for example with the saved faces
  | { type: "facesets" }
  | { type: "result_replaced"; old: string; new: string }
  | { type: "converting"; id: string; name: string; progress: number; status: "running" | "done" | "unavailable"; message?: string };
