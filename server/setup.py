"""Install only the Recast files that changed."""

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
TORCH_LINE = "torch==2.13.0 torchvision==0.28.0"
TORCH_INDEX = "https://download.pytorch.org/whl/cu126"
TORCH_MINIMUM_FREE = 12 * 1024 ** 3  # the 2.6 GB wheel needs room for unpacking and installation
INSIGHTFACE_WHEELS = {
    (3, 10): "app/vendor/insightface-0.7.3-cp310-cp310-win_amd64.whl",
    (3, 12): "app/vendor/insightface-0.7.3-cp312-cp312-win_amd64.whl",
}


def insightface_wheel(version=None):
    """Return the vendored wheel for this interpreter, or None when unsupported."""
    if version is None:
        version = sys.version_info[:2]
    return INSIGHTFACE_WHEELS.get(tuple(version[:2]))


RUNTIME_MARKER = ".recast-python312.json"
# The optional faster engine (TensorRT RTX). Its own folder, so app/env and its onnxruntime are never touched.
TENSORRT_STEP = "TensorRT RTX"
TENSORRT_DIR = "app/optional/tensorrt-rtx"
TENSORRT_MINIMUM_FREE = 1024 ** 3  # about 0.2 GB of downloads, plus room to unpack
TENSORRT_PACKAGES = [  # --no-deps: every dependency is listed here, numpy comes from app/env
    "onnxconverter-common==1.16.0",
    "tensorrt-rtx-cu12-libs==1.8.2.18",
    "tensorrt-rtx-cu12-bindings==1.8.2.18",
]
STANDARD_MODELS = [
    "hyperswap_zero_256.onnx",
    "GPEN-BFR-256.onnx",
    "GPEN-BFR-1024.onnx",
    "xseg.onnx",
    "xseg_2.onnx",
    "hrffa.onnx",
    "buffalo_l/1k3d68.onnx",
    "buffalo_l/2d106det.onnx",
    "buffalo_l/det_10g.onnx",
    "buffalo_l/genderage.onnx",
    "buffalo_l/w600k_r50.onnx",
]
TEXT_SUFFIXES = {
    ".css", ".html", ".js", ".json", ".md", ".py", ".svg", ".ts", ".tsx",
    ".txt", ".webmanifest", ".xml", ".yaml", ".yml",
}
NETWORK_FAILURE = re.compile(
    r"network|fetch failed|econnreset|econnrefused|eai_again|enotfound|"
    r"etimedout|timed out|socket hang up|connection reset|temporary failure|"
    r"certificate|tls handshake|unable to connect",
    re.IGNORECASE,
)


class SetupFailure(Exception):
    """A setup command or check did not finish successfully."""

    def __init__(self, message, tail=None):
        super().__init__(message)
        self.tail = tail or []


class Screen:
    """Keep setup progress output small and easy for Pinokio to read."""

    def _print(self, text):
        try:
            print(text, flush=True)
        except UnicodeEncodeError:
            encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            print(text.encode(encoding, errors="replace").decode(encoding), flush=True)

    def begin(self, steps):
        self._print(f"Setup   {len(steps)} steps")

    def start(self, step):
        self._print(f"→ {step}")

    def running(self, step, line):
        """A line from the command that runs now. It is in the log; plain output leaves it out."""

    def output(self, step, line):
        line = line.replace("Error:", "error:").strip()
        self._print(f"  {step}   {line}")

    def finish(self, step, state, seconds, note=""):
        mark = "✔" if state in ("done", "unchanged") else "✖"
        detail = note or ("nothing changed" if state == "unchanged" else f"{seconds:.1f} s")
        self._print(f"{mark} {step}   {detail}")

    def end(self, ok, seconds):
        mark = "✔" if ok else "✖"
        label = "Setup complete" if ok else "Setup stopped"
        self._print(f"{mark} {label}   {seconds:.1f} s")


@dataclass
class CommandResult:
    code: int
    lines: list


@dataclass
class Step:
    name: str
    fingerprint: str
    stamp: Path
    target: Path
    minimum_free: int
    already_right: object
    action: object
    verify: object


