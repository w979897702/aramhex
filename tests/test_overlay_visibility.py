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


def test_group_change_does_not_close_first_offer(scene):
    from lolhex.vision.detector import Offer
    _new_game(scene)
    _offer(scene.engine)
    scene.ov._tick()
    scene.engine._on_offer(Offer([], [], [], [], group_changed=True))
    scene.ov._tick()
    assert scene.engine.snapshot()["offer_visible"] and not scene.engine.snapshot()["evaluation"]
    assert scene.p.visibility.deadline is None and not scene.p.expanded
    scene.engine._on_offer(None)
    scene.ov._tick()
    assert scene.p.expanded and scene.engine._match._first_closed


def test_close_shop_finishes_first_offer_hold():
    ctl = OverlayVisibilityController()
    ctl.observe(0, True, True)
    assert ctl.observe(1, True, False, shop_open=True)
    assert ctl.observe(2, True, False, shop_open=False) is False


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
    scene.engine.settings.set_by_user("overlay_hotkey", "Ctrl+H")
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
    if count == 4:
        assert band.bottom >= 700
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
    assert s.overlay_bg == "dark" and s.overlay_hotkey_mode == "off"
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

    def live(*items, gold=300):
        data = LiveSnapshot("Teemo", 55, gold, 5, False, items, "ARAM")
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
    assert scene.p.expanded  # 还有 300 金时，只买草鞋不结束推荐
    live(3070, 1001, 2003, gold=250)
    live(3070, 1001, 2003, gold=250)
    assert not scene.p.expanded


def test_bench_preview_restore_and_reimport(scene, monkeypatch):
    engine, panel = scene.engine, scene.p
    monkeypatch.setattr(engine, "_prefetch_hero", lambda *_: None)
    monkeypatch.setattr(panel, "give_back_focus", lambda: None)
    engine._set(phase="client", hero_id="17", hero_source="ocr", champ_select={
        "mine": "17", "team": [], "bench": [{"hero_id": "1", "name": "安妮"}]})
    panel.update_from(engine.snapshot())
    assert panel.search.isHidden() and not panel.change_hero.isHidden()
    panel.change_hero.click()
    assert not panel.search.isHidden()
    assert "preview:1" in panel.info.text()
    panel._link("preview:1")
    panel.update_from(engine.snapshot())
    assert engine.state["hero_id"] == "17" and not engine._manual_hero and panel.reimport.isEnabled()
    assert engine.snapshot()["preview_hero_id"] == "1"
    calls = []
    monkeypatch.setattr(engine, "import_item_sets_async", lambda hid, on_done: (calls.append(hid), on_done(False, "失败")))
    engine._set(item_set_status=("17", "旧结果"))
    panel.reimport.click()
    panel.update_from(engine.snapshot())
    assert calls == ["17"] and "失败" in panel.import_status.text()
    assert "返回我的英雄" in panel.restore_hero.text()
    panel.restore_hero.click()
    panel.update_from(engine.snapshot())
    assert engine.state["hero_id"] == "17" and panel.reimport.isEnabled()
    monkeypatch.setattr(engine, "import_item_sets_async", lambda hid, on_done: on_done(True, "已导入 2 套"))
    panel.reimport.click()
    panel.update_from(engine.snapshot())
    assert "已导入" in panel.import_status.text()


def test_special_link_badges_and_immediate_toggle(scene, monkeypatch):
    from lolhex.data.playstyles import parse_hero
    from test_playstyles import documents
    engine, panel = scene.engine, scene.p
    monkeypatch.setattr(panel, "give_back_focus", lambda: None)
    engine.settings.overlay_hotkey_mode = "custom"
    engine.settings.overlay_hotkey = "Ctrl+H"
    data = documents()
    styles = parse_hero(data["heroes/teemo.json"], special=data["special-plays/teemo.json"])
    engine.store.playstyles._results["17"] = styles
    ev = {"slots": [{"index": 0, "augment_id": "1152", "name": "虚幻武器",
                     "score": 1, "verdict": "ok"}], "advice": "可选", "hero_id": "17"}
    engine._set(offer={"boxes": [(300, 400, 480, 450)]}, evaluation=ev)
    panel.expanded = False
    panel.toggle()
    assert "style:0" in panel.info.text() and "Ctrl+H 开关" in panel.hero_label.text()
    assert "Ctrl+H 开关" not in panel.info.text()
    snap = engine.snapshot()
    lines = scene.ov.badges._badge_layout(snap)[0][3]
    assert any("必备·特殊路线" in line for line in lines)
    assert "special_matches" not in ev["slots"][0]
    panel._link("style:0")
    assert engine.selected_style == "special:01" and panel.build_widget.tabs.currentIndex() == 3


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


