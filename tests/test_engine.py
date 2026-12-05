from pathlib import Path

import pytest

from nod.config import DEFAULT_PATH, ConfigError, load, parse_condition
from nod.engine import Engine


class FakeOutput:
    def __init__(self):
        self.scrolled = [0.0, 0.0]
        self.keys = []
        self.clicks = []

    def scroll(self, dx, dy):
        self.scrolled[0] += dx
        self.scrolled[1] += dy

    def set_velocity(self, vx, vy):
        self.scrolled[0] += vx * 0.05
        self.scrolled[1] += vy * 0.05

    def key(self, combo):
        self.keys.append(combo)

    def click(self, button, count):
        self.clicks.append((button, count))

    def press(self, combo):
        self.keys.append(f"down {combo}")

    def release(self, combo):
        self.keys.append(f"up {combo}")


def face(pitch=0.0, **shapes):
    s = {"pitch": pitch, "yaw": 0.0, "roll": 0.0, "earLeft": 0.3, "earRight": 0.3, "jawOpen": 0.0, "browInnerUp": 0.0, "mouthPucker": 0.0}
    s.update(shapes)
    return s


def calibrated(config):
    out = FakeOutput()
    eng = Engine(config, out)
    t = 0.0
    while t <= config.settings.calibrate_seconds + 0.05:
        eng.step(t, face(pitch=10.0))
        t += 0.05
    return eng, out, t


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "c.toml"
    p.write_text("[settings]\nsmoothing = 1.0\n" + text)
    return p


def test_default_config_loads():
    cfg = load(DEFAULT_PATH)
    assert {a.signal for a in cfg.axes} == {"mouthLeft", "mouthRight"}


def test_condition():
    c = parse_condition("jawOpen > 0.3 and pitch < 5 or browInnerUp >= 0.9")
    assert c({"jawOpen": 0.5, "pitch": 1, "browInnerUp": 0})
    assert not c({"jawOpen": 0.5, "pitch": 9, "browInnerUp": 0})
    assert c({"jawOpen": 0, "pitch": 9, "browInnerUp": 0.9})
    with pytest.raises(ConfigError):
        parse_condition("jawOpen is big")


def test_axis_scrolls_relative_to_neutral_only_with_clutch(tmp_path):
    cfg = load(write(tmp_path, '[[axis]]\nsignal = "pitch"\noutput = "scroll_y"\nwhen = "jawOpen > 0.3"\nrelative = true\nsettle = 0.3\n'))
    eng, out, t = calibrated(cfg)
    for _ in range(10):
        t += 0.05
        eng.step(t, face(pitch=25.0))
    assert out.scrolled == [0.0, 0.0]
    for _ in range(10):
        t += 0.05
        eng.step(t, face(pitch=25.0, jawOpen=0.8))
    assert out.scrolled[1] == 0
    for _ in range(10):
        t += 0.05
        eng.step(t, face(pitch=40.0, jawOpen=0.8))
    assert out.scrolled[1] > 0
    down = out.scrolled[1]
    for _ in range(10):
        t += 0.05
        eng.step(t, face(pitch=10.0, jawOpen=0.8))
    assert out.scrolled[1] < down


def test_trigger_hold_repeat_and_pause(tmp_path):
    cfg = load(
        write(
            tmp_path,
            '[[trigger]]\nname = "pd"\nwhen = "mouthPucker > 0.5"\nhold = 0.2\ncooldown = 0\nrepeat = 0.5\naction = "key"\nkeys = "pagedown"\n'
            '[[trigger]]\nname = "pause"\nwhen = "browInnerUp > 0.7"\nhold = 1.0\naction = "toggle"\n',
        )
    )
    eng, out, t = calibrated(cfg)
    for _ in range(28):
        t += 0.05
        eng.step(t, face(mouthPucker=0.9))
    assert out.keys == ["pagedown"] * 3
    eng.step(t + 0.05, face())
    t += 0.05
    for _ in range(25):
        t += 0.05
        eng.step(t, face(browInnerUp=0.9))
    assert eng.paused
    for _ in range(25):
        t += 0.05
        eng.step(t, face(mouthPucker=0.9))
    assert len(out.keys) == 3


def test_unknown_signal_disables(tmp_path):
    cfg = load(write(tmp_path, '[[axis]]\nsignal = "nosewiggle"\noutput = "scroll_y"\n'))
    eng, out, t = calibrated(cfg)
    status = eng.step(t + 0.05, face())
    assert status.error and "nosewiggle" in status.error


def test_bad_options_rejected(tmp_path):
    with pytest.raises(ConfigError, match="unknown option"):
        load(write(tmp_path, '[[axis]]\nsignal = "pitch"\noutput = "scroll_y"\nspeeed = 3\n'))
    cfg = load(write(tmp_path, '[[trigger]]\nwhen = "jawOpen > 0.5"\naction = "key"\nkeys = "cmd+nope"\n'))
    with pytest.raises(ConfigError, match="unknown key"):
        Engine(cfg, FakeOutput())


def test_hold_modifier_cycles_and_releases(tmp_path):
    cfg = load(
        write(
            tmp_path,
            '[[trigger]]\nname = "switch"\nwhen = "roll < -15"\nhold = 0.2\ncooldown = 0\nrepeat = 0.5\naction = "key"\nkeys = "tab"\nhold_modifier = "cmd"\n',
        )
    )
    eng, out, t = calibrated(cfg)
    for _ in range(28):
        t += 0.05
        eng.step(t, face(roll=-25.0))
    assert out.keys == ["down cmd", "tab", "tab", "tab"]
    eng.step(t + 0.05, face())
    assert out.keys[-1] == "up cmd"
    out.keys.clear()
    for _ in range(10):
        t += 0.05
        eng.step(t, face(roll=-25.0))
    eng.step(t + 0.05, None)
    assert out.keys == ["down cmd", "tab", "up cmd"]


def test_pose_decomposition():
    import math

    import numpy as np

    from nod.tracker import pose_from_matrix

    def rot(axis, deg):
        c, s_ = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        return {
            "x": np.array([[1, 0, 0], [0, c, -s_], [0, s_, c]]),
            "y": np.array([[c, 0, s_], [0, 1, 0], [-s_, 0, c]]),
            "z": np.array([[c, -s_, 0], [s_, c, 0], [0, 0, 1]]),
        }[axis]

    for yaw, pitch, roll in [(57, 10, 0), (-40, -15, 0), (0, 0, 25), (30, 5, -20)]:
        m = np.eye(4)
        m[:3, :3] = rot("y", -yaw) @ rot("x", pitch) @ rot("z", -roll)
        got = pose_from_matrix(m)
        assert abs(got["yaw"] - yaw) < 1e-6 and abs(got["pitch"] - pitch) < 1e-6 and abs(got["roll"] - roll) < 1e-6, (yaw, pitch, roll, got)


def test_wink_from_eye_openness(tmp_path):
    cfg = load(write(tmp_path, ""))
    eng, out, t = calibrated(cfg)
    st = eng.step(t + 0.05, face(earLeft=0.09, earRight=0.29))
    assert st.signals["winkLeft"] > 0.6 and st.signals["winkRight"] == 0
    st = eng.step(t + 0.1, face(earLeft=0.08, earRight=0.08))
    assert st.signals["winkLeft"] < 0.05 and st.signals["eyeClosedRight"] > 0.7