def python_version():
    """Return the Python version that affects installed wheels."""
    return ".".join(str(part) for part in sys.version_info[:3])


def pip_install():
    """Pinokio has uv, which is much faster. Without it pip does the same."""
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", sys.executable]
    if importlib.util.find_spec("pip") is None:
        raise SetupFailure("pip is not available in this Python environment and uv was not found.")
    return [sys.executable, "-m", "pip", "install"]


def _normalise_text(data):
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def fingerprint(root, files, extra=()):
    """Hash named files and values, ignoring text line-ending changes."""
    root = Path(root)
    digest = hashlib.sha256()
    for value in extra:
        digest.update(b"value\0")
        digest.update(str(value).encode("utf-8"))
        digest.update(b"\0")
    for relative in sorted(set(str(path).replace("\\", "/") for path in files)):
        path = root / Path(relative)
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        if not path.is_file():
            digest.update(b"missing\0")
            continue
        data = path.read_bytes()
        if path.suffix.lower() in TEXT_SUFFIXES:
            data = _normalise_text(data)
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest()


def _walk_files(root, directory):
    """List files below one explicitly selected source directory."""
    folder = Path(root) / directory
    if not folder.is_dir():
        return []
    return [path.relative_to(root).as_posix() for path in folder.rglob("*") if path.is_file()]


def build_inputs(root):
    """List the source files Vite and TypeScript read for a page build."""
    root = Path(root)
    web = root / "web"
    files = _walk_files(root, "web/src") + _walk_files(root, "web/public")
    files.append("web/index.html")
    for pattern in ("package.json", "package-lock.json", "vite.config.*", "tsconfig*.json"):
        files.extend(path.relative_to(root).as_posix() for path in web.glob(pattern) if path.is_file())
    return files


def model_inputs(root):
    """List code that selects and prepares standard models."""
    files = [
        "app/roop/core.py",
        "app/roop/blend.py",
        "app/roop/model_files.py",
        "server/options.py",
    ]
    files.extend(path for path in _walk_files(root, "app/roop/processors") if Path(path).suffix == ".py")
    return files


def standard_models_exist(root):
    models = Path(root) / "app/models"
    return all((models / name).is_file() for name in STANDARD_MODELS)


