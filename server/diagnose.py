"""Says what an audit's numbers mean: what held the job back, whether each model ran at its usual speed, and what
is wrong. Pure functions of the record (see server/audit_record.py), so the same words are used for a job that runs
and one that has ended, and every rule can be tested without a graphics card.

"Usual" is measured, not guessed: it is the median of earlier good runs on this computer with the same models and
settings. Without such a run nothing is called slow for its speed; the other checks still apply."""
from statistics import median

MODEL_LABELS = {"scan": "Face scan (detector)", "analysis": "Face analysis (detect and recognise)",
                "swapper": "Face swap model", "mask": "Mask model", "enhancer": "Enhancer model",
                "composite": "Pasting the face back"}
MIN_CALLS = 100         # fewer calls are mostly the models warming up
SLOW, VERY_SLOW = 1.4, 2.5
MIN_SECONDS = 20        # a shorter swap says little about speed
BOUND = 0.35            # a side that keeps the rest waiting this long is the bottleneck
BASELINE_RUNS = 20
# Findings that mean a run's speeds are not what this computer normally does, so it is no reference for others.
UNTYPICAL = ("gpu_shared", "stalled", "crawl", "failed_frames", "cpu_only", "slow_")
CRAWL, CRAWL_S, BUSY = 0.2, 20, 80     # under a fifth of the run's own speed, this long, with the card this busy


def _number(value, otherwise=0.0):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else otherwise


def run_key(record):
    """Runs are comparable when the same models do the same work on the same engine."""
    models, runtime, settings = (record.get(name) or {} for name in ("models", "runtime", "settings"))
    return (models.get("swapper"), models.get("enhancer"), models.get("mask"), runtime.get("engine_choice"),
            runtime.get("precision"), runtime.get("threads"), record.get("provider"), settings.get("resolution"),
            settings.get("swap_steps"), record.get("kind") == "draft")


def size_class(record):
    def classify(height):
        return next((limit for limit in (480, 720, 1080, 1440, 2160) if height <= limit), 4320) if height else None

    profile = record.get("video_profile")
    if isinstance(profile, list) and profile:
        frames_by_size = {}
        unknown_frames = False
        for video in profile:
            if not isinstance(video, dict):
                unknown_frames = True
                continue
            size = classify(_number(video.get("height")))
            frames = _number(video.get("frames"))
            if frames > 0:
                if size is None:
                    unknown_frames = True
                else:
                    frames_by_size[size] = frames_by_size.get(size, 0) + frames
        if unknown_frames:
            return None
        if frames_by_size:
            if len(frames_by_size) == 1:
                return next(iter(frames_by_size))
            total = sum(frames_by_size.values())
            return tuple((size, round(frames / total, 1)) for size, frames in sorted(frames_by_size.items()))

    height = _number((record.get("video") or {}).get("height"))
    return classify(height)


def swap_seconds(record):
    return _number((record.get("stage_wall_s") or {}).get("swap"))


def run_frame_counts(record):
    """Frames worked in this attempt, falling back to whole-job counts in older receipts."""
    return record.get("run_frame_counts") or record.get("frame_counts") or {}


def output_video_frames(record):
    """Whole output-video size, since conversion runs after all swap attempts finish."""
    targets = record.get("targets")
    if isinstance(targets, list):
        return sum(_number(target.get("frames")) for target in targets
                   if isinstance(target, dict) and target.get("kind") == "video")
    return _number(run_frame_counts(record).get("done"))


def attempt_work_count(record):
    """Video frames from this attempt plus pictures, which are rerun as a whole on each attempt."""
    targets = record.get("targets")
    if isinstance(targets, list):
        has_video = any(isinstance(target, dict) and target.get("kind") == "video" for target in targets)
        if has_video:
            pictures = sum(_number(target.get("frames")) for target in targets
                           if isinstance(target, dict) and target.get("kind") == "image")
            return _number(run_frame_counts(record).get("done")) + pictures
    return _number((record.get("frame_counts") or {}).get("done"))


