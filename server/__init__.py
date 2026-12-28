"""Recast's local web server. Run it with `python -m server`."""
import os
from pathlib import Path

VERSION = "0.3.0"
ROOT = Path(__file__).resolve().parent.parent


def data_folder():
    """Settings, face sets, results and logs."""
    return Path(os.environ.get("RECAST_DATA") or ROOT / "data")