def npm_packages_satisfy(root):
    """Check npm's installed lock summary without walking node_modules."""
    web = Path(root) / "web"
    try:
        package = json.loads((web / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((web / "package-lock.json").read_text(encoding="utf-8"))
        installed = json.loads((web / "node_modules/.package-lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    lock_root = lock.get("packages", {}).get("", {})
    if lock.get("lockfileVersion") != installed.get("lockfileVersion"):
        return False
    for name in ("name", "dependencies", "devDependencies"):
        if package.get(name, {}) != lock_root.get(name, {}):
            return False
    expected = lock.get("packages", {})
    actual = installed.get("packages", {})
    if not expected or not actual:
        return False
    for name, metadata in expected.items():
        if not name:
            continue
        found = actual.get(name)
        if found is None:
            if metadata.get("optional"):
                continue
            return False
        for field in ("version", "resolved", "integrity"):
            if metadata.get(field) != found.get(field):
                return False
    return True


def _stamp_fingerprint(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")).get("fingerprint")
    except (OSError, ValueError, AttributeError):
        return None


def write_stamp(path, fingerprint_value):
    """Write a complete stamp in one rename, so interruptions leave no false stamp."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps({"fingerprint": fingerprint_value}, separators=(",", ":")),
        encoding="utf-8",
        newline="\n",
    )
    os.replace(temporary, path)


def package_version(name):
    """Read a package version without importing the package."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _version_key(value):
    parts = re.findall(r"\d+|[A-Za-z]+", str(value).lower())
    result = [(0, int(part)) if part.isdigit() else (1, part) for part in parts]
    while result and result[-1] == (0, 0):
        result.pop()
    return tuple(result)


def _requirement_satisfied(installed, specifiers):
    for item in specifiers.split(","):
        item = item.strip()
        if not item:
            continue
        match = re.fullmatch(r"(===|==|!=|~=|>=|<=|>|<)\s*([A-Za-z0-9_.+!-]+)", item)
        if not match:
            return False
        operator, wanted = match.groups()
        actual_key = _version_key(installed)
        wanted_key = _version_key(wanted)
        if operator in ("==", "===") and str(installed).lower() != wanted.lower():
            return False
        if operator == "!=" and str(installed).lower() == wanted.lower():
            return False
        if operator == ">=" and actual_key < wanted_key:
            return False
        if operator == "<=" and actual_key > wanted_key:
            return False
        if operator == ">" and actual_key <= wanted_key:
            return False
        if operator == "<" and actual_key >= wanted_key:
            return False
        if operator == "~=":
            release = re.match(r"\d+(?:\.\d+)*", wanted)
            if not release:
                return False
            parts = [int(part) for part in release.group().split(".")]
            if len(parts) < 2 or actual_key < wanted_key:
                return False
            upper_parts = [parts[0] + 1] if len(parts) == 2 else [*parts[:-2], parts[-2] + 1]
            upper = ".".join(map(str, upper_parts))
            if actual_key >= _version_key(upper):
                return False
    return True


def _marker_applies(marker, runtime_version):
    match = re.fullmatch(
        r"python_version\s*(==|!=|<=|>=|<|>)\s*['\"](\d+\.\d+)['\"]",
        marker.strip(),
    )
    if not match:
        raise ValueError(f"Unsupported Python requirement marker: {marker}")
    current = tuple(runtime_version[:2])
    wanted = tuple(int(part) for part in match.group(2).split("."))
    operator = match.group(1)
    return {
        "==": current == wanted,
        "!=": current != wanted,
        "<": current < wanted,
        "<=": current <= wanted,
        ">": current > wanted,
        ">=": current >= wanted,
    }[operator]


def requirement_lines(root, runtime_version=None):
    """Read active package names and bounds from the two requirements files."""
    runtime_version = tuple((runtime_version or sys.version_info)[:2])
    requirements = []
    for name in ("app/requirements-engine.txt", "server/requirements.txt"):
        for line in (Path(root) / name).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            requirement, has_marker, marker = line.partition(";")
            if has_marker and not _marker_applies(marker, runtime_version):
                continue
            match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^]]+\])?\s*(.*)$", requirement)
            if match:
                requirements.append((match.group(1), match.group(2).strip()))
    return requirements


def python_packages_satisfy(root, kind):
    """Check installed distribution metadata for one Python setup step."""
    if kind == "torch":
        torch = package_version("torch") or ""
        torchvision = package_version("torchvision") or ""
        # Setup installs these exact CUDA 12.6 wheels. A CPU wheel or another
        # CUDA build has the same public version but cannot satisfy this step.
        return torch == "2.13.0+cu126" and torchvision == "0.28.0+cu126"
    wheel = insightface_wheel()
    if not wheel or not (Path(root) / wheel).is_file():
        return False
    for name, specifiers in requirement_lines(root):
        installed = package_version(name)
        if installed is None or not _requirement_satisfied(installed, specifiers):
            return False
    return package_version("insightface") == "0.7.3"


def _execute(command, cwd, on_line=None):
    """Run one command without a shell and keep its combined output."""
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
            bufsize=1,
            **NO_WINDOW,
        )
        try:
            lines = []
            for output in process.stdout:
                line = output.rstrip("\r\n")
                lines.append(line)
                if on_line:
                    on_line(line)
            code = process.wait()
        except KeyboardInterrupt:
            process.terminate()
            process.wait()
            raise
        return CommandResult(code, lines)
    except OSError as exc:
        lines = [f"Could not start command: {exc}"]
        if on_line:
            on_line(lines[0])
        return CommandResult(127, lines)


