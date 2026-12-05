import statistics
from dataclasses import dataclass, field

from .config import Config, ConfigError, Trigger
from .output import parse_keys

POSE = ("pitch", "yaw", "roll")
EYES = ("earLeft", "earRight")


@dataclass
class _TriggerState:
    since: float | None = None
    fired_at: float | None = None
    last_fire: float = float("-inf")
    held: bool = False


@dataclass
class _AxisState:
    since: float | None = None
    reference: float | None = None


@dataclass
class Status:
    face: bool = False
    calibrating: bool = False
    calibrated: bool = False
    paused: bool = False
    error: str | None = None
    signals: dict[str, float] = field(default_factory=dict)
    velocity: dict[str, float] = field(default_factory=dict)
    fired: list[str] = field(default_factory=list)


class Engine:
    def __init__(self, config: Config, output) -> None:
        self.output = output
        self.paused = False
        self.error: str | None = None
        self._smoothed: dict[str, float] | None = None
        self._neutral: dict[str, float] | None = None
        self._calibration: list[dict[str, float]] = []
        self._calibration_start: float | None = None
        self._validated = False
        self.reconfigure(config)

    def reconfigure(self, config: Config) -> None:
        for t in config.triggers:
            for combo in filter(None, (t.keys, t.hold_modifier)):
                try:
                    parse_keys(combo)
                except ValueError as e:
                    raise ConfigError(f"[[trigger]] {t.name}: {e}") from None
        if hasattr(self, "config"):
            self.release_all()
        self.config = config
        self.error = None
        self._validated = False
        self._states = {t.name: _TriggerState() for t in config.triggers}
        self._axes = {a.name: _AxisState() for a in config.axes}

    def release_all(self) -> None:
        for trig in self.config.triggers:
            state = self._states[trig.name]
            if state.held:
                self.output.release(trig.hold_modifier)
                state.held = False

    def disable(self, error: str) -> None:
        self.release_all()
        self.error = error
        self.output.set_velocity(0, 0)

    def toggle(self) -> bool:
        self.release_all()
        self.paused = not self.paused
        self.output.set_velocity(0, 0)
        return self.paused

    def recenter(self) -> None:
        self._neutral = None
        self._calibration = []
        self._calibration_start = None

    def step(self, t: float, raw: dict[str, float] | None) -> Status:
        status = Status(paused=self.paused, error=self.error)

        if raw is None:
            self._smoothed = None
            self.release_all()
            for s in self._states.values():
                s.since = s.fired_at = None
            for s in self._axes.values():
                s.since = s.reference = None
            self.output.set_velocity(0, 0)
            return status
        status.face = True

        a = self.config.settings.smoothing
        if self._smoothed is None:
            self._smoothed = dict(raw)
        else:
            prev = self._smoothed
            self._smoothed = {k: a * v + (1 - a) * prev[k] for k, v in raw.items()}

        if self._neutral is None:
            if self._calibration_start is None:
                self._calibration_start = t
            self._calibration.append({k: raw[k] for k in POSE + EYES})
            if t - self._calibration_start < self.config.settings.calibrate_seconds:
                status.calibrating = True
                return status
            self._neutral = {k: statistics.median(c[k] for c in self._calibration) for k in POSE + EYES}
            status.calibrated = True

        signals = dict(self._smoothed)
        for k in POSE:
            signals[k] -= self._neutral[k]
        closed_l = min(1.0, max(0.0, 1 - signals["earLeft"] / self._neutral["earLeft"]))
        closed_r = min(1.0, max(0.0, 1 - signals["earRight"] / self._neutral["earRight"]))
        signals["eyeClosedLeft"], signals["eyeClosedRight"] = closed_l, closed_r
        signals["winkLeft"] = max(0.0, closed_l - closed_r)
        signals["winkRight"] = max(0.0, closed_r - closed_l)
        status.signals = signals

        if not self._validated:
            missing = self.config.signal_names() - signals.keys()
            if missing:
                self.disable(f"unknown signal(s) {sorted(missing)}; available: {sorted(signals)}")
            self._validated = True
        if self.error:
            status.error = self.error
            return status

        for trig in self.config.triggers:
            if self._update_trigger(trig, t, signals):
                status.fired.append(trig.name)
                self._fire(trig)
        status.paused = self.paused

        velocity = {"scroll_x": 0.0, "scroll_y": 0.0}
        for axis in self.config.axes:
            state = self._axes[axis.name]
            if self.paused or not (axis.when is None or axis.when(signals)):
                state.since = state.reference = None
                continue
            value = signals[axis.signal]
            if state.since is None:
                state.since = t
            if t - state.since < axis.settle:
                continue
            if axis.relative:
                if state.reference is None:
                    state.reference = value
                value -= state.reference
            velocity[axis.output] += axis.velocity(value)
        status.velocity = velocity
        self.output.set_velocity(velocity["scroll_x"], velocity["scroll_y"])
        return status

    def _update_trigger(self, trig: Trigger, t: float, signals: dict[str, float]) -> bool:
        state = self._states[trig.name]
        if not trig.when(signals):
            if state.held:
                self.output.release(trig.hold_modifier)
                state.held = False
            state.since = state.fired_at = None
            return False
        if state.since is None:
            state.since = t
        if self.paused and trig.action != "toggle":
            return False
        if t - state.since < trig.hold or t - state.last_fire < trig.cooldown:
            return False
        if state.fired_at is not None and (trig.repeat is None or t - state.fired_at < trig.repeat):
            return False
        state.fired_at = state.last_fire = t
        return True

    def _fire(self, trig: Trigger) -> None:
        match trig.action:
            case "key":
                state = self._states[trig.name]
                if trig.hold_modifier and not state.held:
                    self.output.press(trig.hold_modifier)
                    state.held = True
                self.output.key(trig.keys)
            case "click":
                self.output.click(trig.button, trig.count)
            case "scroll_y":
                self.output.scroll(0, trig.amount)
            case "scroll_x":
                self.output.scroll(trig.amount, 0)
            case "toggle":
                self.toggle()
            case "recenter":
                self.recenter()
