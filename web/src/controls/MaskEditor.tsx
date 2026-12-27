import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from "react";
import type { SwapOptions } from "../api/types";
import { useStore } from "../store";
import { Slider } from "../ui/ui";

const VIEW_W = 280;
const VIEW_H = 240;
const STEP = 0.05;
const BIG_STEP = 0.25;

// Geometry of the drawn face and mouth inside the 280x240 viewBox.
const FACE = { cx: 140, cy: 122, rx: 52, ry: 64, up: 20, down: 18, side: 20 };
const MOUTH = { cx: 140, cy: 128, halfW: 58, up: 20, down: 26, gap: 8 };
const HEAD_PATH = "M140 28 C190 28 220 66 220 116 C220 164 194 206 140 220 C86 206 60 164 60 116 C60 66 90 28 140 28 Z";

const roundScale = (value: number) => Math.round(Math.min(2, Math.max(0, value)) * 100) / 100;
const fmt = (value: number) => Math.round(value * 10) / 10;
const percent = (value: number) => `${Math.round(value * 100)}%`;

type EdgeHandle = {
  key: string;
  label: string;
  value: number;
  x: number;
  y: number;
  orientation: "horizontal" | "vertical";
  pointToValue: (x: number, y: number) => number;
  onChange: (value: number) => void;
};

type HandleProps = Omit<EdgeHandle, "key"> & { svgRef: RefObject<SVGSVGElement | null> };

/** One draggable edge of the mask: pointer drag, arrow keys, and a visible value. */
function Handle({ label, value, x, y, orientation, svgRef, pointToValue, onChange }: HandleProps) {
  const draggingRef = useRef(false);
  const [dragging, setDragging] = useState(false);
  const [focused, setFocused] = useState(false);

  const updateFromPointer = (clientX: number, clientY: number) => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0 || rect.height === 0) return;
    const px = ((clientX - rect.left) / rect.width) * VIEW_W;
    const py = ((clientY - rect.top) / rect.height) * VIEW_H;
    onChange(roundScale(pointToValue(px, py)));
  };

  const endDrag = (event: PointerEvent<HTMLButtonElement>) => {
    if (!draggingRef.current) return;
    draggingRef.current = false;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    let next: number;
    switch (event.key) {
      case "ArrowUp":
      case "ArrowRight":
        next = value + STEP;
        break;
      case "ArrowDown":
      case "ArrowLeft":
        next = value - STEP;
        break;
      case "PageUp":
        next = value + BIG_STEP;
        break;
      case "PageDown":
        next = value - BIG_STEP;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = 2;
        break;
      default:
        return;
    }
    event.preventDefault();
    onChange(roundScale(next));
  };

  return (
    <button
      type="button"
      role="slider"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={2}
      aria-valuenow={value}
      aria-valuetext={value.toFixed(2)}
      aria-orientation={orientation}
      tabIndex={0}
      className={`ctl-me-handle${dragging || focused ? " ctl-me-handle-active" : ""}`}
      style={{
        left: `${(x / VIEW_W) * 100}%`,
        top: `${(y / VIEW_H) * 100}%`,
        translate: "-50% -50%",
        touchAction: "none",
      }}
      onPointerDown={(event) => {
        if (event.pointerType === "mouse" && event.button !== 0) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        draggingRef.current = true;
        setDragging(true);
      }}
      onPointerMove={(event) => {
        if (!draggingRef.current) return;
        updateFromPointer(event.clientX, event.clientY);
      }}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onLostPointerCapture={() => {
        draggingRef.current = false;
        setDragging(false);
      }}
      onFocus={() => setFocused(true)}
      onBlur={() => setFocused(false)}
      onKeyDown={onKeyDown}
    >
      <span className="ctl-me-value">{value.toFixed(2)}</span>
    </button>
  );
}

type Tab = "face" | "mouth";

