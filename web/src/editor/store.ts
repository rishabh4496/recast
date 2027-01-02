// Everything the editor page knows. Files, results and running edits live in the main store.
import { create } from "zustand";
import { useShallow } from "zustand/shallow";
import { api } from "../api/client";
import type { Target } from "../api/types";
import { useStore } from "../store";
import { locate, newClip, newKey, OUTPUT, startOf, timeOf, toRequest, totalSeconds, type Clip, type Output, type Project, type Targets } from "./model";

type State = Project & {
  selected: string | null; // key of the part the tools change
  time: number; // playhead, in seconds of the finished video
  playing: boolean;
  cropping: boolean; // the stage shows the whole picture with a crop frame on it
  shape: number | null; // width / height the crop frame keeps, null is free
  past: Project[]; future: Project[];
  editId: string | null; // the edit started last
  busy: "adding" | "sound" | "frame" | "saving" | null;
};
type Actions = {
  /** Put files at the end. A photo stands alone, so it starts a new edit, and so does a video after a photo. */
  add(targetIds: string[]): void;
  addFiles(files: File[]): Promise<void>;
  /** Show the editor with just this file. */
  open(targetId: string): void;
  openResult(name: string): Promise<void>;
  select(key: string): void; // also moves the playhead into the part
  seek(time: number): void;
  step(frames: number): void; // frames of the file under the playhead, across parts
  setPlaying(playing: boolean): void;
  setCropping(cropping: boolean): void;
  setShape(shape: number | null): void;
  /** Changes with the same `tag` shortly after each other are undone together, such as one drag of a slider. */
  changeClip(key: string, patch: Partial<Clip>, tag?: string): void;
  changeAll(patch: Partial<Clip>): void;
  /** Between hold(true) and hold(false), as in a drag, changes with the same tag are undone together however long it takes. */
  hold(on: boolean): void;
  /** Move one end of a part; it keeps at least one frame. The playhead shows the new edge. */
  trim(key: string, edge: "start" | "end", frame: number): void;
  split(): void; // at the playhead: the frame under it begins the second half
  duplicate(key: string): void;
  remove(key: string): void;
  move(key: string, to: number): void;
  clear(): void;
  setOut(patch: Partial<Output>, tag?: string): void;
  addMusic(file: File): Promise<void>;
  undo(): void;
  redo(): void;
  save(): Promise<void>;
  stop(editId: string): Promise<void>;
  /** The frame under the playhead, turned and cropped: to the results, to the files to swap, or as source faces. */
  saveFrame(to: "photo" | "target" | "face"): Promise<void>;
};

let index: { list: Target[]; map: Targets } = { list: [], map: new Map() };
/** The files by id. The same map for as long as the list is the same. */
export function targetMap(list = useStore.getState().targets): Targets {
  if (index.list !== list) index = { list, map: new Map(list.map((target) => [target.id, target])) };
  return index.map;
}
export const useTargets = () => targetMap(useStore((s) => s.targets));

let lastTag = "", lastChange = 0, held = false;

