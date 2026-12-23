import pytest

from lolhex.config import Settings
from lolhex.ui.overlay_visibility import (OverlayVisibilityController, absolute_position,
                                           relative_position, card_band, safe_rect)
from lolhex.vision.window import Rect
from test_overlay_on_demand import scene  # noqa: F401
from test_overlay_first_offer import _new_game, _offer


def test_first_offer_and_purchase():
    ctl = OverlayVisibilityController()
    ctl.observe(0, True, True)
    assert ctl.observe(1, True, False)
    assert not ctl.should_hide(12, protected=False)
    assert ctl.observe(25.9, True, False) is None
    assert ctl.observe(26, True, False) is False
    assert not ctl.pinned
    ctl.observe(28, False, False)
    ctl.observe(30, True, True)
    assert ctl.observe(31, True, False)
    assert ctl.observe(32, True, False, purchased_after_first=True) is False


def test_manual_priority_and_group_change():
    ctl = OverlayVisibilityController()
    ctl.observe(0, True, True)
    ctl.user_toggle(True)
    ctl.observe(1, True, False)
    assert not ctl.should_hide(20, protected=False)
    assert ctl.observe(30, True, False) is None
    ctl.observe(31, False, False)
    ctl.observe(40, True, True)
    ctl.observe(41, True, False)
    ctl.user_toggle(False)
    assert ctl.observe(42, True, False) is None and not ctl.pinned
    assert ctl.observe(43, True, True) is None and ctl.observe(44, True, False) is None


def test_real_panel_keeps_details_until_timeout(scene):
    scene.engine.settings.prepare_overlay()
    _new_game(scene)
    _offer(scene.engine)
    scene.ov._tick()
    scene.engine._on_offer(None)
    scene.ov._tick()
    assert scene.p.expanded
    scene.clock[0] += 10
    scene.ov._tick()
    assert scene.p.expanded
    scene.clock[0] += 15
    scene.ov._tick()
    assert not scene.p.expanded
    scene.ov.hotkey.activated.emit()
    scene.clock[0] += 20
    scene.ov._tick()
    assert scene.p.expanded


@pytest.mark.parametrize("size", [48, 60, 96])
def test_relative_coordinates(size):
    bounds = Rect(-1920, -600, 1920, 1080)
    assert relative_position(bounds, -9999, 9999, size) == [0., 1.]
    assert absolute_position(bounds, [-1, 5], size) == (-1920, 480-size)
    assert absolute_position(bounds, relative_position(bounds, -700, -300, size), size) == (-700, -300)


@pytest.mark.parametrize("count", [3, 4])
def test_avoid_band_then_restore(count):
    bounds = Rect(-1920, 0, 1920, 1080)
    band = card_band([(-1550+i*330, 400, -1270+i*330, 450) for i in range(count)])
    desired = Rect(-1100, 310, 360, 540)
    placed = safe_rect(bounds, desired, band)
    assert placed != desired
    if placed:
        assert (placed.right <= band.left or placed.left >= band.right or
                placed.bottom <= band.top or placed.top >= band.bottom)
    assert safe_rect(bounds, desired) == desired
    assert safe_rect(bounds, desired, bounds) is None


def test_persist_preferences(tmp_path, monkeypatch):
    monkeypatch.setenv("ARAMHEX_HOME", str(tmp_path))
    s = Settings.load()
    s.prepare_overlay()
    assert s.overlay_bg == "dark" and s.overlay_hotkey_mode == "alt"
    s.set_by_user("overlay_on_demand", False)
    s.overlay_position = [.2, .4]
    s.save()
    loaded = Settings.load()
    assert loaded.overlay_position == [.2, .4] and not loaded.overlay_on_demand
    assert loaded.client_data_enabled and loaded.match_data_enabled
    assert loaded.death_auto_show and loaded.shop_auto_show
    loaded.client_data_enabled = loaded.match_data_enabled = False
    loaded.save()
    assert not Settings.load().client_data_enabled and not Settings.load().match_data_enabled
    old = Settings()
    old.set_by_user("overlay_bg", "standard")
    old.set_by_user("overlay_hotkey", "")
    old.prepare_overlay()
    assert old.overlay_bg == "standard" and old.overlay_hotkey_mode == "off"


