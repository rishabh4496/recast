import { useEffect, useMemo, useState, type JSX } from "react";
import { useStore } from "../store";
import { pruneTargetThumbs, useThumb } from "./thumbs";
import { buildFilmstripLayout, clamp, type TimelineView } from "./view";

// Only two sizes, so that dragging the timeline taller does not load every size in between.
const thumbWidth = (film: number) => (film > 80 ? 400 : 160);

export type FilmstripProps = {
  targetId: string;
  aspect: number;
  view: TimelineView;
};

type TileProps = {
  targetId: string;
  frame: number;
  thumbWidth: number;
  priority: number;
  width: number;
  transform: string;
};

function StripTile({ targetId, frame, thumbWidth, priority, width, transform }: TileProps): JSX.Element {
  const { url, loading } = useThumb(targetId, frame, { width: thumbWidth, priority });
  const [readyUrl, setReadyUrl] = useState<string | null>(null);
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);
  const failed = !loading && url === null;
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
  const width = thumbWidth(film);
  const desiredTileWidth = clamp(Math.round(film * clamp(aspect || 16 / 9, 0.75, 2.2)), 68, film * 2.4);
  const layout = useMemo(() => buildFilmstripLayout(view, desiredTileWidth), [view, desiredTileWidth]);
  useEffect(() => {
    pruneTargetThumbs(targetId, new Set(layout.slots.map((slot) => slot.frame)));
  }, [targetId, layout]);
  const halfW = Math.max(1, view.width * 0.5);
  const viewCenter = view.start + view.span * 0.5;
  const playhead = useStore.getState().frame;
  const playheadVisible = playhead >= view.start && playhead <= view.start + view.span;
  const span = Math.max(1, view.span);

  return (
    <div className="tl-strip" aria-hidden="true">
      <div className="tl-strip-curve">
        {layout.slots.map((slot) => {
          const centerX = slot.x + slot.width * 0.5;
          const norm = clamp((centerX - halfW) / halfW, -1, 1);
          const transform = calm
            ? `translate3d(${slot.x.toFixed(1)}px, 0, 0)`
            : `translate3d(${slot.x.toFixed(1)}px, 0, ${(-norm * norm * 22).toFixed(1)}px) rotateY(${(-norm * 12).toFixed(2)}deg)`;
          const centerDist = Math.abs(slot.frame - viewCenter);
          const priority = playheadVisible ? Math.abs(slot.frame - playhead) + centerDist / span : centerDist;

          return (
            <StripTile
              key={`${targetId}:${layout.framesPerTile}:${slot.slot}`}
              targetId={targetId}
              frame={slot.frame}
              thumbWidth={width}
              priority={priority}
              width={slot.width}
              transform={transform}
            />
          );
        })}
      </div>
    </div>
  );
}
