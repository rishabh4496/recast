#!/usr/bin/env python3
"""Audit Recast's staged Windows bundle and release files without staging assets."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MAX_RELEASE_BYTES = 2_000_000_000
MODEL_FILES = (
    "alphaface_256.onnx",
    "buffalo_l/1k3d68.onnx",
    "buffalo_l/2d106det.onnx",
    "buffalo_l/det_10g.onnx",
    "buffalo_l/genderage.onnx",
    "buffalo_l/w600k_r50.onnx",
    "CLIP/rd64-uni-refined.pth",
    "CLIP/ViT-B-16.pt",
    "CodeFormer/CodeFormerv0.1.onnx",
    "DMDNet.pth",
    "GFPGANv1.4.onnx",
    "GPEN-BFR-256.onnx",
    "GPEN-BFR-512.onnx",
    "GPEN-BFR-1024.onnx",
    "hrffa.onnx",
    "hyperswap_1a_256.onnx",
    "hyperswap_zero_256.onnx",
    "inswapper_128.onnx",
    "inswapper_128_emap.npy",
    "restoreformer_plus_plus.onnx",
    "scrfd_34g_gnkps.onnx",
    "transnetv2.onnx",
    "xseg.onnx",
    "xseg_2.onnx",
)
TEXT_SUFFIXES = {
    ".bat", ".cfg", ".cmd", ".conf", ".css", ".html", ".ini", ".iss", ".js",
    ".json", ".log", ".md", ".ps1", ".py", ".pyi", ".toml", ".txt", ".xml", ".yaml", ".yml",
}
HOST_PATH_PATTERNS = (
    re.compile(r"(?i)[a-z]:[/\\]users[/\\][^/\\]+(?:[/\\]|$)"),
    re.compile(r"(?i)F:[/\\]Recast(?:[/\\\"'\s]|$)"),
    re.compile(r"(?i)t3-worktrees(?:[/\\]|$)"),
)
SUM_LINE = re.compile(r"^([0-9a-fA-F]{64}) [ *](.+)$")


def _bundle_root(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _host_path_scan_applies(relative: Path) -> bool:
    """Return True when a bundle file must be scanned for build-machine paths.

    Recast's own files are always scanned. Third-party Python sources under runtime/python and the
    TensorRT package (for example docstrings showing C:\\Users\\example) are excluded, except the
    install metadata and .pth files that can really redirect paths on the target machine.
    """
    parts = relative.parts
    name = relative.name
    if name in {"RECORD", "pyvenv.cfg", "direct_url.json"} or relative.suffix.lower() == ".pth":
        return True
    if parts[:2] == ("runtime", "python"):
        return False
    if parts[:3] == ("app", "optional", "tensorrt-rtx"):
        return len(parts) == 4 and relative.suffix.lower() == ".json"
    return True


def audit_bundle(bundle_dir: str | Path) -> list[str]:
    """Return all static layout, forbidden-file, model and path-leak findings."""
    root = _bundle_root(bundle_dir)
    failures: list[str] = []
    expected_files = (
        "Recast.exe",
        "runtime/python/python.exe",
        "runtime/python/vcruntime140.dll",
        "runtime/python/vcruntime140_1.dll",
        "runtime/python/msvcp140.dll",
        "bin/ffmpeg.exe",
        "bin/ffprobe.exe",
        "web/dist/index.html",
        "web/dist/recast.apk",
        "app/settings.py",
        "app/LICENSE",
        "app/optional/tensorrt-rtx/.recast-setup-tensorrt.json",
    )
    for relative in expected_files:
        if not (root / relative).is_file():
            failures.append(f"Missing required bundle file: {relative}")
    python_root = root / "runtime/python"
    if (python_root / "pyvenv.cfg").exists():
        failures.append("runtime/python/pyvenv.cfg exists; the bundle must contain standalone CPython.")

    for relative in MODEL_FILES:
        if not (root / "app/models" / Path(relative)).is_file():
            failures.append(f"Missing Tier 1 model: app/models/{relative}")

    marker_path = root / "app/optional/tensorrt-rtx/.recast-setup-tensorrt.json"
    if marker_path.is_file():
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            if not isinstance(marker, dict):
                failures.append(".recast-setup-tensorrt.json must contain a JSON object.")
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            failures.append(f"Could not parse .recast-setup-tensorrt.json as UTF-8 JSON: {exc}")

    bindings_dir = root / "app/optional/tensorrt-rtx/tensorrt_rtx_bindings"
    if not any(bindings_dir.glob("tensorrt_rtx*.pyd")):
        failures.append("Missing TensorRT RTX bindings extension: tensorrt_rtx_bindings/tensorrt_rtx*.pyd")

    if root.is_dir():
        for path in root.rglob("*"):
            if path.is_dir() and path.name.casefold() == "__pycache__":
                failures.append(f"Forbidden bundle directory: {path.relative_to(root).as_posix()}")
                continue
            if not path.is_file():
                continue
            lowered = path.name.lower()
            if (lowered in {"pyvenv.cfg", "buffalo_l.zip"} or
                    path.suffix.lower() in {".plan", ".rcache", ".pyc"} or lowered.endswith(".part")):
                failures.append(f"Forbidden bundle file: {path.relative_to(root).as_posix()}")
                continue
            if not _host_path_scan_applies(path.relative_to(root)):
                continue
            is_small_pth_text = path.suffix.lower() == ".pth" and path.stat().st_size <= (1 << 20)
            if path.suffix.lower() not in TEXT_SUFFIXES and path.name != "RECORD" and not is_small_pth_text:
                continue
            try:
                contents = path.read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                failures.append(f"Could not scan text file {path.relative_to(root)}: {exc}")
                continue
            searchable = contents.replace("\\\\", "\\")
            for pattern in HOST_PATH_PATTERNS:
                match = pattern.search(searchable)
                if match:
                    failures.append(f"Machine path leak {match.group(0)!r} in {path.relative_to(root).as_posix()}")
    return failures


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def audit_release(release_dir: str | Path, max_bytes: int = MAX_RELEASE_BYTES) -> list[str]:
    """Check release file sizes and every standard sha256sum entry."""
    root = _bundle_root(release_dir)
    failures: list[str] = []
    if not root.is_dir():
        return [f"Release directory does not exist: {root}"]
    files = {path.name: path for path in root.iterdir() if path.is_file()}
    if not files:
        failures.append("Release directory contains no files.")
    for name, path in files.items():
        try:
            size = path.stat().st_size
        except OSError as exc:
            failures.append(f"Could not stat release file {name}: {exc}")
            continue
        if size >= max_bytes:
            failures.append(f"Release file {name} is {size} bytes; limit is strictly less than {max_bytes}.")

    sums_path = root / "SHA256SUMS.txt"
    if not sums_path.is_file():
        return failures + ["Missing SHA256SUMS.txt."]
    entries: set[str] = set()
    computed_hashes: dict[str, str] = {}
    try:
        lines = sums_path.read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError) as exc:
        return failures + [f"Could not read SHA256SUMS.txt: {exc}"]
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        match = SUM_LINE.fullmatch(line)
        if not match:
            failures.append(f"Invalid SHA256SUMS.txt line {line_number}.")
            continue
        expected, name = match.groups()
        if name in entries:
            failures.append(f"Duplicate checksum entry for {name}.")
            continue
        entries.add(name)
        target = files.get(name)
        if target is None:
            failures.append(f"Checksum entry points to a missing release file: {name}")
            continue
        try:
            digest = _sha256_file(target)
        except OSError as exc:
            failures.append(f"Could not hash release file {name}: {exc}")
            continue
        if digest.lower() != expected.lower():
            failures.append(f"SHA-256 mismatch for {name}.")
        computed_hashes[name] = digest.lower()
    if not entries:
        failures.append("SHA256SUMS.txt contains no checksums.")
    metadata_files = {"SHA256SUMS.txt", "RELEASE_MANIFEST.json"}
    unlisted = (set(files) - metadata_files) - entries
    for name in sorted(unlisted):
        failures.append(f"Release file is not listed in SHA256SUMS.txt: {name}")
    manifest_path = root / "RELEASE_MANIFEST.json"
    if not manifest_path.is_file():
        failures.append("Missing RELEASE_MANIFEST.json.")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            failures.append(f"Could not parse RELEASE_MANIFEST.json: {exc}")
        else:
            assets = manifest.get("assets") if isinstance(manifest, dict) else None
            if not isinstance(assets, list):
                failures.append("RELEASE_MANIFEST.json must contain an assets list.")
            else:
                manifest_names: set[str] = set()
                for asset in assets:
                    if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
                        failures.append("RELEASE_MANIFEST.json contains an invalid asset entry.")
                        continue
                    name = asset["name"]
                    if name in manifest_names:
                        failures.append(f"Duplicate manifest asset entry for {name}.")
                        continue
                    manifest_names.add(name)
                    target = files.get(name)
                    if target is None:
                        failures.append(f"Manifest entry points to a missing release file: {name}")
                        continue
                    if asset.get("size_bytes") != target.stat().st_size:
                        failures.append(f"Manifest size mismatch for {name}.")
                    expected = asset.get("sha256")
                    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
                        failures.append(f"Manifest SHA-256 is invalid for {name}.")
                    else:
                        digest = computed_hashes.get(name)
                        if digest is None:
                            try:
                                digest = _sha256_file(target)
                            except OSError as exc:
                                failures.append(f"Could not hash manifest asset {name}: {exc}")
                                continue
                            computed_hashes[name] = digest.lower()
                        if digest.lower() != expected.lower():
                            failures.append(f"Manifest SHA-256 mismatch for {name}.")
                if entries and manifest_names != entries:
                    failures.append("RELEASE_MANIFEST.json assets do not match SHA256SUMS.txt entries.")
    return failures


def _runtime_environment(bundle_root: Path, data_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    system_root = Path(os.environ.get("WINDIR", r"C:\Windows"))
    path_parts = [
        str(bundle_root / "bin"),
        str(system_root / "System32"),
        str(system_root),
    ]
    env.update(
        PATH=os.pathsep.join(path_parts),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        RECAST_STANDALONE="1",
        RECAST_OFFLINE="1",
        RECAST_DATA=str(data_root / "data"),
        RECAST_MODELS_DIR=str(bundle_root / "app" / "models"),
        RECAST_FAST_MODELS_DIR=str(data_root / "fast_models"),
        RECAST_CLIP_CACHE_DIR=str(bundle_root / "app" / "models" / "CLIP"),
        RECAST_TRT_PACKAGE_DIR=str(bundle_root / "app" / "optional" / "tensorrt-rtx"),
        RECAST_TRT_CACHE_DIR=str(data_root / "trt-cache"),
        RECAST_FFMPEG_DIR=str(bundle_root / "bin"),
        NO_ALBUMENTATIONS_UPDATE="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
    )
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    return env


def _run_runtime_smoke(bundle_root: Path, data_root: Path, load_clip: bool = True) -> dict[str, Any]:
    python_exe = bundle_root / "runtime" / "python" / "python.exe"
    if not python_exe.is_file():
        raise RuntimeError(f"Bundled interpreter is missing: {python_exe}")
    if os.name != "nt":
        raise RuntimeError("The staged Windows interpreter can only be exercised on Windows.")
    clip_code = ""
    if load_clip:
        clip_code = """
