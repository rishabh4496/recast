// Mirrors server/app.py and server/options.py.
export type EngineInfo = { state: "starting" | "ready" | "error"; message: string; provider: string | null };
export type Gpu = { name: string; memory_used: number; memory_total: number }; // bytes
export type Status = { engine: EngineInfo; gpu: Gpu | null };

/** A face to put on somebody. `thumb` is a URL. */
export type Source = { id: string; name: string; pictures: number; thumb: string; faceset_id: string | null };
/** A picture or video to change. `frames` is 1 and `fps` 0 for pictures. */
export type Target = {
  id: string; name: string; kind: "image" | "video"; width: number; height: number;
  frames: number; fps: number; duration: number;
  /** Set when the frames are not evenly timed. `times` is then the start of each frame, from the start of the file, once loaded. */
  timed?: boolean; times?: number[] | null;
};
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
  swapper: "inswapper" | "hyperswap" | "alphaface";
  enhancer: "none" | "gpen_zero" | "gpen_256" | "gpen" | "gpen_1024" | "gfpgan" | "codeformer" | "restoreformer" | "dmdnet";
  enhancer_blend: number; // 0 to 1
  match_light: number; // 0 to 1
  steady_video: boolean;
  resolution: 128 | 256 | 512;
  swap_steps: number; // 1 to 5
  mask: "none" | "xseg" | "clip";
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
export type Catalogue = {
  defaults: SwapOptions;
  swappers: ModelInfo[]; enhancers: ModelInfo[]; masks: ModelInfo[];
  codecs: Record<SwapOptions["video_format"], SwapOptions["video_codec"][]>;
};

export type JobState = "queued" | "running" | "done" | "cancelled" | "error";
export type Job = {
  id: string; state: JobState; message: string; done: number; total: number; progress: number; // 0 to 1
  fps: number; elapsed: number; seconds_left: number | null; targets: string[]; results: string[]; created: number;
  items: { target_id: string; name: string; kind: Target["kind"]; start: number; end: number }[];
  batch: string | null; // jobs started together share this name
  can_resume: boolean; kept: number; // stopped or failed, but can go on after the first `kept` frames
};
/** `order` holds the ids of the waiting jobs, next one first. */
export type Queue = { paused: boolean; order: string[] };
export type Result = { name: string; size: number; created: number; kind: "image" | "video" };

export type Selection = {
  options: SwapOptions; source_ids: string[]; assignments: { face_id: string; source_id: string }[];
};
export type JobRequest = Selection & { targets: { target_id: string; start: number; end: number; paint?: Paint[] }[]; batch?: string };

/** Pictures of one person, saved on disk. The first picture is the cover. */
export type Faceset = { id: string; name: string; created: number; updated: number; pictures: { id: string; url: string }[] };
export type Preset = { id: string; name: string; emoji: string; options: SwapOptions };
export type ServerSettings = {
  threads: number; // 1 to 8
  keep_models: boolean;
  output_dir: string; // what was typed; empty for the standard folder
  output_folder: string; // the folder in use, read only
};
type Size = { count: number; bytes: number };
export type Storage = { results: Size; uploads: Size; facesets: Size; models: Size; free: number };
export type About = { version: string; python: string; torch: string | null; onnxruntime: string | null; provider: string | null };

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

export type ServerEvent =
  | { type: "hello"; engine: EngineInfo; jobs: Job[]; queue: Queue; edits: EditJob[] }
  | { type: "edit"; edit: EditJob }
  | { type: "queue"; queue: Queue }
  | { type: "job_removed"; id: string }
  | { type: "engine"; engine: EngineInfo }
  | { type: "job"; job: Job };
