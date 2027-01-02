import { useEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from "react";
import { Controls } from "../controls/Controls";
import { Jobs } from "../jobs/Jobs";
import { Library } from "../library/Library";
import { Stage } from "../stage/Stage";
import { useStore } from "../store";
import { Timeline } from "../timeline/Timeline";
import { fitLayout, LAYOUT, LIMITS, roomForPanels, STACKED } from "./sizes";
import { Splitter } from "./Splitter";
import { useWindowSize } from "./useWindowSize";

/** The workbench: cast, preview, settings and timeline, each as large as you want it. */
export function Studio({ stage }: { stage: RefObject<HTMLElement | null> }) {
  const wanted = useStore((s) => s.layout), setLayout = useStore((s) => s.setLayout), scale = useStore((s) => s.prefs.textSize);
  const isVideo = useStore((s) => s.targets.find((target) => target.id === s.targetId)?.kind === "video");
  const { width, height } = useWindowSize();
  const sizes = useMemo(() => fitLayout(wanted, scale, width, height), [wanted, scale, width, height]);
  const { left, right, film, jobs, leftOpen, rightOpen, timelineOpen } = sizes;
  const jobsBox = useRef<HTMLDivElement>(null);
  const [measuredJobs, setMeasuredJobs] = useState(0);
  const room = roomForPanels(width, scale), stacked = width <= STACKED;
  const showLeft = leftOpen || stacked, showRight = rightOpen || stacked, showTimeline = timelineOpen || stacked;
  useEffect(() => {
    const el = jobsBox.current;
    if (!el || jobs) return;
    const sync = () => setMeasuredJobs(el.offsetHeight);
    sync();
    const observer = new ResizeObserver(sync);
    observer.observe(el);
    return () => observer.disconnect();
  }, [jobs, showRight]);
  return (
    <div className="studio" style={{
      "--left": showLeft ? `${left * scale}px` : "0px", "--right": showRight ? `${right * scale}px` : "0px", "--film": `${film}px`,
    } as CSSProperties}>
      {showLeft && <aside className="zone-left" aria-label="Faces and media"><Library /></aside>}
      <Splitter className="split-left" label="Cast panel" upright value={left * scale} min={LIMITS.left[0] * scale}
        max={Math.max(LIMITS.left[0], Math.min(LIMITS.left[1], room - (rightOpen ? right : 0))) * scale} onChange={(value) => setLayout({ left: value / scale })}
        onReset={() => setLayout({ left: LAYOUT.left })} open={leftOpen} onOpen={(open) => setLayout({ leftOpen: open })} arrows={["‹", "›"]} />
      <main className="zone-stage" ref={stage}><Stage /></main>
      <Splitter className="split-right" label="Settings panel" upright flip value={right * scale} min={LIMITS.right[0] * scale}
        max={Math.max(LIMITS.right[0], Math.min(LIMITS.right[1], room - (leftOpen ? left : 0))) * scale} onChange={(value) => setLayout({ right: value / scale })}
        onReset={() => setLayout({ right: LAYOUT.right })} open={rightOpen} onOpen={(open) => setLayout({ rightOpen: open })} arrows={["›", "‹"]} />
      {showRight && (
        <aside className="zone-right" aria-label="Models and settings">
          <Controls />
          <Splitter className="split-jobs" label="Swap panel" upright={false} flip value={(jobs || measuredJobs || LIMITS.jobs[0]) * scale}
            min={LIMITS.jobs[0] * scale} max={Math.max(LIMITS.jobs[0], Math.min(LIMITS.jobs[1], (height / scale) * 0.55)) * scale} onChange={(value) => setLayout({ jobs: value / scale })}
            onReset={() => setLayout({ jobs: LAYOUT.jobs })} />
          <div className="jobs-box" ref={jobsBox} style={jobs ? { height: jobs } : undefined}><Jobs /></div>
        </aside>
      )}
      <Splitter className="split-time" label="Timeline" upright={false} flip value={film} min={LIMITS.film[0]}
        max={Math.max(LIMITS.film[0], Math.min(LIMITS.film[1], (height / scale) * 0.3))} onChange={(value) => setLayout({ film: value })}
        onReset={() => setLayout({ film: LAYOUT.film })} open={timelineOpen} onOpen={(open) => setLayout({ timelineOpen: open })} arrows={["⌄", "⌃"]} />
      {showTimeline && <footer className={`zone-timeline${isVideo ? "" : " is-slim"}`}><Timeline /></footer>}
    </div>
  );
}