def test_real_drag_persists_and_avoids_offer(scene, monkeypatch):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from lolhex.vision import window

    p = scene.p
    s = scene.engine.settings
    s.prepare_overlay()
    s.overlay_pinned = True
    scene.ov._tick()
    x, y = p.x(), p.y()
    focus = []
    monkeypatch.setattr(p, "give_back_focus", lambda: focus.append(True))

    def send(target, kind, sx, sy):
        button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
        buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
        event = QMouseEvent(kind, QPointF(5, 5), QPointF(sx, sy), button, buttons, Qt.NoModifier)
        scene.app.sendEvent(target, event)

    send(p.btn, QEvent.MouseButtonPress, x+5, y+5)
    send(p.btn, QEvent.MouseMove, 330, 430)
    send(p.btn, QEvent.MouseButtonRelease, 330, 430)
    assert focus == [True]
    assert not p.expanded and (p.x(), p.y()) == (325, 425)
    assert Settings.load().overlay_position == s.overlay_position
    p.btn.click()
    scene.ov._tick()
    assert p.expanded
    _offer(scene.engine)
    scene.ov._tick()
    assert p.x() != 325 and p._band
    for rect in window.drawn_rects():
        if rect.width >= 360:
            assert rect.right < 100 or rect.left > 1100 or rect.bottom < 400 or rect.top > 450
    scene.engine._on_offer(None)
    scene.ov._tick()
    assert (p.x(), p.y()) == (325, 425)
    send(p.hero_label, QEvent.MouseButtonPress, 331, 480)
    send(p.hero_label, QEvent.MouseMove, -9999, -9999)
    send(p.hero_label, QEvent.MouseButtonRelease, -9999, -9999)
    assert s.overlay_position == [0, 0] and Settings.load().overlay_position == [0, 0]


def test_shop_and_manual_priority():
    ctl = OverlayVisibilityController()
    assert ctl.observe(1, True, False, shop_open=True)
    assert not ctl.should_hide(10, protected=False)
    ctl.user_toggle(False)
    assert ctl.observe(11, True, False, shop_open=True) is None
    assert ctl.observe(12, True, False) is None
    assert ctl.observe(13, True, False, shop_open=True)
    assert ctl.observe(14, True, False) is False
    ctl.user_toggle(True)
    assert ctl.observe(16, True, False, shop_open=True) is None
    assert ctl.observe(17, True, False) is None
    assert not ctl.should_hide(180, protected=False)


def test_death_once_per_edge_and_overlap():
    ctl = OverlayVisibilityController()
    assert ctl.observe(1, True, False, death_seq=1, is_dead=True)
    ctl.user_toggle(False)
    assert ctl.observe(2, True, False, death_seq=1, is_dead=True) is None
    assert ctl.observe(3, True, False, death_seq=1, is_dead=False) is None
    assert ctl.observe(4, True, False, death_seq=2, is_dead=True)
    ctl.observe(5, True, False, death_seq=2, is_dead=True, shop_open=True, expanded=True)
    assert ctl.observe(6, True, False, death_seq=2, is_dead=True) is None
    assert ctl.observe(7, True, False, death_seq=2, is_dead=False) is False
    assert ctl.observe(8, True, False, death_seq=3, shop_open=True,
                       death_auto_show=False, shop_auto_show=False) is None


def test_in_game_inventory_before_offer_does_not_close_panel(scene):
    from lolhex.liveclient import LiveSnapshot
    engine = scene.engine
    engine.settings.prepare_overlay()
    _new_game(scene)

    def live(*items):
        data = LiveSnapshot("Teemo", 55, 300, 5, False, items, "ARAM")
        engine._publish_live(engine._poll_context("ingame"), data)
        scene.ov._tick()

    live(3070)
    _offer(engine)
    scene.ov._tick()
    engine._on_offer(None)
    live(3070)
    live(3070)
    assert scene.p.expanded
    live(3070, 1001)
    assert scene.p.expanded
    live(3070, 1001)
    assert not scene.p.expanded


def test_tab_releases_focus(scene, monkeypatch):
    from lolhex.data.playstyles import parse_hero
    from lolhex.vision import window
    from test_playstyles import documents
    p = scene.p
    styles = parse_hero(documents()["heroes/teemo.json"])
    scene.engine.store.playstyles._results["17"] = styles
    scene.ov._tick()
    p.toggle()
    scene.ov._tick()
    focus = []
    monkeypatch.setattr(window, "foreground_window", lambda: int(p.body_win.winId()))
    monkeypatch.setattr(window, "give_focus", focus.append)
    p.build_widget.tabs.setCurrentIndex(0)
    scene.app.processEvents()
    assert p.target_hwnd in focus