import clip.clip as clip_module
model, _ = clip_module.load("ViT-B/16", device="cpu", jit=False)
del model
"""
    code = f"""
import ipaddress, json, pathlib, shutil, socket
root = pathlib.Path({str(bundle_root)!r})
def loopback_only(address):
    if isinstance(address, tuple):
        host = address[0]
        try:
            allowed = ipaddress.ip_address(host).is_loopback
        except ValueError:
            allowed = host.casefold() == "localhost"
        if not allowed:
            raise OSError("offline gate blocked non-loopback socket: " + str(host))
def reject_non_loopback(self, address):
    loopback_only(address)
    return original_connect(self, address)
def reject_non_loopback_ex(self, address):
    loopback_only(address)
    return original_connect_ex(self, address)
original_connect = socket.socket.connect
original_connect_ex = socket.socket.connect_ex
socket.socket.connect = reject_non_loopback
socket.socket.connect_ex = reject_non_loopback_ex
import tkinter
# Import the production engine first; it adds the bundled app/ directory to sys.path.
import server.engine
from types import SimpleNamespace
from server.options import catalogue
from server.models import Models
catalog = catalogue()
rows = [row for kind in ("swappers", "enhancers", "masks") for row in catalog[kind] if row["id"] != "none"]
missing = [kind + "/" + row["id"] for kind in ("swappers", "enhancers", "masks") for row in catalog[kind]
           if row["id"] != "none" and not row["installed"]]
context = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(jobs=None)))
models = Models(context, root / "app" / "models").info(force=True)["models"]
missing_models = [row["kind"] + "/" + row["id"] for row in models if not row["installed"]]
ffmpeg = shutil.which("ffmpeg")
ffprobe = shutil.which("ffprobe")
if not ffmpeg or not ffprobe:
    raise RuntimeError("bundled ffmpeg/ffprobe were not found on the clean PATH")
if missing:
    raise RuntimeError("catalogue has uninstalled entries: " + ", ".join(missing))
if missing_models:
    raise RuntimeError("Models has uninstalled entries: " + ", ".join(missing_models))
{clip_code}
print(json.dumps({{"catalogue_rows": len(rows), "models_rows": len(models), "missing": missing,
                  "missing_models": missing_models, "ffmpeg": ffmpeg, "ffprobe": ffprobe,
                  "tkinter": tkinter.TkVersion, "clip_loaded": {str(load_clip)}}}))
"""
    completed = subprocess.run(
        [str(python_exe), "-c", code],
        cwd=bundle_root,
        env=_runtime_environment(bundle_root, data_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=360,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"Bundled runtime smoke exited {completed.returncode}:\n{completed.stdout[-12000:]}")
    json_line = next((line for line in reversed(completed.stdout.splitlines()) if line.startswith("{")), None)
    if not json_line:
        raise RuntimeError(f"Bundled runtime did not return smoke JSON:\n{completed.stdout[-4000:]}")
    return json.loads(json_line)


def _request_json(url: str, method: str = "GET", data: bytes | None = None, headers: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = response.read()
    return json.loads(payload) if payload else None


def _multipart_upload(url: str, field: str, file_path: Path) -> Any:
    boundary = "recast-offline-gate-" + os.urandom(8).hex()
    filename = file_path.name.replace('"', "")
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + file_path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("ascii")
    return _request_json(url, "POST", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})


def _local_peers(process: subprocess.Popen[Any]) -> set[str]:
    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError("psutil is required to audit server TCP peers.") from exc
    peers: set[str] = set()
    try:
        parent = psutil.Process(process.pid)
        processes = [parent, *parent.children(recursive=True)]
        for child in processes:
            try:
                conn_fn = getattr(child, "net_connections", None) or child.connections
                for connection in conn_fn(kind="tcp"):
                    if connection.raddr:
                        peers.add(str(connection.raddr.ip))
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
    except psutil.NoSuchProcess:
        pass
    return peers


def _run_server_gate(bundle_root: Path, data_root: Path, sample_video: Path | None, sample_face: Path | None) -> dict[str, Any]:
    python_exe = bundle_root / "runtime" / "python" / "python.exe"
    if not sample_video or not sample_face:
        raise RuntimeError("A real offline swap requires both --sample-video and --sample-face.")
    if not sample_video.is_file() or not sample_face.is_file():
        raise RuntimeError("The supplied sample video or sample face does not exist.")
    if os.name != "nt":
        raise RuntimeError("The staged Windows server can only be exercised on Windows.")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    wrapper = r"""
