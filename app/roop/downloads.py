"""Download files without importing the inference engine."""
import os
import shutil
import threading
import time
import urllib.request
from typing import List

from tqdm import tqdm


class DownloadStopped(Exception):
    """A listener asked the current download to stop."""


class OfflineModeError(OSError):
    """A requested model is missing while network access is disabled."""


def is_offline_mode() -> bool:
    return os.environ.get("RECAST_OFFLINE", "").strip().lower() in {"1", "true", "yes", "on"}


download_listeners = []
_download_locks = {}
_download_locks_guard = threading.Lock()
_active_downloads = set()
_active_downloads_lock = threading.Lock()


def active_downloads():
    """Paths whose .part files are owned by a running downloader."""
    with _active_downloads_lock:
        return set(_active_downloads)


def _download_lock(path):
    path = os.path.normcase(os.path.abspath(path))
    with _download_locks_guard:
        return _download_locks.setdefault(path, threading.Lock())


def _notify_download(path, received, total, state):
    for listener in tuple(download_listeners):
        listener(path, received, total, state)


def conditional_download(download_directory_path: str, urls: List[str], names: List[str] = None) -> None:
    """Fetch what is missing. `names` are the file names to use instead of the ones in the links."""
    os.makedirs(download_directory_path, exist_ok=True)
    for i, url in enumerate(urls):
        download_file_path = os.path.join(download_directory_path, names[i] if names else os.path.basename(url))
        if not os.path.exists(download_file_path):
            _download_file(url, download_file_path)


def _download_file(url: str, destination: str) -> None:
    """Write to .part and rename only after the download is complete."""
    destination = os.path.abspath(destination)
    part_path = f"{destination}.part"
    with _download_lock(destination):
        if os.path.isfile(destination):
            return
        if is_offline_mode():
            raise OfflineModeError(f"Offline mode: cannot download {os.path.basename(destination)}")
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with _active_downloads_lock:
            _active_downloads.add(destination)
        listeners = tuple(download_listeners)
        received, total = 0, 0
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                total = int(response.headers.get("Content-Length") or 0)
                if total and shutil.disk_usage(os.path.dirname(destination)).free < total + 200 * 1024 ** 2:
                    raise OSError("There is not enough free disk space for this model download.")
                progress = None
                if listeners:
                    _notify_download(destination, received, total, "running")
                else:
                    progress = tqdm(total=total or None, desc=f"Downloading {os.path.basename(destination)}",
                                    unit="B", unit_scale=True, unit_divisor=1024)
                last_notice = time.monotonic()
                try:
                    with open(part_path, "wb") as part:
                        while chunk := response.read(1024 * 1024):
                            part.write(chunk)
                            received += len(chunk)
                            if progress is not None:
                                progress.update(len(chunk))
                            elif time.monotonic() - last_notice >= 0.2:
                                _notify_download(destination, received, total, "running")
                                last_notice = time.monotonic()
                finally:
                    if progress is not None:
                        progress.close()
            if total and received != total:
                raise IOError(f"Incomplete download: received {received} of {total} bytes.")
            os.replace(part_path, destination)
            if listeners:
                _notify_download(destination, received, total, "done")
        except BaseException:
            if os.path.exists(part_path):
                os.remove(part_path)
            if listeners:
                try:
                    _notify_download(destination, received, total, "failed")
                except Exception:
                    pass
            raise
        finally:
            with _active_downloads_lock:
                _active_downloads.discard(destination)
