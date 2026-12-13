import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"


class ConfigError(Exception):
    pass


_OPS: dict[str, Callable[[float, float], bool]] = {
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
}
_TERM = re.compile(r"^\s*([A-Za-z_]\w*)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass(frozen=True)
class Condition:
    text: str
    clauses: tuple[tuple[tuple[str, str, float], ...], ...]

    def __call__(self, signals: dict[str, float]) -> bool:
        return any(all(_OPS[op](signals[name], value) for name, op, value in clause) for clause in self.clauses)

    def names(self) -> set[str]:
        return {name for clause in self.clauses for name, _, _ in clause}


def parse_condition(text: str) -> Condition:
    clauses = []
    for part in re.split(r"\s+or\s+", text.strip()):
        terms = []
        for term in re.split(r"\s+and\s+", part):
            m = _TERM.match(term)
            if not m:
                raise ConfigError(f"cannot parse {term!r} in condition {text!r}; expected like 'jawOpen > 0.3'")
            terms.append((m[1], m[2], float(m[3])))
        clauses.append(tuple(terms))
    return Condition(text, tuple(clauses))


@dataclass(frozen=True)
class Settings:
    camera: int = 0
    width: int = 640
    height: int = 480
    fps: float = 10.0
    smoothing: float = 0.4
    calibrate_seconds: float = 1.0
    sounds: bool = True
    sound_volume: float = 1.0


@dataclass(frozen=True)
class Axis:
    name: str
    signal: str
    output: str
    when: Condition | None
    deadzone: float
    speed: float
    curve: float
    max_speed: float
    invert: bool
    relative: bool
    settle: float

    def velocity(self, value: float) -> float:
        excess = abs(value) - self.deadzone
        if excess <= 0:
            return 0.0
        v = min(self.max_speed, self.speed * excess**self.curve)
        v = v if value > 0 else -v
        return -v if self.invert else v


@dataclass(frozen=True)
class Trigger:
    name: str
    when: Condition
    hold: float
    cooldown: float
    repeat: float | None
    action: str
    keys: str | None
    button: str
    count: int
    amount: float
    hold_modifier: str | None


@dataclass(frozen=True)
class Config:
    path: Path
    settings: Settings
    axes: tuple[Axis, ...]
    triggers: tuple[Trigger, ...]

    def signal_names(self) -> set[str]:
        names = {a.signal for a in self.axes}
        for a in self.axes:
            if a.when:
                names |= a.when.names()
        for t in self.triggers:
            names |= t.when.names()
        return names


AXIS_OUTPUTS = {"scroll_y", "scroll_x"}
TRIGGER_ACTIONS = {"key", "click", "scroll_y", "scroll_x", "toggle", "recenter"}


def _check_keys(table: dict, allowed: set[str], where: str) -> None:
    unknown = set(table) - allowed
    if unknown:
        raise ConfigError(f"{where}: unknown option(s) {sorted(unknown)}; allowed: {sorted(allowed)}")


def _require(table: dict, key: str, where: str):
    if key not in table:
        raise ConfigError(f"{where}: missing required option {key!r}")
    return table[key]


def load(path: Path = DEFAULT_PATH) -> Config:
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e
    _check_keys(data, {"settings", "axis", "trigger"}, str(path))

    raw_settings = data.get("settings", {})
    _check_keys(raw_settings, set(Settings.__dataclass_fields__), "[settings]")
    settings = Settings(**raw_settings)
    if settings.fps <= 0:
        raise ConfigError("[settings] fps must be positive")
    if not 0 < settings.smoothing <= 1:
        raise ConfigError("[settings] smoothing must be in (0, 1]")
    if settings.sound_volume <= 0:
        raise ConfigError("[settings] sound_volume must be positive")

    axes = []
    for i, a in enumerate(data.get("axis", [])):
        where = f"[[axis]] #{i + 1} {a.get('name', '')}".strip()
        _check_keys(a, {"name", "signal", "output", "when", "deadzone", "speed", "curve", "max_speed", "invert", "relative", "settle"}, where)
        output = _require(a, "output", where)
        if output not in AXIS_OUTPUTS:
            raise ConfigError(f"{where}: output must be one of {sorted(AXIS_OUTPUTS)}")
        axes.append(
            Axis(
                name=a.get("name", f"axis{i + 1}"),
                signal=_require(a, "signal", where),
                output=output,
                when=parse_condition(a["when"]) if "when" in a else None,
                deadzone=float(a.get("deadzone", 5.0)),
                speed=float(a.get("speed", 40.0)),
                curve=float(a.get("curve", 1.3)),
                max_speed=float(a.get("max_speed", 3000.0)),
                invert=bool(a.get("invert", False)),
                relative=bool(a.get("relative", False)),
                settle=float(a.get("settle", 0.15)),
            )
        )

    triggers = []
    for i, t in enumerate(data.get("trigger", [])):
        where = f"[[trigger]] #{i + 1} {t.get('name', '')}".strip()
        _check_keys(t, {"name", "when", "hold", "cooldown", "repeat", "action", "keys", "button", "count", "amount", "hold_modifier"}, where)
        action = _require(t, "action", where)
        if action not in TRIGGER_ACTIONS:
            raise ConfigError(f"{where}: action must be one of {sorted(TRIGGER_ACTIONS)}")
        if "hold_modifier" in t and action != "key":
            raise ConfigError(f"{where}: hold_modifier only works with action 'key'")
        if action == "key" and "keys" not in t:
            raise ConfigError(f"{where}: action 'key' needs keys, e.g. keys = \"cmd+shift+4\"")
        if action in {"scroll_y", "scroll_x"} and "amount" not in t:
            raise ConfigError(f"{where}: action {action!r} needs amount in pixels")
        button = t.get("button", "left")
        if button not in {"left", "right", "middle"}:
            raise ConfigError(f"{where}: button must be left, right or middle")
        triggers.append(
            Trigger(
                name=t.get("name", f"trigger{i + 1}"),
                when=parse_condition(_require(t, "when", where)),
                hold=float(t.get("hold", 0.3)),
                cooldown=float(t.get("cooldown", 0.5)),
                repeat=float(t["repeat"]) if "repeat" in t else None,
                action=action,
                keys=t.get("keys"),
                button=button,
                count=int(t.get("count", 1)),
                amount=float(t.get("amount", 0)),
                hold_modifier=t.get("hold_modifier"),
            )
        )

    return Config(path, settings, tuple(axes), tuple(triggers))