@pytest.mark.parametrize("old, expected", [
    ({}, "smart"), ({"overlay_assist_mode": "bad"}, "smart"),
    ({"shop_auto_show": False, "death_auto_show": False}, "manual"),
    ({"shop_auto_show": False}, "smart"), ({"overlay_assist_mode": "always"}, "always")])
def test_assist_migration(tmp_path, old, expected):
    import json
    path = tmp_path / "config.json"
    path.write_text(json.dumps(old))
    settings = Settings.load(path)
    assert settings.overlay_assist_mode == expected
    assert settings.shop_auto_show == old.get("shop_auto_show", True)
    settings.save(path)
    assert Settings.load(path).overlay_assist_mode == expected


def test_covered_assist_events():
    c = OverlayVisibilityController()
    c.observe(0, True, True, covered=True)
    assert c.observe(1, True, False, covered=True) is None and c.brief == "first"
    assert c.observe(2, True, False, covered=True, shop_open=True, expanded=True) is False
    assert c.observe(3, True, False, covered=True, death_seq=1) is None and not c.brief
    assert c.observe(4, True, False, covered=True, death_seq=2, suggestion=True) is None and c.brief == "death"
    c.user_toggle(True)
    assert c.observe(5, True, False, covered=True, shop_open=True, expanded=True) is None
    c.user_toggle(False)
    assert c.observe(6, True, False, covered=False, shop_open=True)
    assert c.observe(7, True, False, mode="manual", expanded=True) is False
    assert not c.observe(8, True, False, mode="manual", death_seq=3, shop_open=True)
    assert c.observe(9, True, False, mode="always", covered=True, shop_open=True)


def test_four_badges_limit_and_independent_item_width(scene):
    layer = scene.ov.badges
    layer.target_h = 1080
    snap = {"offer": {"boxes": [(x, 400, x + 110, 450) for x in range(200, 1200, 250)]},
            "evaluation": {"hero_id": "17", "slots": [
                {"index": i, "verdict": "best", "tier": "甲" * 40 if i else "甲",
                 "item_hint": {"items": [{"name": "超长装备名称" * 6, "item": 1}]}} for i in range(4)]}}
    rows = layer._badge_layout(snap)
    assert len(rows) == 4 and rows[0][5].width() > 170
    assert all(max(r[4].width(), r[5].width()) <= 242 for r in rows)
    assert layer._badge_font(16).pixelSize() == 16


def test_safe_mini_and_client_height(scene, monkeypatch):
    p = scene.p
    p.show()
    p.expanded = True
    p._edge_text = "选卡中 · Ctrl+H 收起 <a href='style:0'>特殊玩法</a>"
    monkeypatch.setattr(p, "devicePixelRatioF", lambda: 1.5)
    rect = Rect(0, 0, 1024, 576)
    p._band = Rect(100, 95, 820, 450)
    p.place(rect)
    assert p.edge.isVisible() and "style:0" in p.edge.text()
    p._band = None
    p.info.setText("<br>".join(["长说明"] * 80))
    p.place(rect, in_client=True)
    scene.app.processEvents()
    assert p.edge.isHidden() and p.body_win.height() * 1.5 <= rect.height
    assert p.body_scroll.verticalScrollBar().maximum() > 0
    assert p.build_widget.scroll is None and p.info.parent() is p.build_widget.parent()
    assert not p.body_scroll.isAncestorOf(p.hero_label) and not p.body_scroll.isAncestorOf(p.bg_btn)


def test_smart_prompt_and_manual_override(scene):
    p = scene.p
    scene.engine.settings.prepare_overlay()
    p.visibility.__init__()
    snap = dict(scene.engine.snapshot(), shop_set_covered=True, shop_set_name="法术流 53.4%",
                skill_order="主E副W", offer_visible=True, shop_open=True)
    p.update_from(snap)
    p.show()
    snap.update(offer_visible=False)
    p.update_from(snap)
    p.place(scene.rect)
    assert not p.expanded and p.edge.isVisible() and "主E副W" in p.edge.text() and "法术流 53.4%" in p.edge.text()
    scene.clock[0] += 5
    p.update_from(snap)
    p.place(scene.rect)
    assert not p.body_win.isVisible()
    snap.update(is_dead=True, death_seq=1, suggested_style="AD", suggested_shop_set_name="穿甲流")
    p.update_from(snap)
    p.place(scene.rect)
    assert "建议商店切到" in p.edge.text() and "穿甲流" in p.edge.text()
    p.toggle(manual=True)
    p.update_from(snap)
    p.place(scene.rect)
    assert p.expanded and p.body_scroll.isVisible()
    p.toggle(manual=True)
    snap.update(shop_set_covered=False)
    p.update_from(snap)
    assert p.expanded