def swap_fps(record):
    seconds, done = swap_seconds(record), _number(run_frame_counts(record).get("done"))
    return done / seconds if seconds >= MIN_SECONDS and done > 0 else None


def faces_per_frame(record):
    frames = _number(((record.get("pipeline") or {}).get("frame") or {}).get("calls"))
    faces = _number((record.get("model_calls") or {}).get("swapper"))
    return faces / frames if frames else None


def model_speed(record, name):
    """The typical time of one call in ms: the median where it was kept, else the average."""
    calls = _number((record.get("model_calls") or {}).get(name))
    if calls < MIN_CALLS:
        return None
    middle = ((record.get("model_stats") or {}).get(name) or {}).get("p50_ms")
    if middle:
        return middle
    if name == "analysis":      # old records counted the wait for the card as analysis
        return None
    total = _number((record.get("model_timings_ms") or {}).get(name))
    return total / calls if total else None


def baseline(records, current):
    """What is usual for a run like `current`, from `records`, newest first."""
    key, size = run_key(current), size_class(current)
    same = [r for r in records if r.get("id") != current.get("id") and r.get("outcome") == "done"
            and run_key(r) == key and attempt_work_count(r) >= 300
            and not any(f.get("level") == "bad" and str(f.get("id")).startswith(UNTYPICAL)
                        for f in (r.get("analysis") or {}).get("findings", ()))][:BASELINE_RUNS]
    models = {}
    for name in MODEL_LABELS:
        values = [value for value in (model_speed(r, name) for r in same) if value]
        if values:
            models[name] = {"ms": round(median(values), 3), "runs": len(values)}
    sized = [r for r in same if size is not None and size_class(r) == size
             and _number(run_frame_counts(r).get("done")) >= 300]
    speeds = [(swap_fps(r), faces_per_frame(r)) for r in sized]
    finalize = [_number((r.get("stage_wall_s") or {}).get("finalize")) / _number(run_frame_counts(r).get("done"))
                for r in sized if _number(run_frame_counts(r).get("done")) > 0]
    convert = [sum(_number(c.get("seconds")) for c in r.get("conversion", ())) /
               output_video_frames(r) for r in sized
               if output_video_frames(r) > 0
               and any(c.get("seconds") for c in r.get("conversion", ()))]
    prepare = [r["prepare_s"] for r in sized if _number(r.get("prepare_s")) > 0]
    return {
        "runs": len(same), "models": models,
        "fps": [{"fps": round(fps, 2), "faces_per_frame": faces} for fps, faces in speeds if fps],
        "finalize_s_per_frame": median(finalize) if finalize else None,
        "convert_s_per_frame": median(convert) if convert else None,
        "prepare_s": median(prepare) if prepare else None,
    }


def usual_fps(record, usual):
    """The usual speed for a run with about as many faces in each picture, or None."""
    faces = faces_per_frame(record)
    values = [one["fps"] for one in (usual or {}).get("fps", ())
              if faces is None or one["faces_per_frame"] is None
              or 0.67 * faces <= one["faces_per_frame"] <= 1.5 * faces]
    return median(values) if values else None


def model_rows(record, usual):
    stats, calls, totals, names = (record.get(key) or {} for key in
                                   ("model_stats", "model_calls", "model_timings_ms", "model_names"))
    everything = sum(_number(value) for value in totals.values())
    rows = []
    for name in sorted(totals, key=lambda key: list(MODEL_LABELS).index(key) if key in MODEL_LABELS else 99):
        count, total, one = _number(calls.get(name)), _number(totals.get(name)), stats.get(name) or {}
        speed = model_speed(record, name)
        before = ((usual or {}).get("models", {}).get(name) or {}).get("ms")
        ratio = round(speed / before, 2) if speed and before else None
        verdict = ("no_reference" if ratio is None else "very_slow" if ratio >= VERY_SLOW
                   else "slow" if ratio >= SLOW else "fast" if ratio <= 1 / SLOW else "normal")
        rows.append({"id": name, "label": MODEL_LABELS.get(name, name), "model": names.get(name),
                     "calls": int(count), "total_ms": total, "avg_ms": round(total / count, 3) if count else None,
                     "p50_ms": one.get("p50_ms"), "p95_ms": one.get("p95_ms"), "max_ms": one.get("max_ms"),
                     "usual_ms": before, "ratio": ratio, "verdict": verdict,
                     "share": round(total / everything, 4) if everything else 0})
    return rows


