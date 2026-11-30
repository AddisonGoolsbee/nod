import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config as config_mod

STATE_DIR = Path.home() / ".cache" / "nod"
PID_FILE = STATE_DIR / "nod.pid"
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = Path.home() / "Library" / "Logs" / "nod.log"
APP = Path.home() / "Applications" / "Nod.app"
SOUNDS = {"paused": "/System/Library/Sounds/Bottle.aiff", "active": "/System/Library/Sounds/Pop.aiff"}


def running_pid() -> int | None:
    try:
        pid = int(PID_FILE.read_text())
        os.kill(pid, 0)
        return pid
    except (FileNotFoundError, ValueError, ProcessLookupError):
        return None


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def run(args) -> int:
    import cv2

    from .engine import Engine
    from .output import Output, accessibility_trusted
    from .tracker import Tracker

    if (pid := running_pid()) and pid != os.getpid():
        log(f"nod already running as pid {pid}")
        return 1
    if not accessibility_trusted():
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        log("Accessibility permission missing: enable Nod in System Settings > Privacy & Security > Accessibility, then nod start")
        return 1

    cfg = config_mod.load(args.config)
    engine = Engine(cfg, Output())
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.unlink(missing_ok=True)
    PID_FILE.write_text(str(os.getpid()))
    tracker = None

    requests: list[str] = []
    signal.signal(signal.SIGUSR1, lambda *_: requests.append("toggle"))
    signal.signal(signal.SIGUSR2, lambda *_: requests.append("recenter"))
    signal.signal(signal.SIGTERM, lambda *_: requests.append("stop"))

    mtime = args.config.stat().st_mtime
    last_check = last_print = last_frame = 0.0
    last_state = None
    log(f"nod running, config {args.config}. Look at the screen normally while it calibrates.")
    try:
        tracker = Tracker(cfg.settings.camera, cfg.settings.width, cfg.settings.height)
        while "stop" not in requests:
            if (wait := last_frame + 1 / engine.config.settings.fps - time.monotonic()) > 0:
                time.sleep(wait)
            last_frame = time.monotonic()
            t, frame, raw = tracker.read()
            while requests and requests[0] != "stop":
                req = requests.pop(0)
                if req == "toggle":
                    engine.toggle()
                else:
                    engine.recenter()
                    log("recentering")

            if t - last_check > 1:
                last_check = t
                new_mtime = args.config.stat().st_mtime
                if new_mtime != mtime:
                    mtime = new_mtime
                    try:
                        engine.reconfigure(config_mod.load(args.config))
                        log("config reloaded")
                    except config_mod.ConfigError as e:
                        engine.disable(f"config error: {e}")
                        log(f"config error, all bindings off until fixed: {e}")

            status = engine.step(t, raw)
            if status.calibrated:
                log("calibrated")
            for name in status.fired:
                log(f"fired {name}")

            state = {
                "paused": status.paused,
                "face": status.face,
                "calibrating": status.calibrating,
                "error": status.error,
            }
            if state != last_state:
                if last_state is not None and state["paused"] != last_state["paused"]:
                    log("paused" if state["paused"] else "resumed")
                    if engine.config.settings.sounds:
                        subprocess.Popen(["afplay", SOUNDS["paused" if state["paused"] else "active"]])
                if state["error"] and (last_state is None or state["error"] != last_state["error"]):
                    log(state["error"])
                STATE_FILE.write_text(json.dumps(state))
                last_state = state

            if args.debug and t - last_print > 0.25:
                last_print = t
                log(_debug_line(engine, status))
            if args.preview:
                _draw_preview(cv2, frame, engine, status)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    finally:
        if tracker:
            tracker.close()
        if running_pid() == os.getpid():
            PID_FILE.unlink()
        STATE_FILE.unlink(missing_ok=True)
        log("nod stopped")
    return 0


WATCH: list[str] = []


def _watched(engine, status) -> list[str]:
    names = WATCH or ["pitch", "yaw", "roll"] + sorted(engine.config.signal_names() - {"pitch", "yaw", "roll"})
    return [n for n in names if n in status.signals]


def _debug_line(engine, status) -> str:
    if not status.face:
        return "no face"
    if status.calibrating:
        return "calibrating"
    parts = [f"{n} {status.signals[n]:.2f}" for n in _watched(engine, status)]
    v = status.velocity.get("scroll_y", 0)
    flag = " PAUSED" if status.paused else ""
    return "  ".join(parts) + f"  | scroll {v:+.0f}px/s{flag}"