export const useEditor = create<State & Actions>()((set, get) => {
  const fail = (error: unknown) => useStore.getState().toast(error instanceof Error ? error.message : String(error), "error");
  const change = (patch: Partial<Project>, tag = "") => {
    const { clips, out, past } = get(), now = performance.now();
    const together = tag !== "" && tag === lastTag && (held || now - lastChange < 900);
    [lastTag, lastChange] = [tag, now];
    set({ ...patch, future: [], ...(together ? {} : { past: [...past.slice(-99), { clips, out }] }) });
    tidy();
  };
  /** The playhead and the selection stay on something that exists. */
  const tidy = () => {
    const { clips, time, selected, cropping } = get(), total = totalSeconds(clips, targetMap());
    const nextSelected = clips.some((clip) => clip.key === selected) ? selected : (locate(clips, time, targetMap())?.clip.key ?? null);
    set({
      time: Math.min(time, total), selected: nextSelected,
      cropping: cropping && clips.length > 0, ...(clips.length ? {} : { playing: false }),
      ...(nextSelected !== selected ? { shape: null } : {}),
    });
  };
  const show = (clips: Clip[], at: number, frame: number) => set({ time: timeOf(clips, at, frame, targetMap()), selected: clips[at].key });
  const go = (from: "past" | "future", to: "past" | "future") => {
    const { clips, out } = get(), state = get()[from].at(-1);
    if (!state) return;
    lastTag = "";
    set({ ...state, [from]: get()[from].slice(0, -1), [to]: [...get()[to], { clips, out }] } as Partial<State>);
    tidy();
  };
  const busy = async (what: State["busy"], work: () => Promise<void>) => {
    if (get().busy) return useStore.getState().toast("One moment, the last step is still going. Then try again ⏳");
    set({ busy: what });
    try { await work(); } catch (error) { fail(error); } finally { set({ busy: null }); }
  };

  // Files that are deleted leave the edit, and the steps back to it.
  useStore.subscribe((state, before) => {
    if (state.targets === before.targets) return;
    const map = targetMap(state.targets), known = (clip: Clip) => map.has(clip.target_id);
    const clean = (project: Project) => (project.clips.every(known) ? project : { ...project, clips: project.clips.filter(known) });
    if ([get(), ...get().past, ...get().future].every((project) => project.clips.every(known))) return;
    const lost = get().clips.filter((clip) => !known(clip)).length;
    if (lost) useStore.getState().toast(`${lost === 1 ? "One part" : `${lost} parts`} left the edit, because the file is gone`);
    set({ clips: clean(get()).clips, past: get().past.map(clean), future: get().future.map(clean) });
    tidy();
  });

  return {
    clips: [], out: OUTPUT, selected: null, time: 0, playing: false, cropping: false, shape: null, past: [], future: [], editId: null, busy: null,

    add(targetIds) {
      const map = targetMap(), files = targetIds.flatMap((id) => map.get(id) ?? []);
      if (!files.length) return;
      const photo = files.find((file) => file.kind === "image"), old = get().clips;
      const alone = photo !== undefined || (old[0] && map.get(old[0].target_id)?.kind === "image");
      const added = (photo ? [photo] : files).map(newClip), clips = alone ? added : [...old, ...added];
      if (alone && old.length) useStore.getState().toast("Photos are edited one at a time. Undo brings the last edit back ↩️");
      else if (photo && files.length > 1) useStore.getState().toast("Photos are edited one at a time, so only the photo was added");
      change({ clips });
      set({ playing: false, cropping: false, ...(alone ? { shape: null } : {}) });
      show(clips, clips.length - added.length, added[0].start);
    },
    addFiles: (files) => files.length ? busy("adding", async () => {
      const added = await useStore.getState().uploadTargets(files);
      get().add(added.map((target) => target.id));
    }) : Promise.resolve(),
    open(targetId) {
      const target = targetMap().get(targetId);
      if (!target) return;
      const clips = [newClip(target)];
      change({ clips });
      set({ playing: false, cropping: false, shape: null, editId: null });
      show(clips, 0, 0);
      useStore.getState().setPage("editor");
    },
    openResult: (name) => busy("adding", async () => {
      const target = await useStore.getState().useResult(name);
      if (target) get().open(target.id);
    }),
    select(key) {
      const { clips, time, selected } = get(), at = clips.findIndex((clip) => clip.key === key);
      if (at < 0) return;
      const resetShape = key !== selected ? { shape: null } : {};
      if (locate(clips, time, targetMap())?.index === at) set({ selected: key, ...resetShape });
      else {
        set(resetShape);
        show(clips, at, clips[at].start);
      }
    },
    seek(time) {
      const { clips } = get(), at = Math.min(Math.max(0, time), totalSeconds(clips, targetMap()));
      const here = locate(clips, at, targetMap());
      set({ time: at, ...(here ? { selected: here.clip.key } : {}) });
    },
    step(frames) {
      const { clips, time } = get(), map = targetMap(), here = locate(clips, time, map);
      if (!here) return;
      let { index: at, frame } = here;
      frame += frames;
      while (frame < clips[at].start && at > 0) { frame += clips[at - 1].end - clips[at].start; at--; }
      while (frame >= clips[at].end && at < clips.length - 1) { frame += clips[at + 1].start - clips[at].end; at++; }
      set({ playing: false });
      show(clips, at, frame);
    },
    setPlaying(playing) {
      const { clips, time } = get(), total = totalSeconds(clips, targetMap());
      if (playing && total <= 0) return;
      const ended = playing && (locate(clips, time, targetMap())?.index === clips.length - 1) && total - time < 0.06;
      set({ playing, ...(playing ? { cropping: false } : {}), ...(ended ? { time: 0, selected: clips[0].key } : {}) });
    },
    setCropping: (cropping) => set({ cropping: cropping && get().clips.length > 0, playing: false }),
    setShape: (shape) => set({ shape }),

    changeClip(key, patch, tag) {
      const { clips, time } = get(), map = targetMap(), here = locate(clips, time, map);
      const next = clips.map((clip) => (clip.key === key ? { ...clip, ...patch } : clip));
      change({ clips: next }, tag && `${tag} ${key}`);
      if (here && patch.speed) set({ time: timeOf(next, here.index, here.frame, map) }); // the same picture stays on the stage
    },
    hold(on) {
      held = on;
      lastTag = ""; // neither the change before a drag nor the one after it belongs to it
    },
    changeAll(patch) {
      const { clips, time } = get(), map = targetMap(), here = locate(clips, time, map);
      const next = clips.map((clip) => ({ ...clip, ...patch }));
      change({ clips: next });
      if (here && patch.speed) set({ time: timeOf(next, here.index, here.frame, map) });
    },
    trim(key, edge, frame) {
      const { clips } = get(), at = clips.findIndex((clip) => clip.key === key), clip = clips[at], target = clip && targetMap().get(clip.target_id);
      if (!target || target.kind === "image") return;
      const value = Math.round(edge === "start" ? Math.min(Math.max(0, frame), clip.end - 1) : Math.max(Math.min(target.frames, frame), clip.start + 1));
      if (value === clip[edge]) return;
      const next = clips.map((other) => (other === clip ? { ...clip, [edge]: value } : other));
      change({ clips: next }, `trim ${edge} ${key}`);
      show(next, at, edge === "start" ? value : value - 1);
    },
    split() {
      const { clips, time } = get(), map = targetMap(), here = locate(clips, time, map);
      if (!here) return;
      const { clip, frame, index: at } = here;
      if (map.get(clip.target_id)?.kind === "image") return;
      if (frame <= clip.start) return useStore.getState().toast("Move the playhead into the part, to where it should be cut ✂️");
      const second = { ...clip, key: newKey(), start: frame };
      const next = [...clips.slice(0, at), { ...clip, end: frame }, second, ...clips.slice(at + 1)];
      change({ clips: next });
      show(next, at + 1, frame);
    },
    duplicate(key) {
      const { clips } = get(), at = clips.findIndex((clip) => clip.key === key);
      if (at < 0 || targetMap().get(clips[at].target_id)?.kind === "image") return;
      const next = [...clips.slice(0, at + 1), { ...clips[at], key: newKey() }, ...clips.slice(at + 1)];
      change({ clips: next });
      show(next, at + 1, next[at + 1].start);
    },
    remove(key) {
      const { clips } = get(), at = clips.findIndex((clip) => clip.key === key);
      if (at < 0) return;
      const next = clips.filter((clip) => clip.key !== key);
      change({ clips: next });
      if (next.length) show(next, Math.min(at, next.length - 1), next[Math.min(at, next.length - 1)].start);
    },
    move(key, to) {
      const { clips, time } = get(), map = targetMap(), here = locate(clips, time, map);
      const from = clips.findIndex((clip) => clip.key === key), at = Math.min(Math.max(0, to), clips.length - 1);
      if (from < 0 || from === at) return;
      const next = clips.filter((clip) => clip.key !== key);
      next.splice(at, 0, clips[from]);
      change({ clips: next });
      if (here) show(next, next.findIndex((clip) => clip.key === here.clip.key), here.frame);
    },
    clear() {
      if (get().clips.length) change({ clips: [] });
      set({ time: 0, shape: null, editId: null });
    },
    setOut: (patch, tag) => change({ out: { ...get().out, ...patch } }, tag),
    addMusic: (file) => busy("sound", async () => {
      const [sound] = await api.addSounds([file]);
      get().setOut({ music: { sound, volume: 1, loop: true } });
    }),
    undo: () => go("past", "future"),
    redo: () => go("future", "past"),

    save: () => busy("saving", async () => {
      const { clips, out } = get();
      if (!clips.length) return;
      const edit = await api.startEdit(toRequest({ clips, out }, targetMap()));
      useStore.getState().updateEdit(edit);
      set({ editId: edit.id });
    }),
    stop: (editId) => api.cancelEdit(editId).then(useStore.getState().updateEdit, fail),
    saveFrame: (to) => busy("frame", async () => {
      const { clips, time } = get(), here = locate(clips, time, targetMap()), main = useStore.getState();
      if (!here) return;
      const { key: _, ...part } = here.clip, made = await api.saveFrame(part, here.frame, to);
      if (made.result) {
        useStore.setState({ results: await api.results() });
        main.toast(`Saved as ${made.result} 📸`, "success");
      } else if (made.target) {
        useStore.getState().acceptTargets([made.target]);
        main.toast("The frame is in your photos and videos, ready to swap 🎬", "success");
      } else if (made.sources) {
        useStore.getState().acceptSources(made.sources);
        main.toast(made.sources.length === 1 ? "The face is in your cast 🎭" : `${made.sources.length} faces are in your cast 🎭`, "success");
      }
    }),
  };
});

/** The part and frame under the playhead. */
export function useHere() {
  const targets = useTargets();
  return useEditor(useShallow((s) => locate(s.clips, s.time, targets) ?? { index: -1, clip: null, frame: 0 }));
}
/** The part that the tools change, and its file. */
export function useSelected() {
  const targets = useTargets(), clip = useEditor((s) => s.clips.find((other) => other.key === s.selected) ?? null);
  return { clip, target: (clip && targets.get(clip.target_id)) ?? null };
}
export { startOf };
