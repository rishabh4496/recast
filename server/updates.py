"""Private GitHub update checks and verified Windows installer downloads."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import is_standalone

OWNER = "rishabh4496"
REPOSITORY = "recast"
API_ROOT = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}"
LATEST_RELEASE_URL = f"{API_ROOT}/releases/latest"
API_VERSION = "2022-11-28"
MAX_RELEASE_JSON_BYTES = 2 * 1024 * 1024
MAX_ASSET_BYTES = 2_000_000_000
MAX_UPDATE_BYTES = 16_000_000_000
SHA256 = re.compile(r"^sha256:([0-9a-f]{64})$")
VERSION = re.compile(r"^(\d+(?:\.\d+){1,3})$")
ASSET_NAME = re.compile(
    r"^Recast-(Setup|Patch)-v(\d+(?:\.\d+){1,3})"
    r"(?:-from-v(\d+(?:\.\d+){1,3}))?"
    r"(?:-(\d+))?\.(exe|bin)$",
    re.IGNORECASE,
)
PORTABLE_ASSET_NAME = re.compile(r"^Recast-Portable-v(\d+(?:\.\d+){1,3})-win64\.7z\.(\d{3})$", re.IGNORECASE)
REDIRECT_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}


class UpdateError(RuntimeError):
    """A safe, user-displayable updater failure."""


def parse_version(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise UpdateError("GitHub returned a release version that is not numeric.")
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    a, b = parse_version(left), parse_version(right)
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    return (a > b) - (a < b)


def _checked_asset(raw: dict) -> dict | None:
    name = raw.get("name")
    match = ASSET_NAME.fullmatch(name) if isinstance(name, str) else None
    if not match:
        return None
    asset_id = raw.get("id")
    size = raw.get("size")
    digest = raw.get("digest")
    if not isinstance(asset_id, int) or asset_id <= 0:
        raise UpdateError(f"GitHub returned an invalid asset ID for {name}.")
    if not isinstance(size, int) or not 0 < size < MAX_ASSET_BYTES:
        raise UpdateError(f"The release asset {name} is missing a valid size or exceeds GitHub's per-file limit.")
    parsed_digest = SHA256.fullmatch(digest) if isinstance(digest, str) else None
    if not parsed_digest:
        raise UpdateError(f"GitHub did not publish a valid SHA-256 digest for {name}.")
    expected_url = f"{API_ROOT}/releases/assets/{asset_id}"
    if raw.get("url") != expected_url:
        raise UpdateError(f"GitHub returned an invalid download URL for {name}.")
    kind, version, base, part, extension = match.groups()
    if kind.lower() == "patch" and not base:
        raise UpdateError(f"The patch asset {name} does not declare its base version.")
    return {
        "name": name,
        "id": asset_id,
        "size": size,
        "sha256": parsed_digest.group(1),
        "url": expected_url,
        "kind": kind.lower(),
        "version": version,
        "base_version": base,
        "part": int(part) if part else 0,
        "extension": extension.lower(),
    }


def _group_assets(assets: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str, str | None], list[dict]] = {}
    for raw in assets:
        checked = _checked_asset(raw)
        if checked is None:
            continue
        key = (checked["kind"], checked["version"], checked["base_version"])
        groups.setdefault(key, []).append(checked)

    result = []
    for (kind, version, base), items in groups.items():
        executables = [item for item in items if item["extension"] == "exe"]
        parts = sorted((item for item in items if item["extension"] == "bin"), key=lambda item: item["part"])
        if len(executables) != 1:
            continue
        if len(parts) < 1:
            continue
        if [item["part"] for item in parts] != list(range(1, len(parts) + 1)):
            continue
        selected = [executables[0], *parts]
        total = sum(item["size"] for item in selected)
        if total <= MAX_UPDATE_BYTES:
            result.append({
                "kind": kind,
                "version": version,
                "base_version": base,
                "assets": selected,
                "size": total,
                "executable": executables[0]["name"],
            })
    return result


def select_update(release: dict, current_version: str, *, allow_patch: bool = True) -> dict | None:
    """Validate release assets and select exact-base patch only when it saves 35%."""
    if release.get("draft") is True or release.get("prerelease") is True:
        raise UpdateError("Only published stable releases can update Recast.")
    tag = release.get("tag_name")
    version = tag[1:] if isinstance(tag, str) and tag.startswith("v") else tag
    parse_version(version)
    if compare_versions(version, current_version) <= 0:
        return None
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list) or len(raw_assets) > 512:
        raise UpdateError("GitHub returned an invalid release asset list.")
    groups = _group_assets(raw_assets)
    full = next((group for group in groups if group["kind"] == "setup" and group["version"] == version), None)
    if full is None:
        raise UpdateError(f"The release v{version} does not contain a complete Windows setup installer.")
    patch = next((group for group in groups
                  if group["kind"] == "patch" and group["version"] == version
                  and parse_version(group["base_version"]) == parse_version(current_version)), None)
    chosen = patch if allow_patch and patch and patch["size"] <= int(full["size"] * 0.65) else full
    url = release.get("html_url")
    if not isinstance(url, str) or not url.startswith(f"https://github.com/{OWNER}/{REPOSITORY}/releases/"):
        url = f"https://github.com/{OWNER}/{REPOSITORY}/releases"
    return {
        "available": True,
        "version": version,
        "method": "patch" if chosen is patch else "full",
        "size": chosen["size"],
        "release_url": url,
        "notes": str(release.get("body") or "")[:6000],
        "assets": chosen["assets"],
        "executable": chosen["executable"],
    }


def _portable_size(release: dict, version: str) -> int | None:
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list):
        return None
    parts = {}
    for raw in raw_assets:
        if not isinstance(raw, dict):
            continue
        name = raw.get("name")
        match = PORTABLE_ASSET_NAME.fullmatch(name) if isinstance(name, str) else None
        if not match or parse_version(match.group(1)) != parse_version(version):
            continue
        part = int(match.group(2))
        size = raw.get("size")
        if part in parts or not isinstance(size, int) or not 0 < size < MAX_ASSET_BYTES:
            return None
        parts[part] = size
    if not parts or sorted(parts) != list(range(1, len(parts) + 1)):
        return None
    total = sum(parts.values())
    return total if total <= MAX_UPDATE_BYTES else None


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise UpdateError("Secure GitHub token storage is available in the Windows app.")

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source_buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = DataBlob()
    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_wchar_p, ctypes.POINTER(DataBlob),
                             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(DataBlob)]
        function.restype = ctypes.c_int
        ok = function(ctypes.byref(source), "Recast GitHub update token", None, None, None, 1, ctypes.byref(output))
    else:
        function = crypt32.CryptUnprotectData
        function.argtypes = [ctypes.POINTER(DataBlob), ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(DataBlob),
                             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(DataBlob)]
        function.restype = ctypes.c_int
        ok = function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows Data Protection API failed")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(output.pbData)


class TokenStore:
    """DPAPI-protected per-Windows-user credential file; never stores plaintext."""

    HEADER = b"RCUT1"

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "github-update-token.dpapi"

    def save(self, token: str) -> None:
        encrypted = self.HEADER + _dpapi(token.encode("utf-8"), protect=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".part")
        try:
            with temporary.open("wb") as file:
                file.write(encrypted)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def load(self) -> str | None:
        try:
            encrypted = self.path.read_bytes()
        except FileNotFoundError:
            return None
        if not encrypted.startswith(self.HEADER) or len(encrypted) <= len(self.HEADER):
            raise UpdateError("The saved GitHub token could not be read. Save it again in Settings > About.")
        try:
            token = _dpapi(encrypted[len(self.HEADER):], protect=False).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UpdateError("The saved GitHub token could not be decrypted. Save it again in Settings > About.") from exc
        if not token or len(token) > 500:
            raise UpdateError("The saved GitHub token is invalid. Save it again in Settings > About.")
        return token

    def delete(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _GitHubAssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if (parsed.scheme != "https" or parsed.hostname not in REDIRECT_HOSTS
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            raise UpdateError("GitHub returned an unsafe installer download address.")
        # Do not forward the private repository token to GitHub's signed asset host.
        return urllib.request.Request(newurl, headers={"Accept": "application/octet-stream", "User-Agent": "Recast-Windows-Updater"})


class GitHubReleaseClient:
    def _json_opener(self):
        return urllib.request.build_opener(_NoRedirect)

    def latest_release(self, token: str) -> dict:
        request = urllib.request.Request(LATEST_RELEASE_URL, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "Recast-Windows-Updater",
        })
        try:
            with self._json_opener().open(request, timeout=25) as response:
                if response.status != 200:
                    raise UpdateError(f"GitHub update check failed (HTTP {response.status}).")
                body = response.read(MAX_RELEASE_JSON_BYTES + 1)
                if len(body) > MAX_RELEASE_JSON_BYTES:
                    raise UpdateError("GitHub's release information was too large to read safely.")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise UpdateError("GitHub denied access. Use a token that can read Contents for rishabh4496/recast.") from exc
            raise UpdateError(f"GitHub update check failed (HTTP {exc.code}). Try again later.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise UpdateError("Could not reach GitHub. Check the connection and try again.") from exc
        try:
            release = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateError("GitHub returned invalid release information.") from exc
        if not isinstance(release, dict):
            raise UpdateError("GitHub returned invalid release information.")
        return release

    def download_asset(self, asset: dict, token: str, destination: Path, progress) -> None:
        request = urllib.request.Request(asset["url"], headers={
            "Accept": "application/octet-stream",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "Recast-Windows-Updater",
        })
        opener = urllib.request.build_opener(_GitHubAssetRedirect)
        partial = destination.with_suffix(destination.suffix + ".part")
        digest = hashlib.sha256()
        copied = 0
        try:
            with opener.open(request, timeout=60) as response, partial.open("wb") as output:
                while True:
                    chunk = response.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > asset["size"] or copied > MAX_ASSET_BYTES:
                        raise UpdateError(f"The download for {asset['name']} exceeded GitHub's published size.")
                    digest.update(chunk)
                    output.write(chunk)
                    progress(copied, asset["size"], asset["name"])
                output.flush()
                os.fsync(output.fileno())
            if copied != asset["size"]:
                raise UpdateError(f"The download for {asset['name']} was incomplete.")
            if digest.hexdigest() != asset["sha256"]:
                raise UpdateError(f"The download for {asset['name']} failed its SHA-256 check.")
            os.replace(partial, destination)
        finally:
            try:
                partial.unlink()
            except FileNotFoundError:
                pass


class _DownloadCancelled(Exception):
    pass


class UpdateManager:
    PINOKIO_MESSAGE = "This copy of Recast runs in Pinokio. Use Pinokio's Update button to update it."
    PORTABLE_MESSAGE = "Portable copies update by downloading the new Portable archive from GitHub Releases."

    def __init__(self, data_dir: Path, current_version: str, client=None, token_store=None, *, allow_patch: bool = True):
        self.data_dir = Path(data_dir)
        self.current_version = current_version
        self.client = client or GitHubReleaseClient()
        self.token_store = token_store or TokenStore(self.data_dir)
        self.allow_patch = allow_patch
        standalone = is_standalone()
        portable = os.environ.get("RECAST_PORTABLE", "").strip().lower() in {"1", "true", "yes", "on"}
        self.install_mode = "standalone" if standalone and not portable else "portable" if standalone else "pinokio"
        self.can_install_in_app = self.install_mode == "standalone"
        self.lock = threading.RLock()
        self.token_lock = threading.Lock()
        self.update = None
        self.state = {"state": "idle", "done": 0, "total": 0, "filename": None, "message": None}
        self.installer_path = None
        self.thread = None
        self.download_cancel = None
        if self.install_mode == "pinokio":
            self.configured = False
        else:
            try:
                self.configured = self.token_store.load() is not None
            except (UpdateError, OSError):
                # Keep Settings able to offer removal when a saved token is damaged or locked.
                self.configured = True

    def _token(self) -> str | None:
        with self.token_lock:
            return self.token_store.load()

    def status(self) -> dict:
        with self.lock:
            return {
                "configured": self.configured,
                "current_version": self.current_version,
                "install_mode": self.install_mode,
                "can_install_in_app": self.can_install_in_app,
                "update": self.update,
                "download": dict(self.state),
            }

    def save_token(self, token: str) -> dict:
        if self.install_mode == "pinokio":
            raise UpdateError(self.PINOKIO_MESSAGE)
        token = token.strip()
        if not 20 <= len(token) <= 500 or any(char.isspace() for char in token):
            raise UpdateError("Enter a GitHub token with Contents: read access for rishabh4496/recast.")
        # Keep network I/O outside both locks and validate the release payload
        # before storing the token so an error never leaves a token saved.
        release = self.client.latest_release(token)
        candidate = self._candidate(release)
        with self.token_lock:
            self.token_store.save(token)
            with self.lock:
                self.configured = True
        return self._apply_candidate(candidate)

    def delete_token(self) -> dict:
        if self.install_mode == "pinokio":
            raise UpdateError(self.PINOKIO_MESSAGE)
        with self.token_lock:
            self.token_store.delete()
            with self.lock:
                self.configured = False
                if self.download_cancel is not None:
                    self.download_cancel.set()
                self.update = None
                self.installer_path = None
                self.download_cancel = None
                self.state = {"state": "idle", "done": 0, "total": 0, "filename": None, "message": None}
        return self.status()

    def _candidate(self, release: dict) -> dict | None:
        if self.install_mode == "pinokio":
            return None
        if self.install_mode == "portable":
            setup = select_update(release, self.current_version, allow_patch=False)
            if setup is None:
                return None
            archive_size = _portable_size(release, setup["version"])
            return {
                "available": True,
                "version": setup["version"],
                "method": "portable",
                "size": archive_size or setup["size"],
                "portable_size": archive_size,
                "setup_size": setup["size"],
                "release_url": setup["release_url"],
                "notes": setup["notes"],
            }
        return select_update(release, self.current_version, allow_patch=self.allow_patch)

    def _apply_release(self, release: dict) -> dict:
        return self._apply_candidate(self._candidate(release))

    def _apply_candidate(self, candidate: dict | None) -> dict:
        with self.lock:
            # Do not switch the selected release while an asset group is being
            # downloaded. A check from the About page or background poll may run
            # concurrently with that worker.
            if self.state["state"] == "downloading":
                return self.status()
            preserve_ready = (
                self.state["state"] == "ready"
                and self.installer_path is not None
                and self.installer_path.is_file()
                and self.update is not None
                and candidate is not None
                and self.update.get("version") == candidate.get("version")
                and self.update.get("method") == candidate.get("method")
                and self.update.get("assets") == candidate.get("assets")
            )
            self.update = candidate
            if not preserve_ready:
                self.installer_path = None
                self.state = {"state": "idle", "done": 0,
                              "total": candidate["size"] if candidate else 0,
                              "filename": None,
                              "message": None if candidate else "Recast is up to date."}
        return self.status()

    def check(self) -> dict:
        if self.install_mode == "pinokio":
            with self.lock:
                self.update = None
                return self.status()
        token = self._token()
        if token is None:
            with self.lock:
                self.update = None
                self.installer_path = None
                self.state = {"state": "idle", "done": 0, "total": 0,
                              "filename": None, "message": None}
            return self.status()
        release = self.client.latest_release(token)
        return self._apply_release(release)

    def start_download(self) -> dict:
        if self.install_mode == "pinokio":
            raise UpdateError(self.PINOKIO_MESSAGE)
        if self.install_mode == "portable":
            raise UpdateError(self.PORTABLE_MESSAGE)
        token = self._token()
        if token is None:
            raise UpdateError("Save a GitHub read-only token before downloading updates.")
        with self.lock:
            if self.state["state"] == "downloading":
                return self.status()
        if self.update is None:
            self.check()
        with self.lock:
            if self.update is None:
                raise UpdateError("Recast is already up to date.")
            update = self.update
            if self.thread and self.thread.is_alive():
                raise UpdateError("An update download is already running.")
            folder = self.data_dir / "updates"
            folder.mkdir(parents=True, exist_ok=True)
            try:
                free = shutil.disk_usage(folder).free
            except OSError as exc:
                raise UpdateError("Could not check free space for the update download.") from exc
            if free < update["size"] + 128 * 1024 * 1024:
                raise UpdateError("There is not enough free space for this update and its installer files.")
            self._remove_old_installers(folder)
            cancel = threading.Event()
            self.download_cancel = cancel
            self.state = {"state": "downloading", "done": 0, "total": update["size"],
                          "filename": None, "message": None}
            self.installer_path = None
            self.thread = threading.Thread(target=self._download_worker, args=(update, token, cancel),
                                           name="recast-update-download", daemon=True)
            self.thread.start()
        return self.status()

    @staticmethod
    def _remove_old_installers(folder: Path) -> None:
        """Bound disk use to one downloaded release while leaving unrelated files alone."""
        for path in folder.iterdir():
            if not path.is_file():
                continue
            candidate = path.name[:-5] if path.name.endswith(".part") else path.name
            if ASSET_NAME.fullmatch(candidate):
                try:
                    path.unlink()
                except OSError as exc:
                    raise UpdateError("Could not clear an older installer from the update folder. Close it and try again.") from exc

    def _download_worker(self, update: dict, token: str, cancel: threading.Event | None = None) -> None:
        cancel = cancel or threading.Event()
        folder = self.data_dir / "updates"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            base = folder.resolve()
            exe_path = None
            completed = 0

            def progress(file_done, file_total, name):
                nonlocal completed
                with self.lock:
                    if cancel.is_set():
                        raise _DownloadCancelled()
                    self.state.update(done=completed + file_done, filename=name)

            for asset in update["assets"]:
                if cancel.is_set():
                    raise _DownloadCancelled()
                name = asset["name"]
                if not ASSET_NAME.fullmatch(name):
                    raise UpdateError("GitHub returned an unsafe installer file name.")
                destination = folder / name
                if destination.resolve().parent != base:
                    raise UpdateError("The installer download path escaped its update folder.")
                self.client.download_asset(asset, token, destination, progress)
                if cancel.is_set():
                    raise _DownloadCancelled()
                completed += asset["size"]
                with self.lock:
                    if cancel.is_set():
                        raise _DownloadCancelled()
                    self.state.update(done=completed, filename=name)
                if name == update["executable"]:
                    exe_path = destination
            if exe_path is None or not exe_path.is_file():
                raise UpdateError("The downloaded update has no setup executable.")
            with self.lock:
                if cancel.is_set():
                    raise _DownloadCancelled()
                self.installer_path = exe_path
                self.download_cancel = None
                self.state = {"state": "ready", "done": update["size"], "total": update["size"],
                              "filename": exe_path.name, "message": "Installer downloaded and verified."}
        except _DownloadCancelled:
            with self.lock:
                if self.download_cancel is cancel:
                    self.download_cancel = None
        except Exception as exc:
            with self.lock:
                if cancel.is_set():
                    if self.download_cancel is cancel:
                        self.download_cancel = None
                    return
                self.installer_path = None
                self.download_cancel = None
                self.state = {"state": "error", "done": 0, "total": self.state["total"],
                              "filename": self.state["filename"],
                              "message": str(exc) if isinstance(exc, UpdateError) else "The update download failed. Try again."}

    def launch_installer(self) -> dict:
        if self.install_mode == "pinokio":
            raise UpdateError(self.PINOKIO_MESSAGE)
        if self.install_mode == "portable":
            raise UpdateError(self.PORTABLE_MESSAGE)
        if os.name != "nt":
            raise UpdateError("Launching the Windows installer is only available in the Windows app.")
        with self.lock:
            path = self.installer_path
            update = self.update
            if self.state["state"] != "ready" or path is None or not path.is_file() or not update:
                raise UpdateError("Download and verify the update before installing it.")
            base = path.parent.resolve()
            assets = list(update.get("assets") or [])
            if not assets:
                raise UpdateError("The update asset verification information is missing.")
        for asset in assets:
            name = asset.get("name")
            expected = asset.get("sha256")
            if not isinstance(name, str) or not isinstance(expected, str):
                raise UpdateError("The update asset verification information is missing.")
            asset_path = base / name
            try:
                if asset_path.resolve().parent != base or not asset_path.is_file():
                    raise UpdateError(f"The downloaded update file {name} is missing.")
                digest = hashlib.sha256()
                with asset_path.open("rb") as source:
                    for chunk in iter(lambda: source.read(4 * 1024 * 1024), b""):
                        digest.update(chunk)
            except OSError as exc:
                raise UpdateError(f"Could not verify the downloaded update file {name}.") from exc
            if digest.hexdigest() != expected:
                raise UpdateError(f"The downloaded update file {name} failed its SHA-256 check.")
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        flags = (breakaway | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                 | getattr(subprocess, "DETACHED_PROCESS", 0))
        args = {"cwd": str(path.parent), "close_fds": True}
        if os.name == "nt":
            args["creationflags"] = flags
            try:
                subprocess.Popen([str(path)], **args)
            except OSError as exc:
                if not breakaway:
                    raise UpdateError("Windows could not start the verified Recast installer.") from exc
                args["creationflags"] = flags & ~breakaway
                try:
                    subprocess.Popen([str(path)], **args)
                except OSError as fallback_exc:
                    raise UpdateError("Windows could not start the verified Recast installer.") from fallback_exc
        else:
            subprocess.Popen([str(path)], **args)
        return {"started": True, "filename": path.name}

