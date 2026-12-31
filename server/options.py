"""The swap settings a client can send, and the choices the UI can offer."""
import os
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "models")

Unit = Annotated[float, Field(ge=0, le=1)]
Scale = Annotated[float, Field(ge=0, le=2)]
Blend = Annotated[float, Field(ge=0, le=200)]

# choice -> (engine name, model files, download size in MB)
ENHANCERS = {
    "none": (None, [], 0),
    "gpen_zero": ("GPEN Zero", ["GPEN-BFR-256.onnx", "GPEN-BFR-1024.onnx"], 361),
    "gpen_256": ("GPEN 256", ["GPEN-BFR-256.onnx"], 76),
    "gpen": ("GPEN", ["GPEN-BFR-512.onnx"], 284),
    "gpen_1024": ("GPEN 1024", ["GPEN-BFR-1024.onnx"], 285),
    "gfpgan": ("GFPGAN", ["GFPGANv1.4.onnx"], 340),
    "codeformer": ("Codeformer", ["CodeFormer/CodeFormerv0.1.onnx"], 377),
    "restoreformer": ("Restoreformer++", ["restoreformer_plus_plus.onnx"], 294),
    "dmdnet": ("DMDNet", ["DMDNet.pth"], 604),
}
MASKS = {
    "none": (None, [], 0),
    "xseg_zero": ("mask_xseg_zero", ["xseg.onnx", "xseg_2.onnx"], 141),
    "xseg": ("mask_xseg", ["xseg.onnx"], 70),
    # CLIP's own 351 MB model is stored in the user's cache folder, not here
    "clip": ("mask_clip2seg", ["CLIP/rd64-uni-refined.pth"], 356),
}
SWAPPERS = {
    # blended on this computer out of three downloads of 403 MB, see app/roop/blend.py
    "hyperswap_zero": ("hyperswap_zero", ["hyperswap_zero_256.onnx"], 1208),
    "hyperswap": ("hyperswap", ["hyperswap_1a_256.onnx"], 403),
    "inswapper": ("inswapper", ["inswapper_128.onnx"], 554),
    "alphaface": ("alphaface", ["alphaface_256.onnx"], 556),
}
NO_FACE = ["keep", "retry_rotated", "skip", "skip_if_other_person", "repeat_last"]
MODES = {"all": "all", "first": "first", "in_order": "all_input", "selected": "selected"}
CODECS = {
    "mp4": ["h264_nvenc", "libx264", "hevc_nvenc", "libx265"],
    "mkv": ["h264_nvenc", "libx264", "hevc_nvenc", "libx265", "libvpx-vp9"],
    "webm": ["libvpx-vp9"],
}


def get_models_dir() -> str:
    """Return the current model folder, honoring runtime overrides and test patches."""
    return os.path.abspath(os.environ.get("RECAST_MODELS_DIR") or MODELS_DIR)


def _truthy_environment(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def get_clip_cache_dir(models_dir=None) -> str:
    """Resolve the cache that the CLIP loader will use for its model weights."""
    override = os.environ.get("RECAST_CLIP_CACHE_DIR")
    if override:
        return os.path.abspath(override)
    bundled = os.path.join(os.fspath(models_dir or get_models_dir()), "CLIP")
    if os.path.isfile(os.path.join(bundled, "ViT-B-16.pt")) or _truthy_environment("RECAST_OFFLINE"):
        return bundled
    return os.path.expanduser("~/.cache/clip")


def _clip_weights_required() -> bool:
    return bool(os.environ.get("RECAST_CLIP_CACHE_DIR")) or _truthy_environment("RECAST_OFFLINE")


class SwapOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # who gets swapped
    mode: Literal["all", "first", "in_order", "selected"] = "all"
    max_face_distance: Annotated[float, Field(ge=0.01, le=1)] = 0.85
    detection_threshold: Annotated[float, Field(ge=0.3, le=0.8)] = 0.5
    auto_rotate: bool = True
    no_face: Literal["keep", "retry_rotated", "skip", "skip_if_other_person", "repeat_last"] = "retry_rotated"

    # models and quality
    swapper: Literal["hyperswap_zero", "hyperswap", "inswapper", "alphaface"] = "hyperswap_zero"
    enhancer: Literal["none", "gpen_zero", "gpen_256", "gpen", "gpen_1024", "gfpgan", "codeformer", "restoreformer", "dmdnet"] = "gpen_zero"
    enhancer_blend: Unit = 1.0
    match_light: Unit = 0.7         # brings the light and skin tone of the scene onto the new face
    steady_video: bool = True       # averages the change to the face over time
    resolution: Literal[128, 256, 512] = 256
    swap_steps: Annotated[int, Field(ge=1, le=5)] = 1
    skip_faceless: bool = True      # scans a video first and writes stretches without a face as they are
    splice_mode: Literal["auto", "copy", "transcode", "off"] = "auto"
    apple_safe: bool = False

    # masking
    mask: Literal["none", "xseg_zero", "xseg", "clip"] = "xseg_zero"
    mask_text: Annotated[str, Field(max_length=300)] = "cup,hands,hair,banana"
    mask_top: Scale = 0
    mask_bottom: Scale = 0
    mask_left: Scale = 0
    mask_right: Scale = 0
    face_edge_blend: Blend = 20

    # mouth and expression
    restore_mouth: bool = False
    mouth_edge_blend: Blend = 10
    mouth_top: Scale = 1
    mouth_bottom: Scale = 1
    mouth_left: Scale = 1
    mouth_right: Scale = 1
    inner_mouth_blend: Unit = 0
    expression: Literal["none", "Happy", "Sad", "Angry", "Surprised", "Fear", "Disgusted", "Pain", "Terror", "Ecstasy"] = "none"
    expression_strength: Unit = 0

    # experimental
    match_pose: bool = False
    source_bank: bool = False

    # output
    image_format: Literal["png", "jpg", "webp"] = "png"
    video_format: Literal["mp4", "mkv", "webm"] = "mp4"
    video_codec: Literal["libx264", "libx265", "h264_nvenc", "hevc_nvenc", "libvpx-vp9"] = "h264_nvenc"
    video_quality: Annotated[int, Field(ge=0, le=51)] = 14
    keep_audio: bool = True

    @model_validator(mode="after")
    def codec_fits_container(self):
        if self.video_codec not in CODECS[self.video_format]:
            raise ValueError(f"{self.video_format} files cannot use the {self.video_codec} encoder")
        return self

    def mask_offsets(self):
        return [self.mask_top, self.mask_bottom, self.mask_left, self.mask_right,
                self.face_edge_blend, self.mouth_edge_blend,
                self.mouth_top, self.mouth_bottom, self.mouth_left, self.mouth_right]


def catalogue():
    def models(table):
        root = get_models_dir()
        answer = []
        for key, (_, files, size) in table.items():
            installed = all(os.path.isfile(os.path.join(root, f)) for f in files)
            if table is MASKS and key == "clip" and installed and _clip_weights_required():
                installed = os.path.isfile(os.path.join(get_clip_cache_dir(root), "ViT-B-16.pt"))
            answer.append({"id": key, "installed": installed, "download_mb": size})
        return answer
    return {
        "defaults": SwapOptions().model_dump(),
        "schema": SwapOptions.model_json_schema()["properties"],
        "swappers": models(SWAPPERS),
        "enhancers": models(ENHANCERS),
        "masks": models(MASKS),
        "codecs": CODECS,
    }