def _nearest_existing(path):
    path = Path(path)
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def _canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def tensorrt_satisfied(target, runtime_version=None):
    """True when every optional package is in the folder, at its pinned version."""
    if not Path(target).is_dir():
        return False
    if os.name == "nt":
        major, minor = tuple((runtime_version or sys.version_info)[:2])
        extension = Path(target) / "tensorrt_rtx_bindings" / f"tensorrt_rtx.cp{major}{minor}-win_amd64.pyd"
        if not extension.is_file():
            return False
    found = {}
    try:
        for dist in importlib.metadata.distributions(path=[str(target)]):
            name = dist.metadata["Name"] if dist.metadata is not None else None
            if not name:
                continue
            found[_canonical(name)] = dist.version
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return False
    for requirement in TENSORRT_PACKAGES:
        name, _, version = requirement.partition("==")
        if _canonical(name) not in found or (version and found[_canonical(name)] != version):
            return False
    return True


def remove_tensorrt(root):
    """Delete the optional faster engine. Recast's own engine is not touched."""
    target = Path(root) / TENSORRT_DIR
    if not target.exists():
        print(f"✔ {TENSORRT_STEP} is not installed", flush=True)
        return 0
    quarantine = None
    try:
        quarantine = Path(tempfile.mkdtemp(prefix=".recast-tensorrt-remove-", dir=target.parent))
        quarantine.rmdir()
        os.replace(target, quarantine)
    except OSError:
        if quarantine is not None:
            try:
                quarantine.rmdir()
            except OSError:
                pass
        print(f"Error: {TENSORRT_STEP} files are in use. Stop the faster engine and try again.", flush=True)
        return 1
    try:
        shutil.rmtree(quarantine)
    except OSError:
        print(f"Error: {TENSORRT_STEP} was detached, but locked files remain in {quarantine}. Close Recast and remove that folder.", flush=True)
        return 1
    print(f"✔ {TENSORRT_STEP} removed", flush=True)
    return 0


def write_runtime_marker(root, runtime_version=None):
    """Mark only a successfully configured Python 3.12 environment as launchable."""
    path = Path(root) / "app/env" / RUNTIME_MARKER
    version = tuple((runtime_version or sys.version_info)[:2])
    if version != (3, 12):
        path.unlink(missing_ok=True)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"python": "3.12"}, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)
    return True


