import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config as config_mod
from .runtime import COMMAND_FILE, DEBUG_FILE, LOG_FILE, SIGNALS_FILE, PID_FILE, STATE_DIR, STATE_FILE, running_pid

LABEL = "com.adgoolsb.nod"
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
APP = Path.home() / "Applications" / "Nod.app"
SETUP = Path(__file__).resolve().parent.parent / "setup.sh"


def _watched(engine, status, watch: list[str]) -> list[str]:
    names = watch or ["pitch", "yaw", "roll"] + sorted(engine.config.signal_names() - {"pitch", "yaw", "roll"})
    return [n for n in names if n in status.signals]


def _debug_line(engine, status, watch: list[str]) -> str:
    if not status.face:
        return "no face"
    if status.calibrating:
        return "calibrating"
    parts = [f"{n} {status.signals[n]:.2f}" for n in _watched(engine, status, watch)]
    flag = " PAUSED" if status.paused else ""
    return "  ".join(parts) + f"  | scroll {status.velocity.get('scroll_y', 0):+.0f}px/s{flag}"


def _draw_preview(cv2, frame, engine, status, window: str) -> None:
    img = cv2.flip(frame, 1)
    lines = []
    if status.error:
        lines.append(status.error[:80])
    if not status.face:
        lines.append("no face")
    elif status.calibrating:
        lines.append("calibrating, look at the screen")
    else:
        lines += [f"{n:>14} {status.signals[n]:+.2f}" for n in _watched(engine, status, [])]
        lines.append(f"scroll {status.velocity.get('scroll_y', 0):+.0f} px/s" + ("  PAUSED" if status.paused else ""))
        top = sorted(((v, k) for k, v in status.signals.items() if k not in ("pitch", "yaw", "roll")), reverse=True)[:6]
        lines.append("strongest face shapes:")
        lines += [f"{k:>18} {v:.2f}" for v, k in top]
    for i, line in enumerate(lines):
        y = 22 + i * 20
        cv2.putText(img, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (80, 255, 80), 1, cv2.LINE_AA)
    cv2.imshow(window, img)


def run(args) -> int:
    from .menubar import run_app

    if (pid := running_pid()) and pid != os.getpid():
        print(f"nod already running as pid {pid}", flush=True)
        return 0
    return run_app(args.config, _debug_line, _draw_preview)


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def start(restart: bool = False) -> int:
    if not APP.exists() or not PLIST.exists():
        print(f"nod is not installed on this machine; run {SETUP}")
        return 1
    _launchctl("enable", f"{DOMAIN}/{LABEL}")
    if _launchctl("print", f"{DOMAIN}/{LABEL}").returncode != 0:
        r = _launchctl("bootstrap", DOMAIN, str(PLIST))
        if r.returncode != 0:
            print(f"launchctl bootstrap failed: {r.stderr.strip()}")
            return 1
    if running_pid() and not restart:
        print(f"nod already running (pid {running_pid()})")
        return 0
    offset = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
    r = _launchctl("kickstart", *(["-k"] if restart else []), f"{DOMAIN}/{LABEL}")
    if r.returncode != 0:
        print(f"launchctl kickstart failed: {r.stderr.strip()}")
        return 1
    for i in range(600):
        time.sleep(0.1)
        if STATE_FILE.exists() and (pid := running_pid()):
            print(f"nod started (pid {pid}); log: {LOG_FILE}")
            return 0
        if i == 30:
            print("waiting for the camera (answer any Camera or Accessibility prompt for Nod)")
    print("nod did not finish starting. Log:")
    with LOG_FILE.open() as f:
        f.seek(offset)
        print(f.read())
    return 1


def _command(what: str) -> int:
    """Not SIGUSR1/2: starting the Tracker (AVFoundation + MediaPipe) on its thread resets both to SIG_IGN."""
    if not running_pid():
        print("nod is not running")
        return 1
    before = json.loads(STATE_FILE.read_text())["paused"] if what == "toggle" else None
    tmp = COMMAND_FILE.with_suffix(".tmp")
    tmp.write_text(what)
    tmp.rename(COMMAND_FILE)
    for _ in range(20):
        time.sleep(0.1)
        if not COMMAND_FILE.exists():
            break
    else:
        print(f"nod did not pick up {what!r}; check the menu bar icon")
        return 1
    if what == "toggle":
        for _ in range(50):
            time.sleep(0.1)
            if json.loads(STATE_FILE.read_text())["paused"] != before:
                break
        print("paused" if json.loads(STATE_FILE.read_text())["paused"] else "active")
    elif what == "recenter":
        print("recentering")
    return 0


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
    return 0


def status() -> int:
    pid = running_pid()
    if not pid:
        print("nod is not running")
        return 1
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    if not state:
        print(f"nod running (pid {pid}), camera not started; check the menu bar icon")
        return 0
    words = ["paused" if state.get("paused") else "active", "face seen" if state.get("face") else "no face"]
    if state.get("calibrating"):
        words.append("calibrating")
    if state.get("error"):
        words.append(f"error: {state['error']}")
    print(f"nod running (pid {pid}): " + ", ".join(words))
    return 0


