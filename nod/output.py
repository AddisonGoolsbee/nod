import threading
import time

import AppKit
import Quartz
from ApplicationServices import AXIsProcessTrusted
from pynput import keyboard, mouse

_MODIFIERS = {
    "cmd": keyboard.Key.cmd,
    "command": keyboard.Key.cmd,
    "shift": keyboard.Key.shift,
    "ctrl": keyboard.Key.ctrl,
    "control": keyboard.Key.ctrl,
    "alt": keyboard.Key.alt,
    "option": keyboard.Key.alt,
    "opt": keyboard.Key.alt,
}


def parse_keys(combo: str) -> tuple[list, object]:
    parts = [p.strip().lower() for p in combo.split("+")]
    *mods, last = parts
    try:
        modifiers = [_MODIFIERS[m] for m in mods]
    except KeyError as e:
        raise ValueError(f"unknown modifier {e.args[0]!r} in {combo!r}; use {sorted(_MODIFIERS)}") from None
    if len(last) == 1:
        return modifiers, last
    key = getattr(keyboard.Key, last.replace("pagedown", "page_down").replace("pageup", "page_up"), None)
    if key is None:
        names = sorted(k.name for k in keyboard.Key)
        raise ValueError(f"unknown key {last!r} in {combo!r}; use a single character or one of {names}")
    return modifiers, key


def point_at_focused_window() -> None:
    """Scroll goes to the window under the pointer; move the pointer onto the focused app's front window if it isn't there."""
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if front is None:
        return
    pid = front.processIdentifier()
    cursor = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    windows = [w for w in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) if w.get("kCGWindowLayer") == 0]

    def contains(w, x, y):
        b = w["kCGWindowBounds"]
        return b["X"] <= x < b["X"] + b["Width"] and b["Y"] <= y < b["Y"] + b["Height"]

    under = next((w for w in windows if contains(w, cursor.x, cursor.y)), None)
    if under is not None and under["kCGWindowOwnerPID"] == pid:
        return
    target = next(
        (w["kCGWindowBounds"] for w in windows if w["kCGWindowOwnerPID"] == pid and w["kCGWindowBounds"]["Width"] > 50 and w["kCGWindowBounds"]["Height"] > 50),
        None,
    )
    if target is not None:
        Quartz.CGWarpMouseCursorPosition((target["X"] + target["Width"] / 2, target["Y"] + target["Height"] / 2))


def accessibility_trusted() -> bool:
    return bool(AXIsProcessTrusted())


class Output:
    SCROLL_HZ = 120
    STALE = 0.3
    EASE = 0.08

    def __init__(self) -> None:
        self._keyboard = keyboard.Controller()
        self._mouse = mouse.Controller()
        self._velocity = (0.0, 0.0)
        self._velocity_at = 0.0
        threading.Thread(target=self._scroll_loop, daemon=True).start()

    def set_velocity(self, vx: float, vy: float) -> None:
        """Pixels per second. Positive vy moves toward the end of the document, positive vx toward the right."""
        self._velocity = (vx, vy)
        self._velocity_at = time.monotonic()

    def scroll(self, dx: float, dy: float) -> None:
        self._post(int(dx), int(dy))

    def _scroll_loop(self) -> None:
        """Eases toward the camera-rate target velocity so 10 Hz steps become a smooth ramp."""
        period = 1 / self.SCROLL_HZ
        vx = vy = acc_x = acc_y = 0.0
        scrolling = False
        last = next_tick = time.monotonic()
        while True:
            next_tick += period
            if (delay := next_tick - time.monotonic()) > 0:
                time.sleep(delay)
            else:
                next_tick = time.monotonic()
            now = time.monotonic()
            dt, last = min(now - last, 0.05), now
            tx, ty = self._velocity if now - self._velocity_at <= self.STALE else (0.0, 0.0)
            k = min(1.0, dt / self.EASE)
            vx += (tx - vx) * k
            vy += (ty - vy) * k
            if tx == 0 and ty == 0 and abs(vx) < 5 and abs(vy) < 5:
                vx = vy = acc_x = acc_y = 0.0
                scrolling = False
                continue
            if not scrolling:
                scrolling = True
                point_at_focused_window()
            acc_x += vx * dt
            acc_y += vy * dt
            ix, iy = int(acc_x), int(acc_y)
            acc_x -= ix
            acc_y -= iy
            self._post(ix, iy)

    @staticmethod
    def _post(dx: int, dy: int) -> None:
        if dx or dy:
            event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 2, -dy, -dx)
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGScrollWheelEventIsContinuous, 1)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def key(self, combo: str) -> None:
        modifiers, key = parse_keys(combo)
        for m in modifiers:
            self._keyboard.press(m)
        try:
            self._keyboard.tap(key)
        finally:
            for m in reversed(modifiers):
                self._keyboard.release(m)

    def press(self, combo: str) -> None:
        modifiers, key = parse_keys(combo)
        for k in (*modifiers, key):
            self._keyboard.press(k)

    def release(self, combo: str) -> None:
        modifiers, key = parse_keys(combo)
        for k in (key, *reversed(modifiers)):
            self._keyboard.release(k)

    def click(self, button: str, count: int) -> None:
        self._mouse.click(getattr(mouse.Button, button), count)
