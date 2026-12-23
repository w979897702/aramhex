import pytest

from lolhex.ui.hotkey import AltRelease, parse_shortcut
from test_overlay_on_demand import scene  # noqa: F401
from test_overlay_hotkey import Backend


def test_single_alt_only_on_release():
    detector = AltRelease()
    assert not detector.sample(False)
    assert not detector.sample(True)
    assert not detector.sample(True)
    assert detector.sample(False)
    assert not detector.sample(False)


@pytest.mark.parametrize("key", ["Tab", "Q", "F4", "Shift"])
def test_combinations_and_typing_do_not_fire(key):
    detector = AltRelease()
    detector.sample(False)
    detector.sample(True)
    assert not detector.sample(True, other=bool(key))
    assert not detector.sample(False)
    detector.sample(True)
    assert not detector.sample(True, active=False)
    assert not detector.sample(False)
    assert parse_shortcut("Ctrl+Alt+H").modifiers == 3


def test_local_mode_works_without_cloud(scene, monkeypatch):
    from lolhex import cloud
    monkeypatch.setattr(cloud, "get", lambda: cloud._merge({"features": {"overlay_hotkey": False}}))
    backend = Backend()
    scene.ov.hotkey.backend = backend
    scene.engine.settings.overlay_hotkey_mode = "custom"
    scene.engine.settings.overlay_hotkey = "Alt+F10"
    scene.ov._tick()
    assert backend.bound.text == "Alt+F10"
    scene.engine.settings.overlay_hotkey_mode = "alt"
    scene.ov._tick()
    assert backend.bound is None and scene.ov._shortcut() == "Alt"
    scene.engine.settings.overlay_hotkey_mode = "off"
    scene.ov._tick()
    scene.ov.hotkey.activated.emit()
    assert not scene.p.expanded


def test_long_hold_suppressed(scene):
    alt = AltRelease()
    alt.sample(False)
    alt.sample(True)
    scene.clock[0] += 1.3
    assert not alt.sample(False)


@pytest.mark.parametrize("stale_game", [False, True])
def test_alt_switches_client_to_game(scene, monkeypatch, stale_game):
    from types import SimpleNamespace
    from lolhex.ui.hotkey import AltMonitor
    from lolhex.vision import window
    from test_overlay_on_demand import CLIENT, GAME

    current = [CLIENT]
    api = SimpleNamespace(GetForegroundWindow=lambda: current[0], GetAsyncKeyState=lambda key: 0)
    hotkey = scene.ov.hotkey
    hotkey.monitor = AltMonitor(hotkey, api)
    scene.engine.settings.overlay_hotkey_mode = "alt"
    # 离开上一局时旧游戏窗口尚未销毁，客户端已在前台。
    monkeypatch.setattr(window, "find_game_window", lambda: GAME if stale_game or current[0] == GAME else None)
    monkeypatch.setattr(window, "is_foreground", lambda hwnd: hwnd == current[0])
    scene.engine._set(phase="client", champ_select={"mine": "17", "team": [], "bench": []})
    scene.ov._tick()
    assert hotkey.monitor.target == scene.p.target_hwnd == CLIENT
    expanded = scene.p.expanded
    hotkey.activated.emit()
    assert scene.p.expanded != expanded
    current[0] = GAME
    scene.engine._set(phase="ingame", champ_select=None)
    scene.ov._tick()
    assert hotkey.monitor.target == GAME and hotkey.monitor.timer.isActive()
    hotkey.close()
    assert not hotkey.monitor.timer.isActive()