def debug(signals: list[str]) -> int:
    if signals == ["off"]:
        DEBUG_FILE.unlink(missing_ok=True)
        SIGNALS_FILE.unlink(missing_ok=True)
        print("debug logging off")
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    DEBUG_FILE.write_text(json.dumps(signals))
    print(f"debug logging on ({', '.join(signals) or 'bound signals'}), 4 lines/s to {LOG_FILE}; `nod debug off` to stop")
    return 0


MEASURE_SIGNALS = [
    "winkLeft", "winkRight", "eyeClosedLeft", "eyeClosedRight", "eyeBlinkLeft", "eyeBlinkRight",
    "mouthSmileLeft", "mouthSmileRight", "mouthLeft", "mouthRight", "mouthPucker", "jawOpen",
    "browInnerUp", "cheekPuff", "pitch", "yaw", "roll",
]


def _say(text: str) -> None:
    subprocess.run(["say", text])


def _p80(values: list[float]) -> float:
    values = sorted(values)
    return values[int(0.8 * (len(values) - 1))] if values else float("nan")


def measure(steps: list[str], seconds: float, signals: list[str]) -> int:
    """Speak each step, record live signals, print the 80th percentile per step next to the resting value."""
    if not running_pid():
        print("nod is not running")
        return 1
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    was_paused = state.get("paused", False)
    _command("listen")
    if not was_paused:
        _command("toggle")
    SIGNALS_FILE.unlink(missing_ok=True)
    debug_was = DEBUG_FILE.read_text() if DEBUG_FILE.exists() else None
    DEBUG_FILE.write_text(json.dumps(signals))
    windows: list[tuple[str, float, float]] = []
    try:
        time.sleep(1.2)
        _say("Face the screen and relax")
        start = time.time()
        time.sleep(seconds)
        windows.append(("rest", start, time.time()))
        for step in steps:
            _say(step)
            start = time.time()
            time.sleep(seconds)
            windows.append((step, start, time.time()))
            _say("relax")
            start = time.time()
            time.sleep(seconds)
            windows.append(("rest", start, time.time()))
        _say("done")
    finally:
        if debug_was is None:
            DEBUG_FILE.unlink(missing_ok=True)
        else:
            DEBUG_FILE.write_text(debug_was)
        if not was_paused:
            _command("toggle")
        _command("unlisten")

    rows = [json.loads(line) for line in SIGNALS_FILE.read_text().splitlines()]
    SIGNALS_FILE.unlink()
    def window_values(name: str, sig: str) -> list[float]:
        return [r[sig] for r in rows for label, a, b in windows if label == name and a + 0.5 <= r["t"] <= b and sig in r]

    names = ["rest", *steps]
    width = max(len(n) for n in names) + 2
    print(f"{'signal':<16}" + "".join(f"{n:>{width}}" for n in names))
    for sig in signals:
        print(f"{sig:<16}" + "".join(f"{_p80(window_values(n, sig)):>{width}.2f}" for n in names))
    print(f"\n80th percentile per window, first 0.5 s of each skipped; {len(rows)} frames recorded")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="nod", description="Webcam face gestures to scroll, keys and clicks")
    sub = parser.add_subparsers(dest="cmd")
    run_p = sub.add_parser("run", help="run in the foreground (launchd does this)")
    run_p.add_argument("--config", type=Path, default=config_mod.DEFAULT_PATH)
    debug_p = sub.add_parser("debug", help="log live signal values: nod debug [signal ...] | nod debug off")
    debug_p.add_argument("signals", nargs="*")
    measure_p = sub.add_parser("measure", help='speak each step and tabulate signals: nod measure "wink right" "wink left"')
    measure_p.add_argument("steps", nargs="+")
    measure_p.add_argument("--seconds", type=float, default=3.0)
    measure_p.add_argument("--signals", default=",".join(MEASURE_SIGNALS))
    for name in ("start", "stop", "restart", "toggle", "recenter", "status", "log", "config"):
        sub.add_parser(name)
    args = parser.parse_args()

    match args.cmd:
        case "run":
            sys.exit(run(args))
        case "start" | None:
            sys.exit(start())
        case "restart":
            sys.exit(start(restart=True))
        case "stop":
            sys.exit(_signal(signal.SIGTERM, "stop"))
        case "toggle":
            sys.exit(_command("toggle"))
        case "recenter":
            sys.exit(_command("recenter"))
        case "status":
            sys.exit(status())
        case "debug":
            sys.exit(debug(args.signals))
        case "measure":
            sys.exit(measure(args.steps, args.seconds, [x for x in args.signals.split(",") if x]))
        case "log":
            os.execvp("tail", ["tail", "-n", "40", "-f", str(LOG_FILE)])
        case "config":
            print(config_mod.DEFAULT_PATH)
