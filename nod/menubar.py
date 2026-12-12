import os
import signal
import subprocess
import time
from pathlib import Path

import AppKit
import objc
from Foundation import NSObject, NSTimer
from PyObjCTools import AppHelper

from . import config as config_mod
from .output import accessibility_trusted
from .runtime import COMMAND_FILE, LOG_FILE, LOG_LIMIT, PID_FILE, STATE_DIR, Runtime, log

LABEL = "com.adgoolsb.nod"
DOMAIN = f"gui/{os.getuid()}"
PREVIEW_WINDOW = "nod preview"
PRIVACY_URLS = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "camera": "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera",
}
ICONS = {
    "active": "face.smiling",
    "paused": "pause.circle",
    "noface": "face.dashed",
    "starting": "ellipsis.circle",
    "problem": "exclamationmark.triangle",
}


def login_enabled() -> bool:
    out = subprocess.run(["launchctl", "print-disabled", DOMAIN], capture_output=True, text=True).stdout
    return f'"{LABEL}" => disabled' not in out and f'"{LABEL}" => true' not in out


class Controller:
    def __init__(self, config_path: Path, debug_line, draw_preview) -> None:
        self.config_path = config_path
        self.debug_line = debug_line
        self.draw_preview = draw_preview
        self.runtime: Runtime | None = None
        self.problem: str | None = None
        self.fix: str | None = None
        self.quitting = False
        self.exit_code: int | None = None
        self._prompted = False
        self._attempted = False

    def tick(self) -> None:
        if COMMAND_FILE.exists():
            command = COMMAND_FILE.read_text().strip()
            COMMAND_FILE.unlink()
            self.request(command)
        if self.quitting and (self.runtime is None or not self.runtime.thread.is_alive()):
            self.exit_code = 0 if self.exit_code is None else self.exit_code
            return
        if self.runtime is None:
            if self.quitting or self._attempted:
                return
            if not accessibility_trusted():
                if not self._prompted:
                    from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

                    AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
                    log("waiting for Accessibility permission for Nod")
                    self._prompted = True
                self.problem, self.fix = "Needs Accessibility permission", "accessibility"
                return
            self._attempted = True
            self.start_runtime()
        elif not self.runtime.thread.is_alive() and self.problem is None:
            if self.runtime.crashed:
                self.exit_code = 1
                return
            self.problem = self.runtime.failure or "stopped"
            self.fix = "camera" if "Camera" in self.problem else None

    def start_runtime(self) -> None:
        self.problem = self.fix = None
        try:
            self.runtime = Runtime(self.config_path, self.debug_line)
        except config_mod.ConfigError as e:
            self.problem = f"Config error: {e}"
            log(self.problem)
            return
        self.runtime.start()

    def retry(self) -> None:
        if self.runtime is None or not self.runtime.thread.is_alive():
            self.runtime = None
            self._attempted = True
            self.start_runtime()

    def request(self, what: str) -> None:
        log(f"request {what}")
        if what == "stop":
            self.quit()
        elif self.runtime and self.runtime.thread.is_alive():
            self.runtime.request(what)

    def quit(self) -> None:
        self.quitting = True
        if self.runtime:
            self.runtime.request("stop")

    def state(self) -> tuple[str, str]:
        if self.problem:
            return "problem", self.problem
        if self.runtime is None:
            return "starting", "Starting"
        s = self.runtime.status
        if s.error:
            return "problem", s.error
        if s.paused:
            return "paused", "Paused"
        if not s.face:
            return "noface", "Active, no face in view"
        if s.calibrating:
            return "starting", "Calibrating"
        return "active", "Active"


