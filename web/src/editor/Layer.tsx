import type { CSSProperties, ReactNode } from "react";
import type { Target } from "../api/types";
import { cropBox, fitBox, turnedSize, type Clip, type Output, type Size } from "./model";

const share = (part: number, whole: number) => `${(part / whole) * 100}%`;

/** Shows a picture or video turned, mirrored, cropped and fitted, just as the server makes it. The parent has the shape of `output`. */
export function Layer({ clip, target, output, fit, children }: {
  clip: Clip | null; target: Target | null; output: Size; fit: Output["fit"]; children: ReactNode;
}) {
  let box: CSSProperties = {}, picture: CSSProperties = {}, media: CSSProperties = {};
  if (clip && target) {
    const place = fitBox(clip, target, output, fit), crop = cropBox(clip, target), turned = turnedSize(clip, target);
    box = { left: share(place.x, output.width), top: share(place.y, output.height), width: share(place.width, output.width), height: share(place.height, output.height) };
    picture = {
      left: share(-crop.x, crop.width), top: share(-crop.y, crop.height), width: share(turned.width, crop.width), height: share(turned.height, crop.height),
      transform: `scale(${clip.mirror ? -1 : 1}, ${clip.flip ? -1 : 1})`,
    };
    media = { width: share(target.width, turned.width), height: share(target.height, turned.height), transform: `translate(-50%, -50%) rotate(${clip.turn}deg)` };
  }
  return <div className="edit-layer" style={box}><div style={picture}><div className="edit-media" style={media}>{children}</div></div></div>;
}