class Setup:
    """Plan, run, and stamp the package, page, and model setup steps."""

    def __init__(self, root, screen=None, executor=None, node_ver=None):
        self.root = Path(root)
        self.screen = screen or Screen()
        self.executor = executor or _execute
        self.node_ver = node_ver
        self.log = None
        self.last_tail = []
        self.now = None     # the step that runs
        self.tensorrt = False  # True: install or repair the optional faster engine

    def _log_command(self, command, cwd):
        if self.log:
            self.log.write("$ " + subprocess.list2cmdline(command) + "\n")
            self.log.flush()

        def log_line(line):
            if self.log:
                self.log.write(line + "\n")
                self.log.flush()
            if self.now:
                self.screen.running(self.now, line)

        if self.executor is _execute:
            result = self.executor(command, cwd, log_line)
        else:
            result = self.executor(command, cwd)
            for line in result.lines:
                log_line(line)
        return result

    def _commands(self, name, commands):
        for command, cwd in commands:
            result = self._log_command(command, cwd)
            if result.code and name in ("Python packages", "Page packages", TENSORRT_STEP) and NETWORK_FAILURE.search("\n".join(result.lines)):
                result = self._log_command(command, cwd)
            if result.code:
                self.last_tail = result.lines[-25:]
                raise SetupFailure(f"{name} could not be completed.", self.last_tail)

    def _space(self, target, minimum):
        location = _nearest_existing(target)
        free = shutil.disk_usage(location).free
        if free < minimum:
            gib = minimum / (1024 ** 3)
            available = free / (1024 ** 3)
            raise SetupFailure(f"Not enough free disk space for this step ({available:.1f} GiB free; {gib:.1f} GiB needed).")

    def _apply(self, step, force=False):
        started = time.monotonic()
        self.now = step.name
        self.screen.start(step.name)
        if not force and _stamp_fingerprint(step.stamp) == step.fingerprint and step.verify():
            self.screen.finish(step.name, "unchanged", time.monotonic() - started)
            return False
        if not force and step.already_right():
            if not step.verify():
                raise SetupFailure(f"{step.name} did not pass its readiness check.")
            write_stamp(step.stamp, step.fingerprint)
            self.screen.finish(step.name, "unchanged", time.monotonic() - started)
            return False
        try:
            if step.name != TENSORRT_STEP:
                step.stamp.unlink(missing_ok=True)
            self._space(step.target, step.minimum_free)
            step.action()
            if not step.verify():
                raise SetupFailure(f"{step.name} did not pass its readiness check.", self.last_tail)
            write_stamp(step.stamp, step.fingerprint)
        except BaseException:
            if step.name != TENSORRT_STEP:
                step.stamp.unlink(missing_ok=True)
            raise
        self.screen.finish(step.name, "done", time.monotonic() - started)
        return True

    def _node_version(self):
        if self.node_ver is None:
            executable = shutil.which("node")
            if not executable:
                raise SetupFailure("Node.js was not found on PATH.")
            result = self._log_command([executable, "--version"], self.root)
            if result.code or not "\n".join(result.lines).strip():
                raise SetupFailure("Node.js did not report its version.", result.lines)
            self.node_ver = "\n".join(result.lines).strip()
        return self.node_ver

    def preflight(self):
        """Check local prerequisites before Pinokio replaces the current environment."""
        wheel_312 = self.root / INSIGHTFACE_WHEELS[(3, 12)]
        if not insightface_wheel() and not wheel_312.is_file():
            raise SetupFailure("Install preflight requires Python 3.10/3.12 or the vendored Python 3.12 InsightFace wheel.")
        self._space(self.root / "app/env", TORCH_MINIMUM_FREE)
        node_version = self._node_version()
        match = re.match(r"v?(\d+)(?:\.|$)", node_version)
        if not match or int(match.group(1)) < 22:
            raise SetupFailure("Node.js 22 or newer is required.")
        if not shutil.which("npm"):
            raise SetupFailure("npm was not found on PATH.")
        if not shutil.which("ffmpeg"):
            raise SetupFailure("ffmpeg was not found on PATH.")

    def _steps(self):
        version = python_version()
        wheel = insightface_wheel()
        if not wheel:
            raise SetupFailure("Recast setup supports Python 3.10 for migration and Python 3.12 for normal use.")
        web = self.root / "web"
        env = self.root / "app/env"
        models = self.root / "app/models"
        node_ver = self._node_version()
        page_package_inputs = ["web/package-lock.json", "web/package.json"]
        build_files = build_inputs(self.root)
        py_fingerprint = fingerprint(self.root, [wheel, "app/requirements-engine.txt", "server/requirements.txt"], (version,))
        return [
            Step(
                "PyTorch",
                fingerprint(self.root, [], (TORCH_LINE, TORCH_INDEX, version)),
                env / ".recast-setup-torch.json",
                env,
                TORCH_MINIMUM_FREE,
                lambda: python_packages_satisfy(self.root, "torch"),
                lambda: self._commands("Python packages", [(pip_install() + ["torch==2.13.0", "torchvision==0.28.0", "--index-url", TORCH_INDEX], self.root)]),
                lambda: python_packages_satisfy(self.root, "torch"),
            ),
            Step(
                "Python packages",
                py_fingerprint,
                env / ".recast-setup-python.json",
                env,
                2 * 1024 ** 3,
                lambda: python_packages_satisfy(self.root, "packages"),
                lambda: self._commands("Python packages", [(pip_install() + [wheel, "-r", "app/requirements-engine.txt", "-r", "server/requirements.txt"], self.root)]),
                lambda: python_packages_satisfy(self.root, "packages"),
            ),
            Step(
                "Page packages",
                fingerprint(self.root, page_package_inputs, (node_ver,)),
                web / "node_modules/.recast-setup-packages.json",
                web / "node_modules",
                1024 ** 3,
                lambda: npm_packages_satisfy(self.root),
                lambda: self._commands("Page packages", [([shutil.which("npm") or "npm", "ci", "--no-audit", "--no-fund"], web)]),
                lambda: npm_packages_satisfy(self.root),
            ),
            Step(
                "Page build",
                fingerprint(self.root, build_files, (node_ver,)),
                web / "dist/.recast-setup-build.json",
                web / "dist",
                1024 ** 3,
                lambda: False,
                lambda: self._commands("Page build", [([shutil.which("npm") or "npm", "run", "build"], web)]),
                lambda: (web / "dist/index.html").is_file(),
            ),
            Step(
                "Models and engine",
                fingerprint(self.root, model_inputs(self.root)),
                models / ".recast-setup-models.json",
                models,
                3 * 1024 ** 3,
                lambda: False,
                lambda: self._commands("Models and engine", [([sys.executable, "-m", "server", "--prepare"], self.root)]),
                lambda: standard_models_exist(self.root),
            ),
        ]

    def _tensorrt_step(self):
        target = self.root / TENSORRT_DIR

        def install():
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".recast-tensorrt-update-", dir=target.parent))
            pending = staging / "next"
            previous = staging / "previous"
            pending.mkdir()
            committed = False
            try:
                command = pip_install() + ["--no-deps", "--target", str(pending), *TENSORRT_PACKAGES]
                self._commands(TENSORRT_STEP, [(command, self.root)])
                if not tensorrt_satisfied(pending):
                    raise SetupFailure(f"{TENSORRT_STEP} did not pass its readiness check.", self.last_tail)
                moved_old = False
                if target.exists():
                    os.replace(target, previous)
                    moved_old = True
                try:
                    os.replace(pending, target)
                    if moved_old and (previous / "cache").is_dir():
                        cache_dest = target / "cache"
                        if cache_dest.is_dir():
                            shutil.rmtree(cache_dest)
                        elif cache_dest.exists():
                            cache_dest.unlink()
                        os.replace(previous / "cache", cache_dest)
                    committed = True
                except BaseException:
                    if not pending.exists() and target.exists():
                        os.replace(target, pending)
                    if moved_old and previous.exists() and not target.exists():
                        os.replace(previous, target)
                    raise
            except OSError as exc:
                raise SetupFailure(f"{TENSORRT_STEP} files are in use or could not be updated. Stop the faster engine and try again.") from exc
            finally:
                if committed or not previous.exists():
                    shutil.rmtree(staging, ignore_errors=True)

        return Step(
            TENSORRT_STEP,
            fingerprint(self.root, [], (*TENSORRT_PACKAGES, python_version())),
            target / ".recast-setup-tensorrt.json",
            target,
            TENSORRT_MINIMUM_FREE,
            lambda: tensorrt_satisfied(target),
            install,
            lambda: tensorrt_satisfied(target),
        )

    def _rotate_log(self):
        folder = self.root / "data/logs"
        name = "setup"
        if self.tensorrt and os.environ.get("RECAST_DATA"):
            from . import is_standalone
            data = Path(os.environ["RECAST_DATA"])
            # The standalone installer owns setup.log. Keep its history intact.
            if is_standalone() or data != self.root / "data":
                name = "faster-setup"
            folder = data / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        current = folder / f"{name}.log"
        previous = folder / f"{name}.previous.log"
        if current.exists():
            os.replace(current, previous)
        self.log = current.open("w", encoding="utf-8", newline="\n")

    def _revision(self):
        result = self._log_command([shutil.which("git") or "git", "rev-parse", "HEAD"], self.root)
        return result.lines[-1].strip() if result.code == 0 and result.lines else None

    def _show_new_commits(self, prior_revision, revision):
        if not prior_revision or not revision or prior_revision == revision:
            return
        result = self._log_command(
            [shutil.which("git") or "git", "log", "--format=%s", f"{prior_revision}..{revision}"],
            self.root,
        )
        if result.code:
            return
        subjects = result.lines
        for subject in subjects[:12]:
            self.screen.output("New commits", subject)
        if len(subjects) > 12:
            self.screen.output("New commits", f"and {len(subjects) - 12} more")

    def run(self, all_steps=False):
        started = time.monotonic()
        try:
            self._rotate_log()
            state_path = self.root / "app/env/.recast-setup-state.json"
            runtime_path = self.root / "app/env" / RUNTIME_MARKER
            tensorrt_only = self.tensorrt and not all_steps
            previous_state_path = state_path.with_name(".recast-setup-state.previous.json")
            old_state = {}
            if tensorrt_only:
                # Optional engine maintenance must not hide the working app if
                # the TensorRT download fails. It never changes app/env.
                steps = [self._tensorrt_step()]
                revision = None
            else:
                runtime_path.unlink(missing_ok=True)
                try:
                    old_state = json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    try:
                        old_state = json.loads(previous_state_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        old_state = {}
                # Keep the previous revision for the update summary, but do not let
                # Pinokio launch this environment if the new setup fails midway.
                state_path.unlink(missing_ok=True)
                previous_state_path.unlink(missing_ok=True)
                revision = self._revision()
                steps = self._steps()
                if self.tensorrt or (self.root / TENSORRT_DIR).is_dir():
                    steps.append(self._tensorrt_step())
            self.screen.begin([step.name for step in steps])
            if not tensorrt_only:
                self._show_new_commits(old_state.get("revision"), revision)
            python_changed = False
            for index, step in enumerate(steps):
                force = all_steps or (step.name == "Models and engine" and python_changed)
                if step.name == TENSORRT_STEP and not self.tensorrt:
                    # Updates never fail for an optional part: the main app still works without it.
                    try:
                        self._apply(step, force)
                    except SetupFailure:
                        self.screen.output(step.name, "not updated this time; Recast still works without it")
                    continue
                changed = self._apply(step, force)
                if index < 2 and changed:
                    python_changed = True
            if not tensorrt_only:
                state_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = state_path.with_name(state_path.name + ".tmp")
                temporary.write_text(json.dumps({"revision": revision}, separators=(",", ":")), encoding="utf-8", newline="\n")
                os.replace(temporary, state_path)
                write_runtime_marker(self.root)
            self.screen.end(True, time.monotonic() - started)
            return 0
        except KeyboardInterrupt:
            self.screen.end(False, time.monotonic() - started)
            print("Error: Setup was interrupted.", flush=True)
            return 1
        except SetupFailure as exc:
            for line in exc.tail[-25:]:
                self.screen.output("Command", line)
            self.screen.end(False, time.monotonic() - started)
            message = str(exc).replace("Error:", "error:").replace("\n", " ").strip()
            print(f"Error: {message}", flush=True)
            return 1
        except Exception as exc:
            self.screen.end(False, time.monotonic() - started)
            message = str(exc).replace("Error:", "error:").replace("\n", " ").strip()
            print(f"Error: Setup could not finish: {message}", flush=True)
            return 1
        finally:
            if self.log:
                self.log.close()


def choose_screen(root, title):
    """The moving panel in a real terminal, else plain lines."""
    try:
        from .progress import Panel
        panel = Panel(root, title)
        return panel if panel.live else Screen()
    except Exception:   # a nicer picture is never worth a failed setup
        return Screen()


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Set up only the parts of Recast that changed.")
    parser.add_argument("--all", action="store_true", help="repair every setup step")
    parser.add_argument("--preflight", action="store_true", help="check local install requirements without changing files")
    parser.add_argument("--tensorrt", action="store_true", help="install or repair the optional faster engine")
    parser.add_argument("--remove-tensorrt", action="store_true", help="delete the optional faster engine")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent.parent
    if args.remove_tensorrt:
        return remove_tensorrt(root)
    if args.preflight:
        try:
            Setup(root).preflight()
        except SetupFailure as exc:
            print(f"Error: {exc}", flush=True)
            return 1
        print("✔ Install preflight passed.", flush=True)
        return 0
    runtime = tuple(int(part) for part in python_version().split(".")[:2])
    if runtime != (3, 12) and not args.tensorrt:
        print(
            f"This setup is running under Python {runtime[0]}.{runtime[1]}. "
            "Recast's normal install uses Python 3.12. In Pinokio, click "
            "Install Python 3.12 to rebuild the app environment.",
            flush=True,
        )
        return 0
    fresh = not (root / "web/dist/index.html").is_file()
    title = "Installing Recast" if args.all or fresh else "Updating Recast"
    runner = Setup(root, choose_screen(root, title))
    runner.tensorrt = args.tensorrt
    return runner.run(args.all)


if __name__ == "__main__":
    sys.exit(main())
