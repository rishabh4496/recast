import type { CSSProperties } from "react";
import type { Faceset, FacesetCheck, PictureCheck } from "../api/types";

type View = keyof FacesetCheck["views"];
const VIEWS: View[] = ["front", "left", "right", "up", "down"];
const VIEW_NAME: Record<View, string> = { front: "Front", left: "Left", right: "Right", up: "Up", down: "Down" };
const VIEW_EMOJI: Record<View, string> = { front: "🙂", left: "⬅️", right: "➡️", up: "⬆️", down: "⬇️" };
const GRADE_WORD: Record<PictureCheck["grade"], string> = { good: "Good", ok: "OK", poor: "Weak" };
const GRADE_EMOJI: Record<PictureCheck["grade"], string> = { good: "✨", ok: "👌", poor: "⚠️" };
const QUALITY_WORD = { good: "Good", ok: "OK", poor: "Poor" } as const;

/** The grade and the notes in words: for the tooltip and the screen reader. */
export const gradeText = (picture: PictureCheck) =>
  `${GRADE_WORD[picture.grade]}: ${picture.notes.length ? picture.notes.join(", ") : "looks fine"}`;

/** The grade of one picture, on the picture. */
export function GradeBadge({ picture }: { picture: PictureCheck }) {
  const text = gradeText(picture);
  return (
    <span className="fs-grade" data-grade={picture.grade} title={text}>
      <span aria-hidden>{GRADE_EMOJI[picture.grade]}</span>
      <span aria-hidden>{GRADE_WORD[picture.grade]}</span>
      <span className="fs-sr">{text}</span>
    </span>
  );
}

/** The last picture check of a set, in words and a number. Not checked yet says so. */
export function QualityBadge({ quality }: { quality: Faceset["quality"] }) {
  if (!quality) return <span className="fs-quality" data-grade="none">Not checked yet</span>;
  return (
    <span className="fs-quality" data-grade={quality.grade}>
      <span aria-hidden>{GRADE_EMOJI[quality.grade]}</span> {QUALITY_WORD[quality.grade]} · {quality.score}
      <span className="fs-sr"> picture check, {quality.score} out of 100</span>
    </span>
  );
}

/** The five views as a small map: the views nobody has yet are marked missing. */
export function ViewMap({ views }: { views: FacesetCheck["views"] }) {
  return (
    <ul className="fs-views" aria-label="Pictures by the way the face looks">
      {VIEWS.map((view) => (
        <li key={view} className="fs-view" data-view={view} data-missing={views[view] === 0}>
          <span className="fs-view-emoji" aria-hidden>{VIEW_EMOJI[view]}</span>
          <strong>{VIEW_NAME[view]}</strong>
          <span className="fs-view-count">
            {views[view] === 0 ? "Missing" : views[view] === 1 ? "1 picture" : `${views[view]} pictures`}
          </span>
        </li>
      ))}
    </ul>
  );
}

const scoreWords = (score: number) =>
  score >= 80 ? "a great set" : score >= 60 ? "a good set" : score >= 40 ? "getting there" : "needs more pictures";

/** The score, the views and the advice, most useful first. */
export function CheckSummary({ check }: { check: FacesetCheck }) {
  return (
    <div className="fs-check-summary">
      <p className="fs-score">
        <strong>{check.score}</strong> out of 100, {scoreWords(check.score)}
      </p>
      <div className="fs-score-bar" role="progressbar" aria-label="Score of this face set" aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={check.score} aria-valuetext={`${check.score} out of 100`}>
        <span style={{ "--fill": check.score / 100 } as CSSProperties} />
      </div>
      <ViewMap views={check.views} />
      <ul className="fs-advice">
        {check.advice.map((line, index) => <li key={index}>{line}</li>)}
      </ul>
    </div>
  );
}

const sharpWords = (value: number) => (value >= 0.45 ? "Sharp" : value >= 0.15 ? "A bit soft" : "Blurry");
const lightWords = (value: number) => (value >= 0.55 ? "Good light" : value >= 0.3 ? "Light could be better" : "Poor light");
const sizeWords = (value: number) => (value >= 0.85 ? "Large enough" : value >= 0.4 ? "A bit small" : "Too small");
// The server knows that a side view may look less alike, so its notes decide.
const likeWords = ({ notes }: PictureCheck) =>
  notes.includes("May be another person") ? "May be another person" : notes.includes("Looks a bit different") ? "Looks a bit different" : "Looks like the rest of the set";

const TURNED = { left: "Turned to the left side of the picture", right: "Turned to the right side of the picture", up: "Looking up", down: "Looking down" };

function lookWords(picture: PictureCheck) {
  if (picture.view === "unknown") return "No face found";
  if (picture.view === "front") return "Looking straight at the camera";
  const degrees = picture.view === "left" || picture.view === "right" ? Math.abs(picture.yaw) : Math.abs(picture.pitch);
  return `${TURNED[picture.view]}, ${degrees >= 40 ? "a lot" : "a little"}`;
}

/** One picture in plain words. `number` is its place in the set; `copyOf` the place of the picture it copies. */
export function PictureDetails({ picture, number, copyOf }: { picture: PictureCheck; number: number; copyOf: number | null }) {
  const notes = picture.notes.length ? picture.notes.join(", ") : "None";
  return (
    <div className="fs-picture-details">
      <h4>Picture {number}: {GRADE_WORD[picture.grade]}</h4>
      <dl className="fs-facts">
        {picture.view !== "unknown" && (
          <>
            <dt>Sharpness</dt><dd>{sharpWords(picture.sharpness)}</dd>
            <dt>Light</dt><dd>{lightWords(picture.light)}</dd>
            <dt>Face size</dt><dd>{sizeWords(picture.size)}</dd>
          </>
        )}
        <dt>Look</dt><dd>{lookWords(picture)}</dd>
        {picture.view !== "unknown" && (
          <>
            <dt>Head</dt><dd>{Math.abs(picture.roll) >= 20 ? "Tilted to one side" : "Straight"}</dd>
            <dt>Like the set</dt><dd>{likeWords(picture)}</dd>
            <dt>Counts for</dt><dd>{picture.share > 0 && picture.share < 0.01 ? "Less than 1%" : `${Math.round(picture.share * 100)}%`} of the new face</dd>
          </>
        )}
        {copyOf !== null && (<><dt>Copy</dt><dd>Same as picture {copyOf}</dd></>)}
        <dt>Notes</dt><dd>{notes}</dd>
      </dl>
    </div>
  );
}
