// Plays the edit part after part. Two video elements take turns: while one plays, the other waits on the first frame of the next part.
import { useEffect, useRef, useState, type RefObject } from "react";
import { fileUrl, soundUrl } from "../api/client";
import { frameAt, timeOf as frameTime } from "../api/timing";
import { Layer } from "./Layer";
import { locate, startOf, timeOf, totalSeconds, type Clip, type Size } from "./model";
import { targetMap, useEditor, useTargets } from "./store";
import { useStore } from "../store";

type Slot = 0 | 1;
type Shown = { slot: Slot; clips: [Clip | null, Clip | null] };
const other = (slot: Slot): Slot => (slot === 0 ? 1 : 0);
const unplayable = new Set<string>(); // files this browser cannot play, such as gif and avi; their frames are shown as pictures

/** `onLive`: whether a video is on show right now, or pictures have to do. */
export function Player({ output, visible, onLive }: { output: Size; visible: boolean; onLive(live: boolean): void }) {
  const targets = useTargets(), clips = useEditor((s) => s.clips), fit = useEditor((s) => s.out.fit);
  const [shown, setShown] = useState<Shown>({ slot: 0, clips: [null, null] });
  const first = useRef<HTMLVideoElement>(null), second = useRef<HTMLVideoElement>(null), music = useRef<HTMLAudioElement>(null);
  useEffect(() => startPlayer([first.current!, second.current!], music.current!, setShown, onLive), [onLive]);
  const video = (slot: Slot, ref: RefObject<HTMLVideoElement | null>) => {
    // The part as it is now, so that turning or cropping shows at once.
    const clip = clips.find((one) => one.key === shown.clips[slot]?.key) ?? shown.clips[slot], target = clip && targets.get(clip.target_id);
    return (
      <div className="edit-slot" key={slot} style={{ visibility: visible && slot === shown.slot && target ? "visible" : "hidden" }}>
        <Layer clip={clip} target={target ?? null} output={output} fit={fit}><video ref={ref} playsInline preload="auto" /></Layer>
      </div>
    );
  };
  return <div className="edit-player" aria-hidden>{video(0, first)}{video(1, second)}<audio ref={music} preload="auto" /></div>;
}