class Menubar(NSObject):
    def initWithController_(self, controller):
        self = objc.super(Menubar, self).init()
        self.c = controller
        self.item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        self.menu = AppKit.NSMenu.alloc().init()
        self.menu.setAutoenablesItems_(False)
        self.state_item = self._add("Starting", None)
        self.state_item.setEnabled_(False)
        self.fix_item = self._add("Open Privacy Settings", "openPrivacy:")
        self.retry_item = self._add("Retry", "retry:")
        self.menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self.toggle_item = self._add("Pause", "toggle:")
        self.recenter_item = self._add("Recenter Head", "recenter:")
        self.preview_item = self._add("Show Camera Preview", "preview:")
        self.menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self._add("Edit Gestures…", "editConfig:")
        self._add("Open Log", "openLog:")
        self.login_item = self._add("Start at Login", "login:")
        self.menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self._add("Quit nod", "quit:")
        self.item.setMenu_(self.menu)
        self.menu.setDelegate_(self)
        self._login = login_enabled()
        self._icon = None
        self._last_ui = 0.0
        self.refresh()
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.1, self, "tick:", None, True)
        return self

    @objc.python_method
    def _add(self, title, action):
        item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
        if action:
            item.setTarget_(self)
        self.menu.addItem_(item)
        return item

    def tick_(self, _timer):
        c = self.c
        c.tick()
        if c.exit_code is not None:
            self._close_preview()
            # AppHelper.stopEventLoop() terminates with exit(0), so launchd would never restart a crash.
            app = AppKit.NSApplication.sharedApplication()
            app.stop_(None)
            wake = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                AppKit.NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0
            )
            app.postEvent_atStart_(wake, True)
            return
        if c.runtime and c.runtime.preview:
            self._show_preview()
        if time.monotonic() - self._last_ui > 0.5:
            self.refresh()

    def refresh(self):
        self._last_ui = time.monotonic()
        kind, text = self.c.state()
        if kind != self._icon:
            image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(ICONS[kind], "nod")
            image.setTemplate_(True)
            self.item.button().setImage_(image)
            self._icon = kind
        self.state_item.setTitle_(f"nod: {text}"[:90])
        running = self.c.runtime is not None and self.c.runtime.thread.is_alive()
        self.fix_item.setHidden_(self.c.fix is None)
        self.retry_item.setHidden_(running or self.c.problem is None or self.c.fix == "accessibility")
        paused = running and self.c.runtime.status.paused
        self.toggle_item.setTitle_("Resume" if paused else "Pause")
        for item in (self.toggle_item, self.recenter_item, self.preview_item):
            item.setEnabled_(running)
        self.preview_item.setState_(AppKit.NSControlStateValueOn if running and self.c.runtime.preview else AppKit.NSControlStateValueOff)
        self.login_item.setState_(AppKit.NSControlStateValueOn if self._login else AppKit.NSControlStateValueOff)

    def menuWillOpen_(self, _menu):
        self._login = login_enabled()
        self.refresh()

    def _show_preview(self):
        import cv2

        rt = self.c.runtime
        if rt.frame is None:
            return
        self.c.draw_preview(cv2, rt.frame, rt.engine, rt.status, PREVIEW_WINDOW)
        cv2.waitKey(1)
        if cv2.getWindowProperty(PREVIEW_WINDOW, cv2.WND_PROP_VISIBLE) < 1:
            rt.preview = False
            self.refresh()

    def _close_preview(self):
        import cv2

        try:
            cv2.destroyWindow(PREVIEW_WINDOW)
            cv2.waitKey(1)
        except cv2.error:
            pass

    def toggle_(self, _):
        self.c.request("toggle")
        AppHelper.callLater(0.3, self.refresh)

    def recenter_(self, _):
        self.c.request("recenter")

    def preview_(self, _):
        rt = self.c.runtime
        rt.preview = not rt.preview
        if not rt.preview:
            self._close_preview()
        self.refresh()

    def retry_(self, _):
        self.c.retry()
        self.refresh()

    def openPrivacy_(self, _):
        subprocess.Popen(["open", PRIVACY_URLS[self.c.fix]])

    def editConfig_(self, _):
        subprocess.Popen(["open", "-t", str(self.c.config_path)])

    def openLog_(self, _):
        subprocess.Popen(["open", "-a", "Console", str(LOG_FILE)])

    def login_(self, _):
        subprocess.run(["launchctl", "disable" if self._login else "enable", f"{DOMAIN}/{LABEL}"])
        self._login = login_enabled()
        self.refresh()

    def quit_(self, _):
        self.c.quit()


def run_app(config_path: Path, debug_line, draw_preview) -> int:
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_LIMIT:
        os.truncate(LOG_FILE, 0)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))
    controller = Controller(config_path, debug_line, draw_preview)
    COMMAND_FILE.unlink(missing_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: controller.request("stop"))
    activity = AppKit.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        AppKit.NSActivityUserInitiatedAllowingIdleSystemSleep | AppKit.NSActivityLatencyCritical, "nod turns live camera gestures into scrolling"
    )
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    bar = Menubar.alloc().initWithController_(controller)
    try:
        AppHelper.runEventLoop(installInterrupt=False)
    finally:
        if int(PID_FILE.read_text() or 0) == os.getpid():
            PID_FILE.unlink()
        log("nod stopped")
    del bar
    AppKit.NSProcessInfo.processInfo().endActivity_(activity)
    return controller.exit_code or 0