export function MaskEditor({ options }: { options: SwapOptions }) {
  const setOption = useStore((s) => s.setOption);
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const svgRef = useRef<SVGSVGElement>(null);
  const tabRefs = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({});
  const [chosenTab, setChosenTab] = useState<Tab>("face");

  // If the mouth restore toggle turns off, the mouth tab disappears; stay on face.
  useEffect(() => {
    if (!options.restore_mouth) setChosenTab((current) => (current === "mouth" ? "face" : current));
  }, [options.restore_mouth]);

  const tab: Tab = chosenTab === "mouth" && options.restore_mouth ? "mouth" : "face";
  const tabs: { id: Tab; label: string }[] = [{ id: "face", label: "Face edge" }];
  if (options.restore_mouth) tabs.push({ id: "mouth", label: "Mouth" });
  const panelId = `${uid}-panel`;
  const tabId = (id: Tab) => `${uid}-tab-${id}`;

  const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, current: Tab) => {
    const index = tabs.findIndex((item) => item.id === current);
    let next: Tab | null = null;
    if (event.key === "ArrowRight") next = tabs[(index + 1) % tabs.length].id;
    else if (event.key === "ArrowLeft") next = tabs[(index + tabs.length - 1) % tabs.length].id;
    else if (event.key === "Home") next = tabs[0].id;
    else if (event.key === "End") next = tabs[tabs.length - 1].id;
    if (!next) return;
    event.preventDefault();
    setChosenTab(next);
    tabRefs.current[next]?.focus();
  };

  // Face edge tab.
  const { cx, cy, rx, ry, up, down, side } = FACE;
  const topY = cy - ry - options.mask_top * up;
  const bottomY = cy + ry + options.mask_bottom * down;
  const leftX = cx - rx - options.mask_left * side;
  const rightX = cx + rx + options.mask_right * side;
  const k = 0.58;
  const rxL = cx - leftX;
  const rxR = rightX - cx;
  const ryT = cy - topY;
  const ryB = bottomY - cy;
  const facePath = [
    `M ${fmt(cx)} ${fmt(topY)}`,
    `C ${fmt(cx + k * rxR)} ${fmt(topY)}, ${fmt(rightX)} ${fmt(cy - k * ryT)}, ${fmt(rightX)} ${fmt(cy)}`,
    `C ${fmt(rightX)} ${fmt(cy + k * ryB)}, ${fmt(cx + k * rxR)} ${fmt(bottomY)}, ${fmt(cx)} ${fmt(bottomY)}`,
    `C ${fmt(cx - k * rxL)} ${fmt(bottomY)}, ${fmt(leftX)} ${fmt(cy + k * ryB)}, ${fmt(leftX)} ${fmt(cy)}`,
    `C ${fmt(leftX)} ${fmt(cy - k * ryT)}, ${fmt(cx - k * rxL)} ${fmt(topY)}, ${fmt(cx)} ${fmt(topY)}`,
    "Z",
  ].join(" ");
  const faceHandles: EdgeHandle[] = [
    {
      key: "mask_top", label: "Top edge", value: options.mask_top, x: cx, y: topY, orientation: "vertical",
      pointToValue: (_, y) => (cy - ry - y) / up, onChange: (value) => setOption("mask_top", value),
    },
    {
      key: "mask_bottom", label: "Bottom edge", value: options.mask_bottom, x: cx, y: bottomY, orientation: "vertical",
      pointToValue: (_, y) => (y - (cy + ry)) / down, onChange: (value) => setOption("mask_bottom", value),
    },
    {
      key: "mask_left", label: "Left edge", value: options.mask_left, x: leftX, y: cy, orientation: "horizontal",
      pointToValue: (x) => (cx - rx - x) / side, onChange: (value) => setOption("mask_left", value),
    },
    {
      key: "mask_right", label: "Right edge", value: options.mask_right, x: rightX, y: cy, orientation: "horizontal",
      pointToValue: (x) => (x - (cx + rx)) / side, onChange: (value) => setOption("mask_right", value),
    },
  ];
  const faceBlur = (options.face_edge_blend / 200) * 9;

  // Mouth tab.
  const mx = MOUTH.cx;
  const my = MOUTH.cy;
  const gap = MOUTH.gap;
  const mouthLeft = MOUTH.halfW * options.mouth_left;
  const mouthRight = MOUTH.halfW * options.mouth_right;
  const mouthUp = MOUTH.up * options.mouth_top;
  const mouthDown = MOUTH.down * options.mouth_bottom;
  const lipPath = [
    `M ${fmt(mx - mouthLeft)} ${fmt(my)}`,
    `C ${fmt(mx - mouthLeft * 0.66)} ${fmt(my - mouthUp * 1.25)}, ${fmt(mx - mouthLeft * 0.24)} ${fmt(my - mouthUp * 1.25)}, ${fmt(mx)} ${fmt(my - mouthUp * 0.7)}`,
    `C ${fmt(mx + mouthRight * 0.24)} ${fmt(my - mouthUp * 1.25)}, ${fmt(mx + mouthRight * 0.66)} ${fmt(my - mouthUp * 1.25)}, ${fmt(mx + mouthRight)} ${fmt(my)}`,
    `C ${fmt(mx + mouthRight * 0.62)} ${fmt(my + mouthDown * 1.1)}, ${fmt(mx + mouthRight * 0.22)} ${fmt(my + mouthDown * 1.12)}, ${fmt(mx)} ${fmt(my + mouthDown)}`,
    `C ${fmt(mx - mouthLeft * 0.22)} ${fmt(my + mouthDown * 1.12)}, ${fmt(mx - mouthLeft * 0.62)} ${fmt(my + mouthDown * 1.1)}, ${fmt(mx - mouthLeft)} ${fmt(my)}`,
    "Z",
  ].join(" ");
  const openingPath = [
    `M ${fmt(mx - mouthLeft * 0.72)} ${fmt(my)}`,
    `C ${fmt(mx - mouthLeft * 0.42)} ${fmt(my - mouthUp * 0.62)}, ${fmt(mx + mouthRight * 0.42)} ${fmt(my - mouthUp * 0.62)}, ${fmt(mx + mouthRight * 0.72)} ${fmt(my)}`,
    `C ${fmt(mx + mouthRight * 0.42)} ${fmt(my + mouthDown * 0.62)}, ${fmt(mx - mouthLeft * 0.42)} ${fmt(my + mouthDown * 0.62)}, ${fmt(mx - mouthLeft * 0.72)} ${fmt(my)}`,
    "Z",
  ].join(" ");
  const mouthHandles: EdgeHandle[] = [
    {
      key: "mouth_top", label: "Top lip", value: options.mouth_top, x: mx, y: my - gap - mouthUp, orientation: "vertical",
      pointToValue: (_, y) => (my - gap - y) / MOUTH.up, onChange: (value) => setOption("mouth_top", value),
    },
    {
      key: "mouth_bottom", label: "Bottom lip", value: options.mouth_bottom, x: mx, y: my + gap + mouthDown, orientation: "vertical",
      pointToValue: (_, y) => (y - my - gap) / MOUTH.down, onChange: (value) => setOption("mouth_bottom", value),
    },
    {
      key: "mouth_left", label: "Left corner", value: options.mouth_left, x: mx - gap - mouthLeft, y: my, orientation: "horizontal",
      pointToValue: (x) => (mx - gap - x) / MOUTH.halfW, onChange: (value) => setOption("mouth_left", value),
    },
    {
      key: "mouth_right", label: "Right corner", value: options.mouth_right, x: mx + gap + mouthRight, y: my, orientation: "horizontal",
      pointToValue: (x) => (x - mx - gap) / MOUTH.halfW, onChange: (value) => setOption("mouth_right", value),
    },
  ];
  const mouthBlur = (options.mouth_edge_blend / 200) * 9;
  const mouthClipId = `${uid}-mouth-clip`;

  return (
    <div className="ctl-mask-editor">
      <div className="ctl-me-tabs" role="tablist" aria-label="Mask area">
        {tabs.map((item) => (
          <button
            key={item.id}
            ref={(element) => {
              tabRefs.current[item.id] = element;
            }}
            type="button"
            role="tab"
            id={tabId(item.id)}
            aria-selected={tab === item.id}
            aria-controls={panelId}
            tabIndex={tab === item.id ? 0 : -1}
            className="ctl-me-tab"
            onClick={() => setChosenTab(item.id)}
            onKeyDown={(event) => onTabKeyDown(event, item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="ctl-me-panel" role="tabpanel" id={panelId} aria-labelledby={tabId(tab)}>
        {tab === "face" ? (
          <>
            <div className="ctl-me-canvas" style={{ position: "relative" }}>
              <svg
                ref={svgRef}
                className="ctl-me-face-svg"
                viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
                role="img"
                aria-label="Face outline with mask edges you can drag"
              >
                <defs>
                  <radialGradient id={`${uid}-face-shade`} cx="36%" cy="28%" r="78%">
                    <stop offset="0" stopColor="var(--ink)" stopOpacity={0.22} />
                    <stop offset="0.55" stopColor="var(--ink)" stopOpacity={0.03} />
                    <stop offset="1" stopColor="var(--ink)" stopOpacity={0.2} />
                  </radialGradient>
                  <linearGradient id={`${uid}-mask-fill`} x1="0" y1="0" x2="1" y2="1">
                    <stop offset="0" stopColor="var(--accent)" stopOpacity={0.34} />
                    <stop offset="1" stopColor="var(--accent)" stopOpacity={0.1} />
                  </linearGradient>
                  <filter id={`${uid}-face-soft`} x="-30%" y="-30%" width="160%" height="160%">
                    <feGaussianBlur stdDeviation={faceBlur} />
                  </filter>
                </defs>
                <ellipse cx="62" cy="128" rx="11" ry="20" fill="var(--raise)" stroke="var(--line)" strokeWidth="1.5" />
                <ellipse cx="218" cy="128" rx="11" ry="20" fill="var(--raise)" stroke="var(--line)" strokeWidth="1.5" />
                <path d={HEAD_PATH} fill="var(--raise)" stroke="var(--line)" strokeWidth="1.5" />
                <path d={HEAD_PATH} fill={`url(#${uid}-face-shade)`} />
                <g fill="none" stroke="var(--ink-2)" strokeWidth="2" strokeLinecap="round" opacity="0.6">
                  <path d="M104 106 Q116 99 128 106" />
                  <path d="M152 106 Q164 99 176 106" />
                  <path d="M108 124 Q116 118 124 124" />
                  <path d="M156 124 Q164 118 172 124" />
                  <path d="M140 126 L135 152 Q140 159 147 153" />
                </g>
                <path
                  d={facePath}
                  fill={`url(#${uid}-mask-fill)`}
                  stroke="var(--accent)"
                  strokeWidth="2"
                  filter={faceBlur > 0 ? `url(#${uid}-face-soft)` : undefined}
                />
              </svg>
              {faceHandles.map((handle) => (
                <Handle
                  key={handle.key}
                  label={handle.label}
                  value={handle.value}
                  x={handle.x}
                  y={handle.y}
                  orientation={handle.orientation}
                  pointToValue={handle.pointToValue}
                  onChange={handle.onChange}
                  svgRef={svgRef}
                />
              ))}
            </div>
            <p className="ctl-hint">Drag a handle or use the arrow keys. Each side is how much of the original edge stays.</p>
            <Slider
              label="Edge softness"
              value={options.face_edge_blend}
              min={0}
              max={200}
              step={1}
              onChange={(value) => setOption("face_edge_blend", value)}
            />
          </>
        ) : (
          <>
            <div className="ctl-me-canvas" style={{ position: "relative" }}>
              <svg
                ref={svgRef}
                className="ctl-me-face-svg"
                viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
                role="img"
                aria-label="Mouth outline with lip handles you can drag"
              >
                <defs>
                  <linearGradient id={`${uid}-lip-fill`} x1="0" y1="0" x2="0.35" y2="1">
                    <stop offset="0" stopColor="var(--hot)" stopOpacity={0.4} />
                    <stop offset="0.55" stopColor="var(--hot)" stopOpacity={0.14} />
                    <stop offset="1" stopColor="var(--hot)" stopOpacity={0.36} />
                  </linearGradient>
                  <filter id={`${uid}-mouth-soft`} x="-30%" y="-50%" width="160%" height="200%">
                    <feGaussianBlur stdDeviation={mouthBlur} />
                  </filter>
                  <clipPath id={mouthClipId}>
                    <path d={openingPath} />
                  </clipPath>
                </defs>
                <path
                  d="M48 52 C50 140 88 214 140 224 C192 214 230 140 232 52"
                  fill="var(--raise)"
                  stroke="var(--line)"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                />
                <path d="M124 76 Q140 86 156 76" fill="none" stroke="var(--line)" strokeWidth="2" strokeLinecap="round" />
                <path
                  d={lipPath}
                  fill={`url(#${uid}-lip-fill)`}
                  stroke="var(--hot)"
                  strokeWidth="2"
                  strokeLinejoin="round"
                  filter={mouthBlur > 0 ? `url(#${uid}-mouth-soft)` : undefined}
                />
                <path d={openingPath} fill="var(--ink)" fillOpacity={0.16} stroke="var(--line)" strokeWidth="1" />
                <g clipPath={`url(#${mouthClipId})`} opacity={0.2 + 0.8 * options.inner_mouth_blend}>
                  <rect
                    x={fmt(mx - mouthLeft * 0.48)}
                    y={fmt(my - mouthUp * 0.32)}
                    width={fmt((mouthLeft + mouthRight) * 0.48)}
                    height={fmt(mouthUp * 0.2)}
                    rx={2.5}
                    fill="var(--ink-2)"
                  />
                  <ellipse
                    cx={mx}
                    cy={fmt(my + mouthDown * 0.32)}
                    rx={fmt((mouthLeft + mouthRight) * 0.17)}
                    ry={fmt(mouthDown * 0.22)}
                    fill="var(--hot)"
                  />
                </g>
              </svg>
              {mouthHandles.map((handle) => (
                <Handle
                  key={handle.key}
                  label={handle.label}
                  value={handle.value}
                  x={handle.x}
                  y={handle.y}
                  orientation={handle.orientation}
                  pointToValue={handle.pointToValue}
                  onChange={handle.onChange}
                  svgRef={svgRef}
                />
              ))}
            </div>
            <p className="ctl-hint">1 keeps the original mouth size. Drag the handles or use the arrow keys.</p>
            <Slider
              label="Mouth edge softness"
              value={options.mouth_edge_blend}
              min={0}
              max={200}
              step={1}
              onChange={(value) => setOption("mouth_edge_blend", value)}
            />
            <Slider
              label="Keep original teeth and tongue"
              value={options.inner_mouth_blend}
              min={0}
              max={1}
              step={0.01}
              format={percent}
              onChange={(value) => setOption("inner_mouth_blend", value)}
            />
          </>
        )}
      </div>
    </div>
  );
}
