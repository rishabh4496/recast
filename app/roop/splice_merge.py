"""Stage 4 Smart-Splice encoder matching and lossless/transcode merger (Day-0 frozen interface, implemented in WS-C)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EncoderSettings:
    codec: str
    codec_family: str
    pix_fmt: str
    width: int
    height: int
    color_range: str | None = None
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    sample_entry_tag: str | None = None
    in_band_ps: bool = True
    closed_gop: bool = True
    extra_args: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {
            "codec": self.codec,
            "codec_family": self.codec_family,
            "pix_fmt": self.pix_fmt,
            "width": self.width,
            "height": self.height,
            "color_range": self.color_range,
            "color_space": self.color_space,
            "color_transfer": self.color_transfer,
            "color_primaries": self.color_primaries,
            "sample_entry_tag": self.sample_entry_tag,
            "in_band_ps": self.in_band_ps,
            "closed_gop": self.closed_gop,
            "extra_args": list(self.extra_args),
        }

    @classmethod
    def from_json(cls, data: dict) -> "EncoderSettings":
        return cls(
            codec=data["codec"],
            codec_family=data["codec_family"],
            pix_fmt=data["pix_fmt"],
            width=int(data["width"]),
            height=int(data["height"]),
            color_range=data.get("color_range"),
            color_space=data.get("color_space"),
            color_transfer=data.get("color_transfer"),
            color_primaries=data.get("color_primaries"),
            sample_entry_tag=data.get("sample_entry_tag"),
            in_band_ps=bool(data.get("in_band_ps", True)),
            closed_gop=bool(data.get("closed_gop", True)),
            extra_args=tuple(data.get("extra_args") or ()),
        )


@dataclass
class SpliceReport:
    mode: str
    reason: str
    copied_frames: int = 0
    encoded_frames: int = 0
    ai_frames: int = 0
    seams: list[int] = field(default_factory=list)
    sample_entry: str | None = None
    fallbacks: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "reason": self.reason,
            "copied_frames": int(self.copied_frames),
            "encoded_frames": int(self.encoded_frames),
            "ai_frames": int(self.ai_frames),
            "seams": [int(s) for s in self.seams],
            "sample_entry": self.sample_entry,
            "fallbacks": list(self.fallbacks),
        }


def encoder_settings(source_path, output_path, preferred_codec: str, *,
                     quality: int = 18, draft: bool = False,
                     apple_safe: bool = False) -> EncoderSettings:
    """Compute source-matched encoder settings for Smart-Splice encode segments."""
    raise NotImplementedError("Implemented by WS-C")


def merge(source_path, plan, segment_parts: dict[int, Path | list[Path]], output_path,
          kx, encoder: EncoderSettings, *, keep_audio: bool = True,
          quality: int = 18, work_dir: Path | None = None) -> tuple[SpliceReport, list[tuple[float, float]]]:
    """Merge untouched source segments with encoded swap segments into *output_path*."""
    raise NotImplementedError("Implemented by WS-C")


def merge_prefix(source_path, plan, segment_parts: dict[int, Path | list[Path]], output_path,
                 kx, encoder: EncoderSettings, *, work_dir: Path | None = None) -> Path | None:
    """Build a playable preview video up to the first incomplete segment point."""
    raise NotImplementedError("Implemented by WS-C")


def merge_partial(source_path, plan, segment_parts: dict[int, Path | list[Path]], output_path,
                  kx, encoder: EncoderSettings, *, keep_audio: bool = True,
                  quality: int = 18, work_dir: Path | None = None) -> SpliceReport:
    """Save a partial render by bridging unfinished encode tails with original frames."""
    raise NotImplementedError("Implemented by WS-C")
