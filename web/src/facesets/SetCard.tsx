import type { CSSProperties, PointerEvent } from "react";
import type { Faceset } from "../api/types";
import { useStore } from "../store";
import { QualityBadge } from "./Check";
import { ago, pictureCount } from "./helpers";

/** A set as a pile of photos: the cover in front, up to three more fanned out behind it, with its tools beside it. */
export function SetCard({ set, open, inStudio, selected, busy = false, onOpen, onToggle, onFavourite, onUse }: {
  set: Faceset; open: boolean; inStudio: boolean; selected: boolean; busy?: boolean;
  onOpen(): void; onToggle(shift: boolean): void; onFavourite(): void; onUse(): void;
}) {
  const cover = set.pictures[0];
  // The card turns towards the pointer. Plain style variables, no re-render.
  const tiltTo = (event: PointerEvent<HTMLButtonElement>) => {
    if (useStore.getState().calm) return;
    const box = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height;
    event.currentTarget.style.setProperty("--rx", `${(0.5 - y) * 16}deg`);
    event.currentTarget.style.setProperty("--ry", `${(x - 0.5) * 16}deg`);
  };
  const untilt = (event: PointerEvent<HTMLButtonElement>) => {
    event.currentTarget.style.setProperty("--rx", "0deg");
    event.currentTarget.style.setProperty("--ry", "0deg");
  };
  return (
    <div className="fs-set" data-selected={selected} data-current={open}>
      <input type="checkbox" className="fs-check" checked={selected} aria-label={`Select ${set.name}`}
        onChange={(event) => onToggle((event.nativeEvent as MouseEvent).shiftKey === true)} />
      <button type="button" className="fs-set-open" aria-current={open ? "true" : undefined} onClick={onOpen}
        onPointerMove={tiltTo} onPointerLeave={untilt}>
        <span className="fs-pile" aria-hidden>
          {set.pictures.slice(1, 4).map((picture, index) => (
            <img key={picture.id} className="fs-pile-back" src={`${picture.url}?width=160`} alt="" loading="lazy"
              style={{ "--i": index + 1 } as CSSProperties} />
          ))}
          {cover ? <img className="fs-pile-cover" src={`${cover.url}?width=240`} alt="" loading="lazy" /> : <span className="fs-pile-empty" />}
        </span>
        <span className="fs-set-text">
          <strong>{set.name}</strong>
          <small>{pictureCount(set.pictures.length)} · Changed {ago(set.updated)}</small>
          <span className="fs-set-marks">
            {set.quality && <QualityBadge quality={set.quality} />}
            {set.tags.map((tag) => <span key={tag} className="fs-tag-mini">{tag}</span>)}
          </span>
        </span>
      </button>
      <div className="fs-set-tools">
        <button type="button" className="fs-star" aria-pressed={set.favourite} disabled={busy} title={set.favourite ? "Favourite" : "Make favourite"}
          aria-label={`${set.favourite ? "Remove" : "Add"} ${set.name} ${set.favourite ? "from" : "to"} favourites`} onClick={onFavourite}>
          <span aria-hidden>{set.favourite ? "⭐" : "☆"}</span>
        </button>
        {inStudio ? <span className="fs-pill">In the studio</span> : (
          <button type="button" className="fs-use" aria-label={`Use ${set.name} in the studio`} onClick={onUse} disabled={set.pictures.length === 0}>
            <span aria-hidden>🎭</span> Use
          </button>
        )}
      </div>
    </div>
  );
}
