// Paint is kept in the units of the face square: 0,0 is its top left and 1,1 its bottom right
// corner. That way it follows the face through a video. See app/roop/paint.py for the other side.
import type { Paint, PaintKey, Stroke, TargetFace } from "../api/types";

export type Point = [number, number];
type Affine = TargetFace["to_face"];

// The server takes no more than this.
export const MAX_STROKES = 500; // per mask
export const MAX_KEYS = 500; // masks per person
const MAX_POINTS = 2000;
export const MIN_STROKE_SIZE = 0.01;
export const MAX_STROKE_SIZE = 0.5;
// Far outside the square nothing shows, and the server takes no larger numbers.
const tidy = (value: number) => Math.round(Math.min(4, Math.max(-4, value)) * 10000) / 10000;

/** Validate untrusted saved/imported stroke coordinates before SVG rendering. */
export function validStrokePoints(points: unknown): points is Point[] {
  return Array.isArray(points) && points.length > 0 && points.length <= MAX_POINTS &&
    Array.from(points).every((point) => Array.isArray(point) && point.length === 2 &&
      typeof point[0] === "number" && Number.isFinite(point[0]) &&
      typeof point[1] === "number" && Number.isFinite(point[1]) &&
      point[0] >= -4 && point[0] <= 4 && point[1] >= -4 && point[1] <= 4);
}

/** Persisted brush sizes must stay within the range exposed by the editor. */
export function validStrokeSize(size: unknown): size is number {
  return typeof size === "number" && Number.isFinite(size) && size >= MIN_STROKE_SIZE && size <= MAX_STROKE_SIZE;
}

/** Picture pixels to face units. */
export const toFace = ([a, b, c, d, e, f]: Affine, [x, y]: Point): Point => [a * x + b * y + c, d * x + e * y + f];

/** The way back, in the order an SVG `matrix()` wants. */
export function fromFace([a, b, c, d, e, f]: Affine): Affine {
  const det = a * e - b * d || 1e-9;
  return [e / det, -d / det, -b / det, a / det, (b * f - c * e) / det, (c * d - a * f) / det];
}

/** Picture pixels per face unit. */
export const faceScale = ([a, b, , d, e]: Affine) => 1 / Math.sqrt(Math.abs(a * e - b * d) || 1e-9);

/** The corners of the face square in the picture. */
export function faceSquare({ to_face }: TargetFace): Point[] {
  const [a, b, c, d, e, f] = fromFace(to_face);
  return [[0, 0], [1, 0], [1, 1], [0, 1]].map(([u, v]) => [a * u + c * v + e, b * u + d * v + f]);
}

/** Whose face is meant by a spot in the picture. Where faces overlap, `preferred` wins, then the closest centre. */
export function faceAt(faces: TargetFace[], pixel: Point, preferred: string | null): TargetFace | null {
  const near = faces.map((face) => {
    const [u, v] = toFace(face.to_face, pixel);
    const outside = Math.max(0, -u, u - 1, -v, v - 1);
    return { face, outside, rank: outside > 0 ? 10 + outside : face.person === preferred ? -1 : Math.hypot(u - 0.5, v - 0.5) };
  }).filter((item) => item.outside < 0.2);
  return near.sort((one, two) => one.rank - two.rank)[0]?.face ?? null;
}

/** Drop points that are too close together to matter. */
export function thin(points: Point[], distance = 0.003): Point[] {
  const kept = points.slice(0, 1);
  for (const point of points) {
    const last = kept[kept.length - 1];
    if (Math.hypot(point[0] - last[0], point[1] - last[1]) >= distance) kept.push(point);
  }
  const step = Math.max(1, (kept.length - 1) / (MAX_POINTS - 1));
  return Array.from({ length: Math.min(kept.length, MAX_POINTS) }, (_, index) => kept[Math.round(index * step)])
    .map(([u, v]) => [tidy(u), tidy(v)]);
}

/** An SVG path; a single dab of the brush is a line of no length, which round caps turn into a dot. */
export const strokePath = (points: Point[]) => `M${points.map((point) => point.join(" ")).join("L")}${points.length === 1 ? "h0" : ""}`;

/** The mask in force at a frame: the last one that has started. */
export function keyAt(keys: PaintKey[], frame: number): PaintKey | null {
  return keys.reduce<PaintKey | null>((found, key) => (key.frame <= frame && (!found || key.frame > found.frame) ? key : found), null);
}

export const isPainted = (paint: Paint[] | undefined) => Boolean(paint?.some((item) => item.keys.some((key) => key.strokes.length)));

/** What the server has to know: people with paint on them. */
export const usefulPaint = (paint: Paint[] = []) => paint.filter((item) => isPainted([item]));

const withKeys = (paint: Paint[], person: string, keys: PaintKey[]): Paint[] => {
  const item = { person, keys: keys.sort((a, b) => a.frame - b.frame) };
  return paint.some((other) => other.person === person) ? paint.map((other) => (other.person === person ? item : other)) : [...paint, item];
};
export const keysOf = (paint: Paint[], person: string) => paint.find((item) => item.person === person)?.keys ?? [];

/** Change the strokes of the mask in force. The first mask of a person covers the file from its start. */
export function editStrokes(paint: Paint[], person: string, frame: number, edit: (strokes: Stroke[]) => Stroke[]): Paint[] {
  const keys = keysOf(paint, person), key = keyAt(keys, frame) ?? { frame: 0, strokes: [] };
  return withKeys(paint, person, [...keys.filter((other) => other !== key), { ...key, strokes: edit(key.strokes) }]);
}

/** Start a new mask at this frame, with the paint so far. */
export function splitKey(paint: Paint[], person: string, frame: number): Paint[] {
  const keys = keysOf(paint, person);
  if (keys.some((key) => key.frame === frame)) return paint;
  return withKeys(paint, person, [...keys, { frame, strokes: keyAt(keys, frame)?.strokes ?? [] }]);
}

/** Without a mask, the one before it lasts longer. */
export function removeKey(paint: Paint[], person: string, frame: number): Paint[] {
  const keys = keysOf(paint, person).filter((key) => key.frame !== frame);
  return keys.length ? withKeys(paint, person, keys) : paint.filter((item) => item.person !== person);
}