function startPlayer(videos: [HTMLVideoElement, HTMLVideoElement], music: HTMLAudioElement, setShown: (shown: Shown) => void, onLive: (live: boolean) => void) {
  const state = useEditor.getState, clips: Shown["clips"] = [null, null];
  let slot: Slot = 0, index = 0, run = 0, writing = false, musicFailure = false, rafId = 0; // `run` changes with every new start, which ends the old one
  const show = () => setShown({ slot, clips: [...clips] });
  const timing = () => state().clips.map((clip) => [clip.key, clip.start, clip.end, clip.speed].join()).join(";");
  const write = (time: number) => {
    writing = true;
    useEditor.setState({ time, selected: state().clips[index].key });
    writing = false;
    playMusic();
  };

  const playMusic = () => {
    const { time, out: { music: chosen } } = state();
    if (!chosen) { musicFailure = false; return music.pause(); }
    const { sound, loop } = chosen;
    if (music.dataset.id !== sound.id) { music.src = soundUrl(sound.id); music.dataset.id = sound.id; musicFailure = false; }
    music.loop = loop;
    loudness(music, chosen.volume);
    if (!loop && time >= sound.duration) return music.pause();
    if (!(sound.duration > 0) || !Number.isFinite(sound.duration)) return music.pause();
    const wanted = loop ? time % sound.duration : time;
    if (Math.abs(music.currentTime - wanted) > 0.25 && Math.abs(music.currentTime - wanted) < sound.duration - 0.25) music.currentTime = wanted;
    if (music.paused && !musicFailure) music.play().then(() => { musicFailure = false; }, (error: DOMException) => {
      if (error.name === "AbortError" || music.dataset.id !== sound.id || musicFailure) return;
      musicFailure = true;
      useStore.getState().toast("The soundtrack could not be played. Check the sound file and try again.", "error");
    });
  };
  const sound = () => {
    for (const which of [0, 1] as Slot[]) loudness(videos[which], which === slot && state().out.keepSound ? (clips[which]?.volume ?? 0) : 0);
  };

  /** Put a part into a video element and wait there on `frame`. */
  const cue = (which: Slot, clip: Clip, frame: number) => {
    const video = videos[which], target = targetMap().get(clip.target_id)!, time = frameTime(target, frame);
    clips[which] = clip;
    if (video.dataset.id !== clip.target_id) { video.src = fileUrl(clip.target_id); video.dataset.id = clip.target_id; }
    video.defaultPlaybackRate = video.playbackRate = clip.speed;
    if (Math.abs(video.currentTime - time) > 0.4 / target.fps) video.currentTime = time;
  };
  const cueNext = () => {
    const next = state().clips[index + 1];
    if (next && !unplayable.has(next.target_id)) cue(other(slot), next, next.start);
    show();
    sound();
  };
  const halt = () => {
    run++;
    cancelAnimationFrame(rafId);
    rafId = 0;
    musicFailure = false;
    for (const video of videos) video.pause();
    music.pause();
  };
  const begin = () => {
    const here = locate(state().clips, state().time, targetMap());
    if (here) start(here.index, here.frame);
  };
  const next = () => {
    if (index < state().clips.length - 1) return start(index + 1, state().clips[index + 1].start);
    halt();
    useEditor.setState({ playing: false, time: totalSeconds(state().clips, targetMap()) });
  };

  const start = (at: number, frame: number) => {
    const mine = ++run, clip = state().clips[at], target = clip && targetMap().get(clip.target_id);
    if (!clip || !target) return halt();
    index = at;
    // The other element may also have played this part before, and stand at the end of it.
    const waiting = other(slot), standby = videos[waiting], ready = clips[waiting]?.key === clip.key && standby.readyState >= 2 && !standby.seeking
      && Math.abs(standby.currentTime - frameTime(target, frame)) < 0.4 / target.fps;
    if (ready) slot = waiting;
    for (const video of videos) if (video !== videos[slot]) video.pause();
    if (unplayable.has(clip.target_id)) {
      videos[slot].pause();
      onLive(false);
      cueNext();
      const from = timeOf(state().clips, at, frame, targetMap()), began = performance.now();
      const tick = (now: number) => {
        if (mine !== run) return;
        const time = from + Math.max(0, now - began) / 1000;
        if (time >= startOf(state().clips, at + 1, targetMap())) return next();
        write(time);
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
      return;
    }
    cue(slot, clip, frame); // the picture that was there stays until the first frame is
    const video = videos[slot];
    const supportsVfc = typeof video.requestVideoFrameCallback === "function";
    const step = (mediaTime: number) => {
      if (mine !== run) return;
      const active = state().clips[at];
      if (!active) return;
      const seen = frameAt(targetMap().get(clip.target_id) ?? target, mediaTime), { end } = active;
      if (seen >= end) { next(); return; }
      if (seen >= frame) { // not the last frame from before a jump
        write(timeOf(state().clips, at, seen, targetMap()));
        onLive(true);
      }
      if (supportsVfc) video.requestVideoFrameCallback(watch);
      else rafId = requestAnimationFrame(poll);
    };
    const watch = (_: number, { mediaTime }: { mediaTime: number }) => step(mediaTime);
    const poll = () => {
      if (mine !== run) return;
      if (video.readyState >= 2) step(video.currentTime);
      else rafId = requestAnimationFrame(poll);
    };
    if (supportsVfc) video.requestVideoFrameCallback(watch);
    else rafId = requestAnimationFrame(poll);
    if (ready) write(timeOf(state().clips, at, frame, targetMap()));
    cueNext();
    video.play().catch((error: DOMException) => {
      if (mine !== run) return;
      if (error.name === "NotSupportedError") giveUp(slot);
      else if (error.name === "NotAllowedError") state().setPlaying(false); // the browser wants a click first
    });
  };
  const giveUp = (which: Slot) => {
    const id = videos[which].dataset.id;
    if (!id || unplayable.has(id)) return;
    unplayable.add(id);
    if (which === slot && state().playing) begin();
  };

  const events = new AbortController(), { signal } = events;
  for (const which of [0, 1] as Slot[]) {
    videos[which].addEventListener("ended", () => { if (which === slot && state().playing) next(); }, { signal }); // a file can end a little early
    videos[which].addEventListener("error", () => {
      const code = videos[which].error?.code;
      if (code === MediaError.MEDIA_ERR_DECODE || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) return giveUp(which);
      if (code === MediaError.MEDIA_ERR_NETWORK) {
        delete videos[which].dataset.id; // the connection broke, not the file: load it again next time
        if (which === slot) state().setPlaying(false);
      }
    }, { signal });
    videos[which].addEventListener("loadedmetadata", () => { if (!videos[which].videoWidth) giveUp(which); }, { signal }); // only its sound plays
  }
  // A hidden page gets no frames, so nobody would notice the end of a part.
  document.addEventListener("visibilitychange", () => { if (document.hidden) state().setPlaying(false); }, { signal });
  let known = timing();
  const stop = useEditor.subscribe((now, before) => {
    if (writing || (!now.playing && !before.playing)) return;
    if (!now.playing) return halt();
    const changed = now.clips !== before.clips && known !== timing();
    if (!before.playing || changed || now.time !== before.time) {
      known = timing();
      begin();
    } else if (now.clips !== before.clips || now.out !== before.out) { // another look or sound, which needs no new start
      for (const which of [0, 1] as Slot[]) clips[which] = now.clips.find((clip) => clip.key === clips[which]?.key) ?? null;
      show();
      sound();
      playMusic();
    }
  });
  return () => {
    events.abort();
    stop();
    halt();
    for (const element of [...videos, music]) { element.removeAttribute("src"); delete element.dataset.id; element.load(); }
  };
}

let audio: AudioContext | null = null;
const gains = new WeakMap<HTMLMediaElement, GainNode>();
/** 0 to 2. Elements only go up to 1, so more takes an amplifier. */
function loudness(element: HTMLMediaElement, volume: number) {
  let gain = gains.get(element);
  if (!gain && volume > 1) {
    audio ??= new AudioContext();
    gain = audio.createGain();
    audio.createMediaElementSource(element).connect(gain).connect(audio.destination);
    gains.set(element, gain);
  }
  if (gain) {
    gain.gain.value = volume;
    if (audio?.state === "suspended") audio.resume().catch(() => {});
  }
  element.volume = gain ? 1 : volume;
  element.muted = volume === 0;
}
