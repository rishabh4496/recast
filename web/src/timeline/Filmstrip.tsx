import { useEffect, useMemo, useRef, useState, type JSX } from "react";
import { useStore } from "../store";
import { getCachedThumb, pruneTargetThumbs, requestThumb } from "./thumbs";
import { buildFilmstripLayout, clamp, type TimelineView } from "./view";

// Only two sizes, so that dragging the timeline taller does not load every size in between.
const thumbWidth = (film: number) => (film > 80 ? 400 : 160);

export type FilmstripProps = {
  targetId: string;
  aspect: number;
  view: TimelineView;
};

type TileProps = {
  url: string | null;
  failed: boolean;
  width: number;
  transform: string;
};

function StripTile({ url, failed, width, transform }: TileProps): JSX.Element {
  const [readyUrl, setReadyUrl] = useState<string | null>(null);
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);

  const isBroken = failed || (url !== null && brokenUrl === url);
  const isReady = url !== null && readyUrl === url && !isBroken;

  return (
    <div className="tl-strip-tile" style={{ left: 0, width: `${width.toFixed(1)}px`, transform }}>
      {!isReady && !isBroken && <div className="tl-strip-shimmer" />}
      {isBroken && <div className="tl-strip-fallback" />}
      {url !== null && !isBroken && (
        <img
          ref={(el) => {
            if (el?.complete && el.naturalWidth > 0 && readyUrl !== url) setReadyUrl(url);
          }}
          className={isReady ? "tl-strip-img is-ready" : "tl-strip-img"}
          src={url}
          alt=""
          draggable={false}
          decoding="async"
          onLoad={() => setReadyUrl(url)}
          onError={() => setBrokenUrl(url)}
        />
      )}
    </div>
  );
}

export function Filmstrip({ targetId, aspect, view }: FilmstripProps): JSX.Element {
  const calm = useStore((s) => s.calm);
  const film = useStore((s) => s.layout.film);
  const THUMB_WIDTH = thumbWidth(film);
  const [, setVersion] = useState(0);
  const [failedState, setFailedState] = useState<{ targetId: string; frames: Record<number, true> }>({
    targetId,
    frames: {},
  });

  const viewRef = useRef(view);
  viewRef.current = view;
  const activeSubsRef = useRef(new Map<string, () => void>());
  const mountedRef = useRef(true);

  const desiredTileWidth = clamp(Math.round(film * clamp(aspect || 16 / 9, 0.75, 2.2)), 68, film * 2.4);
  const layout = useMemo(() => buildFilmstripLayout(view, desiredTileWidth), [view, desiredTileWidth]);
  const slotFramesKey = useMemo(() => layout.slots.map((slot) => slot.frame).join(","), [layout.slots]);

  useEffect(() => {
    const currentView = viewRef.current;
    const keepFrames = new Set<number>();
    if (slotFramesKey) {
      for (const part of slotFramesKey.split(",")) keepFrames.add(Number(part));
    }

    const prefix = `${targetId}:${THUMB_WIDTH}:`;
    const activeSubs = activeSubsRef.current;
    for (const [subKey, unsub] of [...activeSubs.entries()]) {
      if (!subKey.startsWith(prefix) || !keepFrames.has(Number(subKey.slice(prefix.length)))) {
        unsub();
        activeSubs.delete(subKey);
      }
    }

    pruneTargetThumbs(targetId, keepFrames);

    const playhead = useStore.getState().frame;
    const viewCenter = currentView.start + currentView.span * 0.5;
    const playheadVisible = playhead >= currentView.start && playhead <= currentView.start + currentView.span;
    const span = Math.max(1, currentView.span);

    for (const frame of keepFrames) {
      if (getCachedThumb(targetId, frame, THUMB_WIDTH)) continue;
      const subKey = `${prefix}${frame}`;
      if (activeSubs.has(subKey)) continue;

      const centerDist = Math.abs(frame - viewCenter);
      const priority = playheadVisible
        ? Math.abs(frame - playhead) + centerDist / span
        : centerDist;

      const unsub = requestThumb(targetId, frame, {
        width: THUMB_WIDTH,
        priority,
        onLoad: (url) => {
          activeSubs.delete(subKey);
          if (!mountedRef.current) return;
          if (url !== null) {
            setFailedState((prev) => {
              if (prev.targetId !== targetId || !prev.frames[frame]) return prev;
              const next = { ...prev.frames };
              delete next[frame];
              return { targetId, frames: next };
            });
            setVersion((v) => v + 1);
          } else {
            setFailedState((prev) => {
              const base = prev.targetId === targetId ? prev.frames : {};
              if (base[frame]) return prev;
              return { targetId, frames: { ...base, [frame]: true } };
            });
          }
        },
      });
      activeSubs.set(subKey, unsub);
    }
  }, [targetId, slotFramesKey, THUMB_WIDTH]);

  useEffect(() => {
    mountedRef.current = true;
    const activeSubs = activeSubsRef.current;
    return () => {
      mountedRef.current = false;
      for (const unsub of activeSubs.values()) unsub();
      activeSubs.clear();
    };
  }, []);

  const halfW = Math.max(1, view.width * 0.5);
  const failedFrames = failedState.targetId === targetId ? failedState.frames : {};

  return (
    <div className="tl-strip" aria-hidden="true">
      <div className="tl-strip-curve">
        {layout.slots.map((slot) => {
          const centerX = slot.x + slot.width * 0.5;
          const norm = clamp((centerX - halfW) / halfW, -1, 1);
          const transform = calm
            ? `translate3d(${slot.x.toFixed(1)}px, 0, 0)`
            : `translate3d(${slot.x.toFixed(1)}px, 0, ${(-norm * norm * 22).toFixed(1)}px) rotateY(${(-norm * 12).toFixed(2)}deg)`;
          const url = getCachedThumb(targetId, slot.frame, THUMB_WIDTH);

          return (
            <StripTile
              key={`${targetId}:${layout.framesPerTile}:${slot.slot}`}
              url={url}
              failed={Boolean(failedFrames[slot.frame])}
              width={slot.width}
              transform={transform}
            />
          );
        })}
      </div>
    </div>
  );
}