def test_manual_mode_never_opens_without_hero(scene):
    scene.engine.settings.overlay_assist_mode = "manual"
    scene.engine._set(hero_id=None, shop_open=True)
    scene.ov._tick()
    assert not scene.p.expanded


def test_inline_style_picker_no_popup_and_ignore_shrinks(scene, monkeypatch):
    from dataclasses import replace
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtWidgets import QApplication, QComboBox
    from PySide6.QtTest import QTest
    from lolhex.data.playstyles import parse_hero
    from test_playstyles import documents
    data = documents()
    data["heroes/teemo.json"]["builds"][1]["name"] = "法术 & 爆发"
    styles = parse_hero(data["heroes/teemo.json"], special=data["special-plays/teemo.json"])
    p, e = scene.p, scene.engine
    monkeypatch.setattr(e.store.playstyles, "get", lambda hid: styles)
    monkeypatch.setattr(p, "give_back_focus", lambda: None)
    e._set(match=replace(e.state["match"], suggested_style="AD"))
    p.toggle()
    scene.ov._tick()
    scene.app.processEvents()
    b = p.build_widget
    assert b.findChild(QComboBox) is None
    assert b.ignore.isVisible() and p.bg_btn.width() < 120
    before = p.body_win.height()
    b.ignore.click()
    scene.app.processEvents()
    assert p.body_win.height() < before and not b.suggestion_row.isVisible()
    first_y = b.content.mapTo(b, QPoint()).y()
    assert 0 <= first_y - b.summary.geometry().bottom() <= 12
    QTest.mouseClick(b.all_styles, Qt.LeftButton)
    scene.clock[0] += .25
    scene.ov._tick()
    scene.app.processEvents()
    assert p.expanded and p.body_win.isVisible() and b.style_picker.isVisible()
    assert QApplication.activePopupWidget() is None
    assert b.style_buttons[1].accessibleName().startswith("法术 & 爆发")
    assert all(btn.window() is p.body_win and btn.focusPolicy() == Qt.NoFocus for btn in b.style_buttons)
    QTest.mouseClick(b.style_buttons[3], Qt.LeftButton)
    assert not b.style_picker.isVisible() and e.selected_style == "special:01"


def test_bench_preview_does_not_reopen_closed_panel(scene, monkeypatch):
    e, p = scene.engine, scene.p
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    e._set(phase="client", hero_id="17", hero_source="lcu", champ_select={"mine": "17"})
    p.update_from(e.snapshot())
    assert p.expanded
    p.toggle()
    e.search_hero("1")
    p.update_from(e.snapshot())
    assert not p.expanded and p._auto_opened_for == "17"
    e.set_hero(None)
    p.update_from(e.snapshot())
    assert not p.expanded


def test_special_brief_does_not_claim_same_style(scene):
    snap = dict(scene.engine.snapshot(), shop_set_covered=True, is_dead=True, death_seq=1,
                selected_style="AP", suggested_style="AP", suggested_shop_set_name="法术流",
                evaluation={"slots": [{"special_matches": [("必备", "special:1", "大招流")]}]})
    scene.p.update_from(snap)
    assert scene.p._brief_text == "特殊玩法 · 大招流"


def test_narrow_item_hint_elides_title_and_note(scene):
    from unittest.mock import Mock
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QFontMetrics
    layer = scene.ov.badges
    layer.icons = None
    fm = QFontMetrics(layer._badge_font(12))
    for hint in ({"items": [], "note": "说明" * 40},
                 {"items": [{"name": "装备", "item": 1}], "band_label": "高分段" * 40}):
        painter = Mock()
        layer._paint_item_hint(painter, hint, QRect(0, 0, 105, 63), fm, True)
        text = painter.drawText.call_args_list[0].args[-1]
        assert fm.horizontalAdvance(text) <= 89 and len(text) < 20


def test_long_hero_keeps_title_and_short_hint(scene):
    p = scene.p
    text = p._with_hide_hint("亚托克斯", "暗裔剑魔", scene.engine.snapshot())
    assert "暗裔剑魔" in text and "收起后按钮隐藏" not in text
