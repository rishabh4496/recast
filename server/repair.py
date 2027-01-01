"""Check the installed runtime and repair known weights without running an installer."""
import hashlib
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from .models import blend, downloads, model_files
from .setup import STANDARD_MODELS

# The bootstrapper manifest isn't shipped in the installed application. These
# are its postInstall digests for the individually extracted InsightFace files.
BUFFALO = {
    "1k3d68.onnx": "df5c06b8a0c12e422b2ed8947b8869faa4105387f199c477af038aa01f9a45cc",
    "2d106det.onnx": "f001b856447c413801ef5c42091ed0cd516fcd21f2d6b79635b1e733a7109dbf",
    "det_10g.onnx": "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
    "genderage.onnx": "4fde69b1c810857b88c64a335084f1c3fe8f01246c9a191b48c7bb756d6652fb",
    "w600k_r50.onnx": "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
}


def _valid(path, expected):
    if not path.is_file():
        return False
    with path.open("rb") as file:
        digest = hashlib.sha256()
        for chunk in iter(lambda: file.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest() == expected


def _replace(path, expected, url, notice):
    notice(f"Checking {path.name}")
    if _valid(path, expected):
        return
    notice(f"Restoring {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    # A failed transfer (or offline mode) must leave the previous file intact.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        downloads.conditional_download(folder, [url], [path.name])
        new = Path(folder, path.name)
        if not _valid(new, expected):
            raise OSError(f"Checksum mismatch for {path.name}")
        os.replace(new, path)


def _face_models(root, notice):
    notice("Checking InsightFace")
    target = root / "buffalo_l"
    missing = [name for name, digest in BUFFALO.items() if not _valid(target / name, digest)]
    if missing:
        notice("Restoring InsightFace")
        target.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as folder:
            model_files.fetch("buffalo_l.zip", folder=folder)
            with zipfile.ZipFile(Path(folder, "buffalo_l.zip")) as archive:
                for name in missing:
                    new = Path(archive.extract(name, folder))
                    if not _valid(new, BUFFALO[name]):
                        raise OSError(f"Checksum mismatch for {name}")
                    os.replace(new, target / name)

    notice("Checking HyperSwap Zero")
    if not _valid(root / blend.FILE, blend.OUTPUT_SHA256):
        notice("Rebuilding HyperSwap Zero")
        with tempfile.TemporaryDirectory(dir=root) as folder:
            for name, digest in blend.PARTS.items():
                if _valid(root / name, digest):
                    shutil.copyfile(root / name, Path(folder, name))
            new = Path(blend.make_hyperswap_zero(folder))
            if not _valid(new, blend.OUTPUT_SHA256):
                raise OSError("Checksum mismatch for HyperSwap Zero")
            os.replace(new, root / blend.FILE)
            os.replace(Path(folder, blend.KEEP), root / blend.KEEP)


def repair(models, notice):
    notice("Checking ONNX Runtime and FFmpeg")
    import onnxruntime
    from roop import shots

    if not onnxruntime.get_available_providers() or not all(shutil.which(name) for name in ("ffmpeg", "ffprobe")):
        raise RuntimeError("ONNX Runtime or FFmpeg is missing. Run Recast Setup to restore the runtime.")
    root = models.models_dir
    root.mkdir(parents=True, exist_ok=True)
    _face_models(root, notice)
    clip = models._clip_base_path() / "ViT-B-16.pt"
    for name, digest in model_files.SHA256.items():
        if name == "buffalo_l.zip":
            continue
        path = clip if name == clip.name else root / name
        # Leave unselected optional packs alone. CLIP needs both files.
        if (name in STANDARD_MODELS or name == "scrfd_34g_gnkps.onnx" or path.is_file()
                or (path == clip and (root / "CLIP/rd64-uni-refined.pth").is_file())):
            _replace(path, digest, model_files.URLS[name], notice)
    _replace(root / "transnetv2.onnx", shots.SHA256, shots.URL, notice)
