import type { Paint, TargetFace } from "../api/types";
import type { useStore } from "../store";

type State = ReturnType<typeof useStore.getState>;
// One empty list for everyone: a new one in every selector call would render forever.
export const NO_FACES: TargetFace[] = [], NO_PAINT: Paint[] = [];

/** The faces of the frame on the stage, null while they are not known. */
export const paintableFaces = (s: State) => (s.paintFaces?.key === `${s.targetId}:${s.frame}` && s.paintFaces.state === "ready" ? s.paintFaces.faces : null);

/** Whose masks the paint tools show. */
export function activePerson(s: State): string | null {
  const met = (s.targetId && s.paintPeople[s.targetId]) || NO_FACES, paint = (s.targetId && s.paint[s.targetId]) || NO_PAINT;
  if (met.some((face) => face.person === s.paintPerson) || paint.some((item) => item.person === s.paintPerson)) return s.paintPerson;
  return paint[0]?.person ?? met[0]?.person ?? null;
}