def bottleneck(record):
    """What the swap waited for most, with the share of its time that each side was the one waited for."""
    pipeline = record.get("pipeline") or {}
    seconds = swap_seconds(record)
    if seconds < 5 or not pipeline.get("frame"):
        return None
    spent = lambda name: _number((pipeline.get(name) or {}).get("ms")) / 1000
    shares = {"decode": spent("wait_decode") / seconds, "tracking": spent("wait_tracking") / seconds,
              "encode": spent("write") / seconds}
    turns = (record.get("runtime") or {}).get("engine_choice") == "tensorrt"     # one frame on the card at a time
    workers = 1 if turns else max(1, int(_number((record.get("runtime") or {}).get("threads"), 1)))
    busy = min(1.0, spent("frame") / (seconds * workers))
    worst = max(shares, key=shares.get)
    found = {"workers_busy": round(busy, 3), "shares": {name: round(value, 3) for name, value in shares.items()}}
    if shares[worst] >= BOUND:
        label, detail = {
            "decode": ("Reading the video", "The swap waited for the next picture to be decoded."),
            "tracking": ("Finding and following faces", "The swap waited for the face positions of the next picture."),
            "encode": ("Writing the video", "Finished pictures waited for the video encoder to take them."),
        }[worst]
        return {"id": worst, "label": label, "share": round(shares[worst], 3), "detail": detail, **found}
    totals = record.get("model_timings_ms") or {}
    gpu = sum(_number(totals.get(name)) for name in ("swapper", "mask", "enhancer"))
    paste = _number(totals.get("composite"))
    if paste > gpu:
        return {"id": "compose", "label": "Pasting faces back (processor)", "share": round(busy, 3),
                "detail": "The swap workers spent more time pasting faces into the picture than running the models.",
                **found}
    slowest = max(("swapper", "mask", "enhancer"), key=lambda name: _number(totals.get(name)))
    return {"id": "models", "label": f"The models, mostly the {MODEL_LABELS[slowest].lower()}", "share": round(busy, 3),
            "detail": "The swap workers were the slowest part, which is how a healthy run usually looks.", **found}


def _finding(level, key, title, detail, action=""):
    return {"level": level, "id": key, "title": title, "detail": detail, "action": action}


