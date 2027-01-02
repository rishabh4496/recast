"""Recast's local web server. Run it with `python -m server`."""
import os
import shutil
import subprocess
from pathlib import Path

for _thread_env in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")
os.environ.setdefault("KMP_BLOCKTIME", "0")
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

VERSION = "1.1.0"
ROOT = Path(__file__).resolve().parent.parent


def is_standalone() -> bool:
    return os.environ.get("RECAST_STANDALONE", "").strip().lower() in {"1", "true", "yes", "on"}


def commit():
    """The commit this copy is on: short name, title and time. None when git cannot tell."""
    try:
        found = subprocess.run([shutil.which("git") or "git", "log", "-1", "--format=%h%n%cI%n%s"], cwd=ROOT,
                               capture_output=True, encoding="utf-8", errors="replace", timeout=10, check=True)
        short, date, title = found.stdout.strip().split("\n", 2)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return {"hash": short, "date": date, "title": title}


def data_folder():
    """Settings, face sets, results and logs."""
    return Path(os.environ.get("RECAST_DATA") or ROOT / "data")