import ipaddress, runpy, socket
original_connect = socket.socket.connect
original_connect_ex = socket.socket.connect_ex
def loopback_only(address):
    if isinstance(address, tuple):
        try:
            allowed = ipaddress.ip_address(address[0]).is_loopback
        except ValueError:
            allowed = address[0] == "localhost"
        if not allowed:
            raise OSError("RECAST_OFFLINE blocked non-loopback socket " + str(address[0]))
def connect(self, address):
    loopback_only(address)
    return original_connect(self, address)
def connect_ex(self, address):
    loopback_only(address)
    return original_connect_ex(self, address)
socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
runpy.run_module("server", run_name="__main__")
"""
    env = _runtime_environment(bundle_root, data_root)
    process = subprocess.Popen(
        [str(python_exe), "-c", wrapper, "--port", str(port)],
        cwd=bundle_root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        **({"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}),
    )
    base = f"http://127.0.0.1:{port}"
    peers: set[str] = set()
    start = time.monotonic()
    try:
        health_path = "/api/desktop/health"
        while time.monotonic() - start < 240:
            if process.poll() is not None:
                output = process.stdout.read() if process.stdout else ""
                raise RuntimeError(f"Bundled server exited early ({process.returncode}):\n{output[-8000:]}")
            peers.update(_local_peers(process))
            if any(not ipaddress.ip_address(peer).is_loopback for peer in peers):
                raise RuntimeError("Backend opened non-loopback TCP peer(s): " + ", ".join(sorted(peers)))
            try:
                health = _request_json(base + health_path)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and health_path == "/api/desktop/health":
                    health_path = "/api/status"
                elif exc.code not in (404, 503):
                    raise RuntimeError(f"Health endpoint returned HTTP {exc.code}.") from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                time.sleep(1)
        else:
            raise RuntimeError("Bundled server did not become healthy within 240 seconds.")

        catalogue = _request_json(base + "/api/options")
        missing = [
            f"{kind}/{row['id']}"
            for kind in ("swappers", "enhancers", "masks")
            for row in catalogue[kind]
            if row["id"] != "none" and not row["installed"]
        ]
        if missing:
            raise RuntimeError("HTTP model catalogue has uninstalled entries: " + ", ".join(missing))
        ready_deadline = time.monotonic() + 240
        while True:
            status_payload = _request_json(base + "/api/status")
            engine_status = status_payload.get("engine", {}).get("state")
            if engine_status == "ready":
                break
            if engine_status == "error":
                raise RuntimeError(f"Offline engine failed to start: {status_payload.get('engine', {}).get('message')}")
            if time.monotonic() >= ready_deadline:
                raise RuntimeError(f"Offline engine did not become ready (last state: {engine_status}).")
            time.sleep(1)

        sources = _multipart_upload(base + "/api/sources", "files", sample_face)
        if not sources:
            raise RuntimeError("Sample face did not produce a source face.")
        targets = _multipart_upload(base + "/api/targets", "files", sample_video)
        if not targets:
            raise RuntimeError("Sample video did not produce a target.")
        target = targets[0]
        frames = int(target.get("frames", 1))
        job = _request_json(
            base + "/api/jobs",
            "POST",
            json.dumps({
                "targets": [{"target_id": target["id"], "end": min(frames, 8)}],
                "source_ids": [sources[0]["id"]],
                "options": {
                    "swapper": "hyperswap_zero",
                    "enhancer": "none",
                    "mask": "xseg_zero",
                    "skip_faceless": True,
                    "video_codec": "libx264",
                },
            }).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        job_id = job["id"]
        while time.monotonic() - start < 1800:
            peers.update(_local_peers(process))
            if any(not ipaddress.ip_address(peer).is_loopback for peer in peers):
                raise RuntimeError("Backend opened non-loopback TCP peer(s): " + ", ".join(sorted(peers)))
            status = _request_json(base + "/api/jobs/" + job_id)
            if status.get("state") in {"done", "error", "cancelled"}:
                if status["state"] != "done":
                    raise RuntimeError(f"Offline sample swap ended in {status['state']}: {status.get('error')}")
                return {"health_endpoint": health_path, "job_id": job_id, "state": "done", "tcp_peers": sorted(peers)}
            time.sleep(1)
        raise RuntimeError("Offline sample swap did not finish within 30 minutes.")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def self_check() -> dict[str, Any]:
    if len(MODEL_FILES) != 24 or len(set(MODEL_FILES)) != 24:
        raise RuntimeError("Tier 1 model inventory must contain exactly 24 unique paths.")
    if MAX_RELEASE_BYTES != 2_000_000_000:
        raise RuntimeError("GitHub release limit changed unexpectedly.")
    with tempfile.TemporaryDirectory(prefix="recast-offline-self-check-") as temporary:
        root = Path(temporary)
        asset = root / "fixture.bin"
        asset.write_bytes(b"self-check")
        expected = hashlib.sha256(asset.read_bytes()).hexdigest()
        (root / "SHA256SUMS.txt").write_text(f"{expected}  fixture.bin\n", encoding="ascii")
        (root / "RELEASE_MANIFEST.json").write_text(
            json.dumps({"assets": [{"name": "fixture.bin", "size_bytes": asset.stat().st_size, "sha256": expected}]}),
            encoding="utf-8",
        )
        errors = audit_release(root)
        if errors:
            raise RuntimeError("Checksum self-check failed: " + "; ".join(errors))
    return {"status": "passed", "model_files": len(MODEL_FILES), "release_limit_bytes": MAX_RELEASE_BYTES}


def _run_gate(name: str, bundle_dir: Path | None, release_dir: Path | None,
              sample_video: Path | None, sample_face: Path | None) -> dict[str, Any]:
    if name == "G1":
        if bundle_dir is None:
            raise RuntimeError("G1 requires --bundle-dir.")
        bundle_dir = _bundle_root(bundle_dir)
        failures = audit_bundle(bundle_dir)
        if failures:
            raise RuntimeError("; ".join(failures))
        with tempfile.TemporaryDirectory(prefix="recast-offline-g1-") as temporary:
            runtime = _run_runtime_smoke(bundle_dir, Path(temporary), load_clip=True)
        return {"status": "passed", "static_files": len(MODEL_FILES), "runtime": runtime}
    if name == "G2":
        if bundle_dir is None:
            raise RuntimeError("G2 requires --bundle-dir.")
        bundle_dir = _bundle_root(bundle_dir)
        with tempfile.TemporaryDirectory(prefix="recast-offline-g2-") as temporary:
            runtime = _run_runtime_smoke(bundle_dir, Path(temporary), load_clip=True)
            if sample_video and sample_face:
                swap = _run_server_gate(bundle_dir, Path(temporary), sample_video, sample_face)
                return {"status": "passed", "runtime": runtime, "swap": swap}
        return {
            "status": "manual_required",
            "runtime": runtime,
            "detail": "Runtime offline smoke passed; provide --sample-video and --sample-face for the air-gap swap proof.",
        }
    if name == "G3":
        if bundle_dir is None:
            raise RuntimeError("G3 requires --bundle-dir.")
        bundle_dir = _bundle_root(bundle_dir)
        if not (bundle_dir / "web" / "dist" / "index.html").is_file():
            raise RuntimeError("G3 cannot start: packaged web/dist/index.html is missing.")
        return {
            "status": "manual_required",
            "detail": "Packaged UI files are present. Playwright baseline screenshot and console comparison remains required.",
        }
    if name == "G4":
        if release_dir is None:
            raise RuntimeError("G4 requires --release-dir.")
        release_dir = _bundle_root(release_dir)
        failures = audit_release(release_dir)
        if failures:
            raise RuntimeError("; ".join(failures))
        return {"status": "passed", "files": len([path for path in release_dir.iterdir() if path.is_file()])}
    raise RuntimeError(f"Unknown gate: {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true", help="run local harness invariants without a bundle")
    parser.add_argument("--bundle-dir", type=Path)
    parser.add_argument("--release-dir", type=Path)
    parser.add_argument("--sample-video", type=Path)
    parser.add_argument("--sample-face", type=Path)
    parser.add_argument("--gates", "--gate", default="", help="comma-separated gates: G1,G2,G3,G4")
    parser.add_argument("--strict", action="store_true", help="return non-zero if any requested gate did not pass")
    parser.add_argument("--report", type=Path, help="write the JSON report to this path")
    args = parser.parse_args(argv)
    report: dict[str, Any] = {"gates": {}, "failures": []}
    if args.self_check:
        try:
            report["self_check"] = self_check()
        except Exception as exc:
            report["failures"].append(f"self-check: {exc}")
    requested = [gate.strip().upper() for gate in args.gates.split(",") if gate.strip()]
    if not requested:
        if args.bundle_dir:
            requested.extend(("G1", "G2", "G3"))
        if args.release_dir:
            requested.append("G4")
    if not requested and not args.self_check:
        parser.error("provide --self-check, --bundle-dir, --release-dir, or --gates")
    for name in requested:
        try:
            result = _run_gate(name, args.bundle_dir, args.release_dir, args.sample_video, args.sample_face)
            report["gates"][name] = result
            if result.get("status") == "manual_required":
                report.setdefault("manual_required", []).append({"gate": name, "detail": result["detail"]})
        except Exception as exc:
            report["gates"][name] = {"status": "failed", "error": str(exc)}
            report["failures"].append(f"{name}: {exc}")
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    if report["failures"]:
        return 1
    if args.strict and any(result.get("status") != "passed" for result in report["gates"].values()):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
