"""Deterministic lavfi synthetic video fixtures for Phase C Smart-Splice tests."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


def _run(args: list[str]) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", *args],
        capture_output=True, text=True, check=False, **NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()}")


def make_cfr_h264(dest: Path, *, frames: int = 120, fps: int = 30, size: str = "320x240",
                  gop: int = 30, bframes: int = 0, audio: bool = True) -> Path:
    """Closed-GOP CFR H.264 MP4 with optional stereo audio."""
    duration = frames / fps
    args = [
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
    ]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration:.6f}"]
    args += [
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-bf", str(bframes),
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
        "-frames:v", str(frames),
    ]
    if audio:
        args += ["-c:a", "aac", "-b:a", "96k", "-shortest"]
    args.append(str(dest))
    _run(args)
    return dest


def make_vfr_h264(dest: Path, *, frames: int = 90, size: str = "320x240", gop: int = 30) -> Path:
    """Variable-frame-rate H.264 MP4 with non-uniform PTS intervals."""
    cfr = dest.with_suffix(".cfr.mp4")
    make_cfr_h264(cfr, frames=frames, fps=30, size=size, gop=gop, bframes=0, audio=True)
    # Alternate 2500 and 3500 ticks in 90 kHz timebase (monotonically increasing VFR).
    expr = "if(eq(N,0),0,PREV_OUTPTS+if(mod(N,2),2400,3600))"
    _run([
        "-i", str(cfr),
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "copy", "-c:a", "copy",
        "-bsf:v", f"setts=pts='{expr}':dts='{expr}'",
        "-video_track_timescale", "90000",
        str(dest),
    ])
    cfr.unlink(missing_ok=True)
    return dest


def make_open_gop_hevc(dest: Path, *, frames: int = 120, fps: int = 30,
                       size: str = "320x240", gop: int = 30) -> Path:
    """Open-GOP HEVC MP4 (x265 open-gop=1 with B-frames producing CRA + RASL pictures)."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-x265-params", f"keyint={gop}:min-keyint={gop}:scenecut=0:open-gop=1:bframes=3:b-adapt=0:log-level=error",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_dual_audio(dest: Path, *, frames: int = 90, fps: int = 30, size: str = "320x240",
                    gop: int = 30, audio_delay_s: float = 0.05) -> Path:
    """CFR H.264 MP4 with 2 distinct audio tracks and a start offset."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-itsoffset", f"{audio_delay_s:.3f}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration:.6f}",
        "-itsoffset", f"{audio_delay_s:.3f}",
        "-f", "lavfi", "-i", f"sine=frequency=880:sample_rate=48000:duration={duration:.6f}",
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "96k",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_full_range_bt601(dest: Path, *, frames: int = 90, fps: int = 30,
                          size: str = "320x240", gop: int = 30) -> Path:
    """Full-range yuvj420p BT.601 H.264 clip (phone-style colour metadata)."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-vf", "scale=out_color_matrix=bt601:out_range=full,format=yuvj420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuvj420p",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-colorspace", "smpte170m", "-color_primaries", "smpte170m",
        "-color_trc", "smpte170m", "-color_range", "pc",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_rotated(dest: Path, *, frames: int = 60, fps: int = 30, size: str = "320x240",
                 angle: int = 90) -> Path:
    """H.264 MP4 with display-matrix rotation metadata."""
    duration = frames / fps
    base = dest.with_name(dest.stem + ".unrotated.mp4")
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-g", "30", "-keyint_min", "30", "-sc_threshold", "0",
        "-frames:v", str(frames),
        str(base),
    ])
    _run(["-display_rotation", str(angle), "-i", str(base), "-map", "0:v:0", "-c:v", "copy", str(dest)])
    base.unlink(missing_ok=True)
    return dest


def make_odd_size(dest: Path, *, frames: int = 60, fps: int = 30) -> Path:
    """Odd-dimension (321x241) H.264 MP4 using yuv444p (unsupported by yuv420p copy)."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size=321x241:rate={fps}:duration={duration:.6f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv444p",
        "-g", "30", "-keyint_min", "30", "-sc_threshold", "0",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_10bit_hevc(dest: Path, *, frames: int = 60, fps: int = 30, size: str = "320x240") -> Path:
    """10-bit HEVC MP4 (yuv420p10le)."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
        "-x265-params", "keyint=30:min-keyint=30:scenecut=0:open-gop=0:log-level=error",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_mkv(dest: Path, *, frames: int = 90, fps: int = 30, size: str = "320x240",
             gop: int = 30, codec: str = "libx264") -> Path:
    """Matroska video fixture with audio."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration:.6f}",
        "-c:v", codec, "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "96k", "-shortest",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_webm(dest: Path, *, frames: int = 60, fps: int = 30, size: str = "320x240") -> Path:
    """VP9 WebM fixture with Opus audio."""
    duration = frames / fps
    _run([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration:.6f}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration:.6f}",
        "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "300k",
        "-g", "30", "-c:a", "libopus", "-b:a", "64k", "-shortest",
        "-frames:v", str(frames),
        str(dest),
    ])
    return dest


def make_single_keyframe(dest: Path, *, frames: int = 90, fps: int = 30, size: str = "320x240") -> Path:
    """H.264 clip containing only a single keyframe at frame 0."""
    return make_cfr_h264(dest, frames=frames, fps=fps, size=size, gop=frames + 10, bframes=0, audio=False)


def make_keyframe_only(dest: Path, *, frames: int = 90, fps: int = 30, size: str = "320x240") -> Path:
    """H.264 clip where every displayed frame is a closed-GOP keyframe."""
    return make_cfr_h264(dest, frames=frames, fps=fps, size=size, gop=1, bframes=0, audio=False)
