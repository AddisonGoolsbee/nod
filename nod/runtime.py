import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import config as config_mod
from .engine import Engine, Status
from .output import Output
from .tracker import Tracker

STATE_DIR = Path.home() / ".cache" / "nod"
PID_FILE = STATE_DIR / "nod.pid"
STATE_FILE = STATE_DIR / "state.json"
BOOT_FILE = STATE_DIR / "boot"
DEBUG_FILE = STATE_DIR / "debug.json"
COMMAND_FILE = STATE_DIR / "command"
SIGNALS_FILE = STATE_DIR / "signals.jsonl"
LOG_FILE = Path.home() / "Library" / "Logs" / "nod.log"
LOG_LIMIT = 5_000_000
SOUNDS = {"paused": "/System/Library/Sounds/Bottle.aiff", "active": "/System/Library/Sounds/Pop.aiff"}


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def first_run_since_boot() -> bool:
    out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, check=True).stdout
    boot = re.search(r"sec = (\d+)", out).group(1)
    first = not BOOT_FILE.exists() or BOOT_FILE.read_text() != boot
    BOOT_FILE.write_text(boot)
    return first


def running_pid() -> int | None:
    try:
        pid = int(PID_FILE.read_text())
        os.kill(pid, 0)
        return pid
    except (FileNotFoundError, ValueError, ProcessLookupError):
        return None


class Runtime:
    """Camera, engine and config reload on a worker thread. The main thread owns the menu bar and preview."""

    def __init__(self, config_path: Path, debug_line) -> None:
        self.config_path = config_path
        self.engine = Engine(config_mod.load(config_path), Output())
        self.engine.paused = first_run_since_boot()
        self.debug_line = debug_line
        self.debug_watch: list[str] | None = None
        self.preview = False
        self.status = Status()
        self.frame = None
        self.failure: str | None = None
        self.crashed = False
        self.listening = False
        self._requests: list[str] = []
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def request(self, what: str) -> None:
        with self._lock:
            self._requests.append(what)

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        engine = self.engine
        tracker = None
        mtime = self.config_path.stat().st_mtime
        last_check = last_print = last_frame = 0.0
        last_state = None
        log(f"nod running, config {self.config_path}. Look at the screen normally while it calibrates.")
        try:
            settings = engine.config.settings
            tracker = Tracker(settings.camera, settings.width, settings.height)
            while True:
                with self._lock:
                    requests, self._requests = self._requests, []
                if "stop" in requests:
                    break
                for req in requests:
                    if req == "toggle":
                        engine.toggle()
                    elif req == "recenter":
                        engine.recenter()
                        log("recentering")
                    elif req in ("listen", "unlisten"):
                        self.listening = req == "listen"

                camera_on = not engine.paused or self.listening or any(t.action == "toggle" for t in engine.config.triggers)
                if camera_on != tracker.camera.running:
                    (tracker.camera.start if camera_on else tracker.camera.stop)()
                    log("camera on" if camera_on else "camera off")

                if (wait := last_frame + 1 / engine.config.settings.fps - time.monotonic()) > 0:
                    time.sleep(wait)
                last_frame = time.monotonic()
                if camera_on:
                    t, frame, raw = tracker.read()
                else:
                    t, frame, raw = last_frame, None, None

                if t - last_check > 1:
                    last_check = t
                    self.debug_watch = json.loads(DEBUG_FILE.read_text()) if DEBUG_FILE.exists() else None
                    new_mtime = self.config_path.stat().st_mtime
                    if new_mtime != mtime:
                        mtime = new_mtime
                        try:
                            engine.reconfigure(config_mod.load(self.config_path))
                            log("config reloaded")
                        except config_mod.ConfigError as e:
                            engine.disable(f"config error: {e}")
                            log(f"config error, all bindings off until fixed: {e}")

                status = engine.step(t, raw)
                self.status, self.frame = status, frame
                if status.calibrated:
                    log("calibrated")
                for name in status.fired:
                    log(f"fired {name}")

                state = {"paused": status.paused, "face": status.face, "calibrating": status.calibrating, "error": status.error}
                if state != last_state:
                    if last_state is not None and state["paused"] != last_state["paused"]:
                        log("paused" if state["paused"] else "resumed")
                        if engine.config.settings.sounds:
                            subprocess.Popen(["afplay", "-v", str(engine.config.settings.sound_volume), SOUNDS["paused" if state["paused"] else "active"]])
                    if state["error"] and (last_state is None or state["error"] != last_state["error"]):
                        log(state["error"])
                    STATE_FILE.write_text(json.dumps(state))
                    last_state = state

                if self.debug_watch is not None and status.signals:
                    with SIGNALS_FILE.open("a") as f:
                        f.write(json.dumps({"t": time.time(), **{k: round(v, 3) for k, v in status.signals.items()}}) + "\n")
                    if t - last_print > 0.25:
                        last_print = t
                        log(self.debug_line(engine, status, self.debug_watch))
        except SystemExit as e:
            self.failure = str(e)
            log(self.failure)
        except Exception as e:
            self.failure = f"{type(e).__name__}: {e}"
            self.crashed = True
            log(f"nod crashed: {self.failure}")
            raise
        finally:
            if tracker:
                tracker.close()
            STATE_FILE.unlink(missing_ok=True)