def crawl(record):
    """A stretch where the card was busy and yet hardly a frame came out, or None. Average speeds hide it."""
    telemetry = record.get("telemetry") or {}
    columns = telemetry.get("columns") or []
    if not {"done", "fps", "gpu", "watts", "vram_gb"} <= set(columns):
        return None
    total = _number((record.get("frame_counts") or {}).get("total"))
    samples = [dict(zip(columns, row)) for row in telemetry.get("rows") or ()]
    swapping = [one for one in samples if one["fps"] is not None and 0 < _number(one["done"]) < total]
    if not swapping:
        return None
    speeds = sorted(one["fps"] for one in swapping)
    normal = speeds[len(speeds) * 3 // 4]       # the median would be the crawl itself if it lasted long
    stuck = [one for one in swapping if one["fps"] < CRAWL * normal and _number(one["gpu"]) >= BUSY]
    seconds = len(stuck) * _number(telemetry.get("interval_s"), 1)
    if not normal or seconds < CRAWL_S:
        return None
    mean = lambda rows, key: sum(_number(one[key]) for one in rows) / len(rows) if rows else 0
    healthy = [one for one in swapping if one["fps"] >= normal * 0.7]
    return {"seconds": seconds, "fps": mean(stuck, "fps"), "normal": normal, "watts": mean(stuck, "watts"),
            "normal_watts": mean(healthy, "watts"), "vram_gb": mean(stuck, "vram_gb")}


def findings(record, usual, rows, live=None):
    """Worst first. `live` holds the newest readings of a job that still runs."""
    out = []
    host, runtime = record.get("host") or {}, record.get("runtime") or {}
    report = record.get("report") or {}
    running = record.get("outcome") == "running"

    failed = _number(record.get("failed_frames"))
    if failed:
        out.append(_finding("bad", "failed_frames", f"{int(failed):,} frames were left unswapped",
                            "The graphics card failed on them, so the original picture was kept.",
                            "Close other programs that use the graphics card, then run the video again."))
    if live and _number(live.get("stalled_s")) >= 30:
        out.append(_finding("bad", "stalled", f"No new frame for {int(live['stalled_s'])} seconds",
                            "The job is still running but has stopped making progress.",
                            "If it does not move within a few minutes, stop the job and carry on from where it was."))
    elif not running and _number(host.get("longest_stall_s")) >= 30:
        out.append(_finding("warn", "stalled", f"The swap stood still for {int(host['longest_stall_s'])} seconds",
                            "No frame finished for that long at some point in the run."))

    total, peak = _number(host.get("vram_total_gb")), _number(host.get("vram_peak_gb"))
    outside, shared = _number(host.get("outside_peak_gb")), _number(host.get("shared_peak_gb"))
    full = total > 0 and peak >= 0.92 * total
    culprits = ", ".join(f"{name} ({gb:.1f} GB)" for name, gb in host.get("others") or ())
    if outside >= 2.5 and shared >= 1.0:      # our models were really pushed off the card
        out.append(_finding(
            "bad", "gpu_shared", "Another program is filling the graphics memory",
            f"Other programs held about {outside:.1f} of {total:.0f} GB, so {shared:.1f} GB of the models moved into "
            "the computer's memory, which runs several times slower" + (f". The largest: {culprits}." if culprits else "."),
            "Close that program, or wait for it to finish, before swapping."))
    elif outside >= 3.5:
        out.append(_finding(
            "warn" if full else "info", "gpu_shared", "Other programs are using much of the graphics card",
            f"They held about {outside:.1f} of {total:.0f} GB" + (f": {culprits}." if culprits else ".")
            + (" The card was nearly full." if full else " Everything still fitted."),
            "Closing them leaves more room for the models."))
    elif shared >= 1.5 and full:
        out.append(_finding(
            "warn", "gpu_spill", "The graphics memory is too small for these settings",
            f"{shared:.1f} GB of the models did not fit on the card and went into the computer's memory.",
            "Use fewer swap threads or a lighter enhancer."))
    if _number(host.get("thermal_s")) >= 10:
        out.append(_finding("warn", "thermal", "The graphics card slowed down because it was hot",
                            f"It lowered its clock for {int(host['thermal_s'])} seconds"
                            + (f" (peak {int(host['temp_peak'])} °C)." if host.get("temp_peak") else "."),
                            "Check the fans and the airflow."))
    if _number(host.get("hardware_throttle_s")) >= 10:
        out.append(_finding("warn", "power", "The graphics card was held back by its hardware",
                            f"For {int(host['hardware_throttle_s'])} seconds it reported a hardware slowdown or a "
                            "power brake.", "Check the card's power cables and the power supply."))

    if record.get("provider") == "CPU":
        out.append(_finding("bad", "cpu_only", "The models ran on the processor",
                            "The graphics card was not used, which is many times slower.",
                            "Check that the NVIDIA driver is installed and restart Recast."))
    note = str(runtime.get("faster_note") or "")
    if runtime.get("engine_choice") == "tensorrt" and note not in ("on", "off", ""):
        out.append(_finding("warn", "faster_fallback", "The faster engine was not used for everything", note))

    stuck = crawl(record)
    if stuck:
        took = f"{int(stuck['seconds'])} seconds"
        # Full memory and little power under "100 % load" is the card moving memory about instead of computing.
        if total and stuck["vram_gb"] >= 0.92 * total and stuck["watts"] < 0.6 * stuck["normal_watts"]:
            out.append(_finding(
                "bad", "crawl", f"The swap nearly stopped for {took}: the graphics memory was overfull",
                f"It ran at {stuck['fps']:.1f} frames a second instead of {stuck['normal']:.0f}. The card read as busy but "
                f"drew {stuck['watts']:.0f} W instead of {stuck['normal_watts']:.0f} W with {stuck['vram_gb']:.1f} of "
                f"{total:.0f} GB full: it was shuffling memory instead of computing.",
                "Close other programs that use the graphics card (browsers, games, other AI tools) while swapping."))
        else:
            out.append(_finding(
                "warn", "crawl", f"The swap crawled for {took} while the graphics card was busy",
                f"It ran at {stuck['fps']:.1f} frames a second instead of {stuck['normal']:.0f}.",
                "Something else was probably using the card."))

    for row in rows:
        if row["verdict"] in ("slow", "very_slow"):
            out.append(_finding(
                "bad" if row["verdict"] == "very_slow" else "warn", f"slow_{row['id']}",
                f"{row['label']} ran {row['ratio']:.1f}× slower than usual",
                f"A typical call took {model_speed(record, row['id']):.1f} ms; on this computer with these settings "
                f"it takes {row['usual_ms']:.1f} ms.",
                "Look at the graphics card findings above." if any(f["id"].startswith(("gpu_", "thermal", "power"))
                                                                  for f in out)
                else "Check what else was running on the computer at the time."))
    now, before = swap_fps(record), usual_fps(record, usual)
    if now and before and now < 0.7 * before:
        out.append(_finding("warn", "slow_run", f"The swap ran at {now:.1f} frames a second, usually {before:.1f}",
                            "This is for videos of this size with about as many faces."))
    telemetry = record.get("telemetry") or {}
    fading = slowdown(telemetry)
    if fading:
        out.append(_finding("warn", "fading", "The swap got slower as it went on",
                            f"It began at about {fading[0]:.0f} frames a second and ended at {fading[1]:.0f}.",
                            "A later part of the video may simply hold more faces; if not, look for heat or another "
                            "program starting."))

    cpu = _number(host.get("cpu_avg"))
    if cpu >= 85:
        out.append(_finding("warn", "cpu_full", f"The processor was {cpu:.0f}% busy",
                            "Reading, pasting and writing frames all need the processor.",
                            "Close other heavy programs."))
    if host.get("ram_free_min_gb") is not None and host["ram_free_min_gb"] < 2:
        out.append(_finding("warn", "ram", "The computer's memory was nearly full",
                            f"Only {host['ram_free_min_gb']:.1f} GB was free at the lowest point.",
                            "Close other programs before long swaps."))
    if host.get("disk_free_gb") is not None and host["disk_free_gb"] < 5:
        out.append(_finding("warn", "disk", f"Only {host['disk_free_gb']:.1f} GB free on the drive being written to",
                            "A long video can run out of room while it is written.", "Free some space."))

    finalize = report.get("finalize") or {}
    if finalize and finalize.get("verified") is False:
        out.append(_finding("bad", "unverified", "The result did not pass its checks",
                            "; ".join(finalize.get("warnings") or finalize.get("errors") or []) or
                            "See the list of checks below.", "Run the video again; the checks list says what differed."))
    elif finalize.get("warnings"):
        out.append(_finding("warn", "check_warnings", "The result passed, with notes",
                            "; ".join(finalize["warnings"])))
    if record.get("outcome") == "error" and not any(f["level"] == "bad" for f in out):
        failed_step = next((s for s in record.get("stage_details") or () if s.get("state") == "failed"), None)
        out.append(_finding("bad", "job_failed",
                            f"The job failed during {failed_step['label'].lower()}" if failed_step else "The job failed",
                            (failed_step or {}).get("detail") or record.get("message") or "",
                            "The Terminal tab has the details."))
    if record.get("outcome") == "cancelled":
        counts = record.get("frame_counts") or {}
        done, total = int(_number(counts.get("done"))), int(_number(counts.get("total")))
        out.append(_finding("info", "stopped", "The run was stopped",
                            f"Completed {done:,} of {total:,} frames before it was stopped."))

    order = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
    out.sort(key=lambda one: order[one["level"]])
    if not out:
        checked = usual and usual.get("runs")
        out.append(_finding("ok", "healthy", "Nothing looks wrong",
                            f"Speeds match {usual['runs']} earlier run(s) with these settings." if checked else
                            "There is no earlier run with these settings to compare speeds with; this one will be the "
                            "reference."))
    return out


def slowdown(telemetry):
    """(early fps, late fps) when the last quarter of the swap ran well below the first half, else None."""
    columns = telemetry.get("columns") or []
    if "fps" not in columns:
        return None
    at = columns.index("fps")
    speeds = [row[at] for row in telemetry.get("rows") or () if row[at]]
    if len(speeds) * _number(telemetry.get("interval_s"), 1) < 120:      # two minutes, or it proves nothing
        return None
    speeds = speeds[len(speeds) // 10:]     # the first tenth is warming up
    early, late = median(speeds[:len(speeds) // 2]), median(speeds[-max(1, len(speeds) // 4):])
    return (early, late) if late < 0.65 * early else None


def forecast(record, usual, recent_fps=None, elapsed=0.0, converting=False):
    """How much longer a running job needs, in parts. A part nothing is known about is left out and named."""
    counts = record.get("frame_counts") or {}
    total, done = _number(counts.get("total")), _number(counts.get("done"))
    if not total:
        return None
    usual = usual or {}
    states = {step.get("id"): step.get("state") for step in record.get("stage_details") or ()}
    parts, unknown, basis = {}, [], None
    left = max(0, total - done)
    if left:
        speed = recent_fps or None
        if speed:
            basis = "the speed of the last 15 seconds"
        else:
            speed, basis = usual_fps(record, usual), "earlier runs like this one"
        if speed:
            parts["swap"] = left / speed
        else:
            unknown.append("swap")
        if not done and usual.get("prepare_s"):
            parts["prepare"] = max(0.0, usual["prepare_s"] - elapsed)
    if states and states.get("finalize") != "done":
        if usual.get("finalize_s_per_frame"):
            expected = usual["finalize_s_per_frame"] * total
            if states.get("finalize") == "running":
                expected -= _number((record.get("stage_wall_s") or {}).get("finalize"))
            parts["finalize"] = max(0.0, expected)
        else:
            unknown.append("finalize")
    if converting:
        if usual.get("convert_s_per_frame"):
            parts["convert"] = usual["convert_s_per_frame"] * total
        else:
            unknown.append("convert")
    if "swap" in unknown:
        return {"eta_s": None, "total_s": None, "parts": {}, "unknown": unknown, "basis": None}
    eta = sum(parts.values())
    return {"eta_s": round(eta, 1), "total_s": round(elapsed + eta, 1),
            "parts": {name: round(value, 1) for name, value in parts.items()}, "unknown": unknown, "basis": basis}


def analyse(record, usual, live=None, recent_fps=None, elapsed=0.0, converting=False):
    rows = model_rows(record, usual)
    out = {"models": rows, "bottleneck": bottleneck(record), "findings": findings(record, usual, rows, live),
           "usual": {"runs": (usual or {}).get("runs", 0), "fps": usual_fps(record, usual)}}
    if record.get("outcome") == "running":
        out["forecast"] = forecast(record, usual, recent_fps, elapsed, converting)
        out["live"] = live or {}
    return out
