"""旧单键模式迁移后保持关闭，显式组合键仍然可用。"""
import json

import pytest

from lolhex.config import Settings
from lolhex.ui.hotkey import parse_shortcut
from test_overlay_on_demand import scene  # noqa: F401
from test_overlay_hotkey import Backend


@pytest.mark.parametrize("key,marked", [("", False), ("Alt+F10", True), ("Ctrl+Shift+F8", False)])
def test_old_alt_is_disabled_and_saved_without_losing_key(tmp_path, key, marked):
    path = tmp_path / "config.json"
    data = {"overlay_hotkey_mode": "alt", "overlay_hotkey": key, "install_id": "a" * 16,
            "user_set": ["overlay_hotkey"] if marked else []}
    path.write_text(json.dumps(data), encoding="utf-8")
    settings = Settings.load(path)
    assert json.loads(path.read_text(encoding="utf-8"))["overlay_hotkey_mode"] == "off"
    settings.prepare_overlay()
    assert settings.overlay_hotkey_mode == "off"
    assert Settings.load(path).overlay_hotkey == key


@pytest.mark.parametrize("key,marked,mode", [
    ("", False, "off"), ("", True, "off"), ("Alt+F10", False, "off"), ("Alt+F10", True, "custom"),
])
def test_only_marked_legacy_combination_survives(tmp_path, monkeypatch, key, marked, mode):
    monkeypatch.setenv("ARAMHEX_HOME", str(tmp_path))
    settings = Settings(overlay_hotkey=key, user_set=["overlay_hotkey"] if marked else [])
    settings.prepare_overlay()
    assert settings.overlay_hotkey_mode == Settings.load().overlay_hotkey_mode == mode


def test_single_alt_cannot_register_or_activate(scene):
    with pytest.raises(ValueError):
        parse_shortcut("Alt")
    hotkey = scene.ov.hotkey
    backend = Backend()
    hotkey.backend = backend
    hotkey.sync("Alt+F10", True)
    assert backend.bound.text == "Alt+F10"
    hotkey.sync("Alt", True)
    assert hotkey.validate("Alt") and not backend.bound
    scene.engine.settings.overlay_hotkey_mode = "custom"
    scene.engine.settings.overlay_hotkey = "Alt"
    scene.ov._tick()
    hotkey.activated.emit()
    assert backend.registrations == ["Alt+F10"] and not scene.p.expanded


def test_local_mode_works_without_cloud(scene, monkeypatch):
    from lolhex import cloud
    monkeypatch.setattr(cloud, "get", lambda: cloud._merge({"features": {"overlay_hotkey": False}}))
    backend = Backend()
    scene.ov.hotkey.backend = backend
    scene.engine.settings.overlay_hotkey_mode = "custom"
    scene.engine.settings.overlay_hotkey = "Alt+F10"
    scene.ov._tick()
    assert backend.bound.text == "Alt+F10"
    for mode in ("alt", "off"):
        scene.engine.settings.overlay_hotkey_mode = mode
        scene.ov._tick()
        assert backend.bound is None and scene.ov._shortcut() == ""
        scene.ov.hotkey.activated.emit()
        assert not scene.p.expanded
