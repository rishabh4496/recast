/** The longest name the server takes for a face set. The server counts characters, so this cuts by characters too:
 * cutting by UTF-16 units could split an emoji in two, and the server could not read that name. */
export const SET_NAME_MAX = 60;

/** A name for a new face set: trimmed, at most SET_NAME_MAX characters, and `fallback` when nothing is left. */
export function setNameFrom(text: string, fallback = "New face set"): string {
  return Array.from(text.trim()).slice(0, SET_NAME_MAX).join("").trim() || fallback;
}