def _draw_preview(cv2, frame, engine, status) -> None:
    img = cv2.flip(frame, 1)
    lines = []
    if status.error:
        lines.append(status.error[:80])
    if not status.face:
        lines.append("no face")
    elif status.calibrating:
        lines.append("calibrating, look at the screen")
    else:
        lines += [f"{n:>14} {status.signals[n]:+.2f}" for n in _watched(engine, status)]
        lines.append(f"scroll {status.velocity.get('scroll_y', 0):+.0f} px/s" + ("  PAUSED" if status.paused else ""))
        top = sorted(
            ((v, k) for k, v in status.signals.items() if k not in ("pitch", "yaw", "roll")), reverse=True
        )[:6]
        lines.append("strongest face shapes:")
        lines += [f"{k:>18} {v:.2f}" for v, k in top]
    for i, line in enumerate(lines):
        y = 22 + i * 20
        cv2.putText(img, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (80, 255, 80), 1, cv2.LINE_AA)
    cv2.imshow("nod (q to quit)", img)


def start(args) -> int:
    if pid := running_pid():
        print(f"nod already running (pid {pid})")
        return 0
    if not APP.exists():
        print(f"{APP} missing; build it with {Path(__file__).resolve().parent.parent / 'app' / 'build.sh'}")
        return 1
    extra = ["run", "--config", str(args.config)] + (["--preview"] if args.preview else []) + (["--debug"] if args.debug else [])
    if args.watch:
        extra += ["--watch", args.watch]
    offset = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
    subprocess.run(["open", "-g", "-n", "-a", str(APP), "--args", *extra], check=True)
    told = False
    for i in range(600):
        time.sleep(0.1)
        if STATE_FILE.exists() and (pid := running_pid()):
            print(f"nod started (pid {pid}); log: {LOG_FILE}")
            return 0
        if i > 20 and not running_pid():
            break
        if i == 30 and not told:
            told = True
            print("waiting for the camera to start (answer the Camera prompt for Nod if one is showing)")
    print("nod did not start. Log:")
    if LOG_FILE.exists():
        with LOG_FILE.open() as f:
            f.seek(offset)
            print(f.read())
    return 1


def _signal(sig, what: str) -> int:
    pid = running_pid()
    if not pid:
        print("nod is not running")
        return 1
    os.kill(pid, sig)
    if what == "stop":
        for _ in range(50):
            time.sleep(0.1)
            if not running_pid():
                print("nod stopped")
                return 0
        print(f"nod (pid {pid}) did not stop")
        return 1
    if what == "toggle":
        time.sleep(0.4)
        print("paused" if json.loads(STATE_FILE.read_text())["paused"] else "active")
    else:
        print(what)
    return 0


def status(args) -> int:
    pid = running_pid()
    if not pid:
        print("nod is not running")
        return 1
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    words = ["paused" if state.get("paused") else "active", "face seen" if state.get("face") else "no face"]
    if state.get("calibrating"):
        words.append("calibrating")
    if state.get("error"):
        words.append(f"error: {state['error']}")
    print(f"nod running (pid {pid}): " + ", ".join(words))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="nod", description="Webcam head and face gestures to scroll, keys and clicks")
    sub = parser.add_subparsers(dest="cmd")
    for name in ("run", "start", "restart"):
        p = sub.add_parser(name)
        p.add_argument("--config", type=Path, default=config_mod.DEFAULT_PATH)
        p.add_argument("--preview", action="store_true", help="show the camera with live signal values")
        p.add_argument("--debug", action="store_true", help="print live signal values")
        p.add_argument("--watch", default="", help="comma separated signals to show in --debug and --preview")
    for name in ("stop", "toggle", "recenter", "status", "log", "config"):
        sub.add_parser(name)
    args = parser.parse_args()

    match args.cmd:
        case "run":
            WATCH.extend(n.strip() for n in args.watch.split(",") if n.strip())
            sys.exit(run(args))
        case "start" | None:
            if args.cmd is None:
                args = parser.parse_args(["start"])
            sys.exit(start(args))
        case "restart":
            if running_pid():
                _signal(signal.SIGTERM, "stop")
            sys.exit(start(args))
        case "stop":
            sys.exit(_signal(signal.SIGTERM, "stop"))
        case "toggle":
            sys.exit(_signal(signal.SIGUSR1, "toggle"))
        case "recenter":
            sys.exit(_signal(signal.SIGUSR2, "recentering"))
        case "status":
            sys.exit(status(args))
        case "log":
            os.execvp("tail", ["tail", "-n", "40", "-f", str(LOG_FILE)])
        case "config":
            print(config_mod.DEFAULT_PATH)
