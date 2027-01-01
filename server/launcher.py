"""Local launcher actions. Only the desktop shell understands exit status 75."""
import os
import shutil
import threading
import traceback
import webbrowser

from fastapi import HTTPException

from . import is_standalone
from .repair import repair

ACTIONS = {
    "open_browser": ("Open in browser", None),
    "open_results": ("Open results", None),
    "open_data": ("Open data folder", None),
    "restart": ("Restart", "Restart Recast?"),
    "repair": ("Install again", "Check the runtime and download missing or damaged models?"),
    "reset": ("Reset", "Clear the fast model and TensorRT caches and restart? Your models and results are kept."),
}


def clear_caches(ctx):
    root = ctx.data.resolve()
    caches = [root / name for name in ("fast_models", "trt-cache")]
    models = ctx.app.state.models
    protected = (models.models_dir.resolve(), models._clip_base_path().resolve(), ctx.saved.output.resolve())
    for cache in caches:
        if cache.resolve() != cache or any(path.is_relative_to(cache) for path in protected):
            raise OSError("Unsafe cache location")
    for cache in caches:
        if cache.is_dir():
            shutil.rmtree(cache)


class Launcher:
    def __init__(self, ctx, terminal, engine_info):
        self.ctx, self.terminal, self.engine_info = ctx, terminal, engine_info
        self.lock = threading.Lock()
        self.writes = 0
        self.restarting = self.stopping = False

    def begin_write(self):
        # The event loop must never wait for cache deletion or model I/O.
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if self.stopping or self.restarting or self.ctx.app.state.models.repairing:
                return False
            self.writes += 1
            return True
        finally:
            self.lock.release()

    def end_write(self):
        with self.lock:
            self.writes -= 1

    def menu(self):
        standalone = is_standalone()
        actions = []
        for key, (label, confirm) in ACTIONS.items():
            enabled = standalone or key not in ("restart", "reset")
            if key == "repair" and self.ctx.app.state.models.repairing:
                enabled = False
            actions.append({"id": key, "label": label, "enabled": enabled, "confirm": confirm})
        return {"standalone": standalone, "actions": actions}

    def run(self, key):
        if key not in ACTIONS:
            raise HTTPException(404, "Unknown launcher action")
        if key in ("restart", "reset") and not is_standalone():
            raise HTTPException(403, "This action requires the standalone app")
        try:
            if key == "open_browser":
                url = self.terminal.browser_url
                if not url or not webbrowser.open(url):
                    return {"ok": False, "message": "Could not open the browser"}
            elif key in ("open_results", "open_data"):
                os.startfile(self.ctx.saved.output if key == "open_results" else self.ctx.data)
            else:
                return self._maintenance(key)
        except (OSError, AttributeError, webbrowser.Error):
            traceback.print_exc()
            return {"ok": False, "message": "That did not work. See the terminal log for details."}
        return {"ok": True, "message": None}

    def _maintenance(self, key):
        state, engine = self.ctx.app.state, self.ctx.engine
        models = state.models
        with models.lock, self.lock:
            busy = (self.writes or self.stopping or self.restarting or models.repairing or models.active_key or models.waiting
                    or engine.state == "starting"
                    or any(job.state in ("running", "queued") or getattr(job, "finishing", False)
                           for queue in (state.jobs, state.editor, state.converter, state.capture_jobs)
                           for job in list(queue.jobs.values())))
            if busy or not engine.lock.acquire(blocking=False):
                return {"ok": False, "message": "Wait for current work to finish and try again."}
            try:
                if key == "repair":
                    previous = engine.state, engine.message
                    engine.state, engine.message = "starting", "Checking the installation"
                    models.repairing = True
                    try:
                        self.ctx.publish({"type": "engine", "engine": self.engine_info()})
                        threading.Thread(target=self._repair, args=(previous,), name="repair", daemon=True).start()
                    except Exception:
                        models.repairing = False
                        engine.state, engine.message = previous
                        self.ctx.publish({"type": "engine", "engine": self.engine_info()})
                        raise
                    return {"ok": True, "message": "Checking the installation. Follow progress in the terminal."}
                if key == "reset":
                    clear_caches(self.ctx)
                self.restarting = True
                return {"ok": True, "message": "Restarting Recast"}
            finally:
                engine.lock.release()

    def _notice(self, message, level="info"):
        print(f"[repair] {message}", flush=True)
        self.terminal.notes.add(level, message)
        self.terminal.bell.set()

    def _repair(self, previous):
        engine, models = self.ctx.engine, self.ctx.app.state.models
        try:
            with engine.lock:
                repair(models, self._notice)
            if previous[0] == "error":
                self._notice("Starting the engine again")
                engine.start()
            self._notice("Installation checked. Recast is ready.", "good")
        except Exception as exc:
            traceback.print_exc()
            self._notice(f"Repair failed: {exc}", "bad")
        finally:
            with models.lock:
                # Keep the write gate closed across both engine lock handoffs,
                # including Engine.start() when retrying a failed startup.
                if engine.state == "starting":
                    engine.state, engine.message = previous
                with self.lock:
                    models.repairing = False
                self.ctx.publish({"type": "engine", "engine": self.engine_info()})
                models.snapshot_time = 0
                models._publish_locked(force=True)
