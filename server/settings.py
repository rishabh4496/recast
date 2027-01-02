"""What Recast remembers between starts: app settings and saved presets, as JSON files."""
import json
import os
import tempfile
import threading
import uuid
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, ValidationInfo, field_validator

from .options import SwapOptions


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 2  # of the defaults that a saved file was made with
    threads: Annotated[int, Field(ge=1, le=8)] = 3
    keep_models: bool = True  # faster next swap, but the graphics memory stays in use
    output_dir: str = ""  # empty: data/output
    engine: Literal["cuda", "tensorrt"] = "cuda"  # tensorrt: the optional faster engine, once installed; applies after a restart
    precision: Literal["mixed", "fp32", "fp16"] = "mixed"  # of the faster engine
    converter_profile: Literal["a", "b", "c"] = "a"
    auto_convert: bool = True  # after a swap, convert the video with that profile and delete the unconverted one

    @field_validator("output_dir")
    @classmethod
    def full_path(cls, value, info: ValidationInfo):
        value = value.strip().strip('"')
        if value.replace("/", "\\").startswith("\\\\") or PureWindowsPath(value).drive.startswith("\\\\"):
            raise ValueError("Network folders cannot be used for results")
        if value and not Path(value).is_absolute():
            raise ValueError("Give the whole folder path, for example D:\\Videos\\Recast")
        data = (info.context or {}).get("data")
        if value and data:
            try:
                root = Path(data).resolve()
                output = Path(value).resolve()
            except OSError as exc:
                raise ValueError("Choose a valid local folder for results") from exc
            try:
                inside = output.relative_to(root)
            except ValueError:
                pass
            else:
                if inside.parts != ("output",):
                    raise ValueError("Choose a folder outside Recast's data folder")
        return value


def accepted_settings(found: dict, folder: Path):
    """The settings this version accepts, one key at a time. A key it rejects gets its default; the others are kept.
    Returns (settings, names of the rejected keys)."""
    values, rejected = {}, []
    for key, value in found.items():
        try:
            AppSettings.model_validate({**values, key: value}, context={"data": folder})
        except ValidationError:
            rejected.append(key)
        else:
            values[key] = value
    return AppSettings.model_validate(values, context={"data": folder}), rejected


class PresetData(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    emoji: Annotated[str, Field(max_length=16)] = "🎛️"
    options: SwapOptions


class Preset(PresetData):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)


def write_json(path: Path, data):
    """Never leaves a half-written file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=1))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path: Path, fallback):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return fallback


def read_saved(path: Path, fallback):
    """(value, broken). A missing file is not broken. A file that cannot be read gives the fallback and broken=True."""
    try:
        return json.loads(path.read_text("utf-8")), False
    except FileNotFoundError:
        return fallback, False
    except (OSError, ValueError):
        return fallback, True


def keep_copy(path: Path):
    """Copies a saved file that could not be fully used to <name>.damaged.json, before a save replaces it."""
    try:
        path.with_name(f"{path.stem}.damaged{path.suffix}").write_bytes(path.read_bytes())
    except OSError:
        pass


def tensorrt_ready() -> bool:
    """Return whether this checkout has a completed TensorRT RTX install."""
    root = Path(__file__).resolve().parent.parent
    package_dir = os.environ.get("RECAST_TRT_PACKAGE_DIR")
    target = Path(os.path.abspath(package_dir)) if package_dir else root / "app" / "optional" / "tensorrt-rtx"
    try:
        from .setup import tensorrt_satisfied
        return tensorrt_satisfied(target)
    except Exception:
        # Setup can be unavailable in stripped-down/embedded installs. The
        # success marker is the conservative fallback those installs provide.
        try:
            return (target / ".recast-setup-tensorrt.json").is_file()
        except OSError:
            return False


class Store:
    def __init__(self, folder: Path):
        self.folder, self.lock = folder, threading.Lock()
        settings_path = folder / "settings.json"
        found, broken = read_saved(settings_path, {})
        if not isinstance(found, dict):
            found, broken = {}, True
        # Fresh installs and older settings without an engine choice use the
        # bundled faster engine when it is ready. Explicit saved choices stay.
        if "engine" not in found and tensorrt_ready():
            found = {**found, "engine": "tensorrt"}
        # a file of before: its 2 threads were the default then, and are not now
        if "version" not in found and found.get("threads") == 2:
            found = {**found, "threads": 3}
        # One value this version rejects must not reset every other setting: only that key gets its default.
        self.settings, rejected = accepted_settings(found, folder)
        if broken or rejected:
            keep_copy(settings_path)    # the next save replaces the file; its values stay in settings.damaged.json
        self.presets = []
        self.unread = []    # presets this version cannot read (made by another version): kept in the file, as they are
        presets_path = folder / "presets.json"
        saved, broken = read_saved(presets_path, [])
        if not isinstance(saved, list):
            saved, broken = [], True
        for item in saved:
            try:
                self.presets.append(TypeAdapter(Preset).validate_python(item))
            except ValidationError:
                self.unread.append(item)
        if broken or self.unread:
            keep_copy(presets_path)     # a damaged file is copied aside before the next save can replace it

    @property
    def output(self):
        return Path(self.settings.output_dir) if self.settings.output_dir else self.folder / "output"

    def change(self, patch: dict):
        with self.lock:
            settings = AppSettings.model_validate({**self.settings.model_dump(), **patch}, context={"data": self.folder})
            if settings.output_dir:
                Path(settings.output_dir).mkdir(parents=True, exist_ok=True)
            write_json(self.folder / "settings.json", settings.model_dump())
            self.settings = settings
            return settings

    def _save_presets(self, presets):
        write_json(self.folder / "presets.json", [preset.model_dump() for preset in presets] + self.unread)
        self.presets = presets

    def update_presets(self, update):
        """Changes the preset list in one step, under the lock. `update(current)` gets a copy of the list and returns the new
        list, or None to keep it as it is. Nothing else can change the list between the read and the write."""
        with self.lock:
            new = update(list(self.presets))
            if new is not None:
                self._save_presets(list(new))

    def put_preset(self, data: PresetData, key=None):
        """Add a preset, or replace the one with id `key`."""
        with self.lock:
            if key is not None and not any(p.id == key for p in self.presets):
                raise KeyError(key)
            preset = Preset(**data.model_dump(), **({"id": key} if key else {}))
            self._save_presets([preset if p.id == key else p for p in self.presets] if key else [*self.presets, preset])
            return preset

    def delete_preset(self, key):
        with self.lock:
            self._save_presets([preset for preset in self.presets if preset.id != key])
