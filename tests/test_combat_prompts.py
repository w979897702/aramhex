"""选卡提示、局内预热和防误触均通过离线快照与离屏控件回放。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QScrollArea

from lolhex import cloud, comp, match_session, recommend
from lolhex.data.playstyles import HeroPlaystyles, ItemEntry, PlaystyleBuild, SpecialPlay
from lolhex.match_session import MatchSession
from lolhex.vision import capture, detector, window
from test_match_reliability import LIVE, engine  # noqa: F401
from test_settings_footer import mw, settle  # noqa: F401
from test_strip_read import _detector


def cards(*scores):
    return {"hero_id": "17", "best_index": 0, "advice": "首选「甲」", "slots": [
        dict(index=i, augment_id=str(i+1), name="甲乙丙丁"[i], score=score, games=1000,
             verdict="best" if not i else "ok", basis="hero_win",
             rank=3 if i == 0 else 12, rank_total=20, rank_basis="hero_rarity_win_rate")
        for i, score in enumerate(scores)]}


@pytest.mark.parametrize("change,keep", [
    ({}, True), ({"rank": 4}, False), ({"rank_total": 4, "rank": 1}, False),
    ({"score": 2.49}, False), ({"games": 999}, False), ({"sample_warning": True}, False),
    ({"thin": "few"}, False), ({"rank_basis": None}, False), ({"basis": "tier_only"}, False)])
def test_keep_boundary(change, keep):
    ev = cards(2.5, 1, 0)
    ev["slots"][0].update(change)
    recommend._conclusions(ev)
    assert (ev["slots"][0].get("conclusion") == "必留·别刷") is keep
    assert ("必留·别刷" in ev["advice"]) is keep


@pytest.mark.parametrize("changes,warn", [
    ({}, True), ({"score": -2.49}, False), ({"games": 999, "games_all": 30000}, False),
    ({"basis": "pbe"}, False), ({"sample_warning": True}, False), ({"thin": "too_few"}, False)])
def test_caution_boundary(changes, warn):
    ev = cards(1, 0, -2.5)
    row = ev["slots"][-1]
    row.update(changes)
    recommend._conclusions(ev)
    assert (row.get("conclusion") == "⚠ 慎选") is warn


@pytest.mark.parametrize("count", [3, 4])
@pytest.mark.parametrize("score,rank,refresh", [
    (-.1, 12, True), (-.1, 11, False), (0, 12, False), (-.5, 1, False), (-.51, 1, True)])
def test_group_reroll(count, score, rank, refresh):
    ev = cards(score, *([-1] * (count - 1)))
    ev["slots"][0]["rank"] = rank
    recommend._conclusions(ev)
    assert ("建议刷新" in ev["advice"]) is refresh
    assert ("建议刷新" in ev["slots"][0].get("conclusion", "")) is refresh
    ev["slots"][-1].update(score=None, verdict="nodata")
    recommend._conclusions(ev)
    assert "刷新" not in ev["advice"]


@pytest.mark.parametrize("required", [0, 1])
def test_required_overrides_group_not_scores(required):
    ev = cards(-1, -2, -3)
    recommend._conclusions(ev)
    assert "建议刷新" in ev["advice"]
    special = SpecialPlay("1", "特殊", "", ("甲乙"[required],), (), ())
    styles = HeroPlaystyles("17", "", "ap", (PlaystyleBuild("ap", "法术流"),), (special,))
    recommend.decorate_synergies(ev, styles, ())
    assert "刷新" not in ev["advice"]
    assert ("必留" in ev["advice"]) == (required == 0)
    assert ev["slots"][required]["special_matches"][0][0] == "必备"
    assert ev["best_index"] == 0 and [r["score"] for r in ev["slots"]] == [-1, -2, -3]


def test_all_small_samples_never_reroll(store):
    from test_sample_warning import evaluate
    ev = evaluate(store, [300, 500, 900], wins=(.3, .4, .45))
    assert "样本都偏少" in ev["advice"] and "刷新" not in ev["advice"]
    assert not any("conclusion" in r for r in ev["slots"])


def test_live_hero_ranked_keep_and_caution(store):
    table = store.dataset.table(None)[1]["17"]
    for i in range(10):
        aid = str(9000 + i)
        win = .61 - .02 * i
        table[aid] = {"games": 3000, "wins": round(win * 3000), "win_rate": win}
        store.augments[aid] = {"name": f"样例{i}", "rarity": "gold"}
    ev = recommend.evaluate(store, "17", ["9009", "9000", "9004"])
    assert ev["best_index"] == 1
    assert ev["slots"][0]["conclusion"] == "⚠ 慎选"
    assert ev["slots"][1]["conclusion"] == "必留·别刷"
    for row in ev["slots"]:
        assert row["score"] == round(recommend.smoothed_delta(row["win"], 3000, ev["base_win"], 300), 2)


def test_conclusions_in_ui(mw):
    ev = cards(2.5, 1, -2.5)
    recommend._conclusions(ev)
    mw._render_offer(ev, True)
    boxes = detector.Calibration.default(1920, 1080).pixel_boxes(1920, 1080)
    snap = {"evaluation": ev, "offer": {"boxes": boxes}}
    layout = mw.overlay.badges._badge_layout(snap)
    for i, text in [(0, "必留·别刷"), (2, "⚠ 慎选")]:
        assert text in mw.offer_cards[i].text() and text == layout[i][1]
    snap["offer"]["pending_columns"] = (False, True, False)
    assert all("必留" not in r[1] for r in mw.overlay.badges._badge_layout(snap))


@pytest.mark.parametrize("level", [3, 7, 11, 15])
def test_hot_levels_once(level, monkeypatch):
    s = MatchSession()
    monkeypatch.setattr(match_session, "monotonic", lambda: 100.)
    for n, deadline in ((level-1, 0), (level, 112)):
        s.update(s.session_id, replace(LIVE, level=n), {})
        assert s.hot_scan_until == deadline
    s.first_offer_closed()
    for n in (level, level-1, level):
        s.update(s.session_id, replace(LIVE, level=n), {})
        assert not s.hot_scan_until
    other = MatchSession()
    other.update(other.session_id, replace(LIVE, level=level), {})
    assert not other.hot_scan_until


def test_hot_revive_disconnect_and_timeout(engine, monkeypatch):
    import time
    clock = [100.]
    monkeypatch.setattr(match_session, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    engine._set(phase="ingame")
    engine.settings.idle_scan_ms = 1400
    engine._read_cpu_ms = 500
    epoch = engine._poll_context("ingame")
    dead = replace(LIVE, is_dead=True)
    for sample in (dead, None, LIVE, dead):
        engine._publish_live(epoch, sample)
        assert not engine._rescan.is_set() and not engine._match.hot_scan_until
    engine._publish_live(epoch, LIVE)
    assert engine._rescan.is_set() and engine._match.hot_scan_until == 112
    assert engine._strip_step(False, 99) == engine.settings.scan_interval_ms / 1000
    clock[0] += 12
    assert engine._strip_step(False, 99) >= 1.4
    engine._publish_live(epoch, replace(LIVE, level=10))
    engine._publish_live(epoch, replace(LIVE, level=11))
    assert engine._match.hot_scan_until == 124
    engine._set(offer_visible=True)
    engine._on_offer(None)
    assert not engine._match.hot_scan_until


def test_hot_level_disconnect_does_not_wake(engine):
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    for sample in (replace(LIVE, level=6), None, replace(LIVE, level=7)):
        engine._publish_live(epoch, sample)
    assert not engine._rescan.is_set() and not engine._match.hot_scan_until
    engine._publish_live(epoch, replace(LIVE, level=11))
    assert engine._rescan.is_set() and engine._match.hot_scan_until
    engine._set(phase="client")
    assert not engine._match.hot_scan_until


@pytest.mark.parametrize("order,expected", [
    ("hot", (False, "titles")), ("hot_manual", (True, "manual")),
    ("manual_hot", (True, "manual")), ("hot_reset", (True, "manual"))])
def test_atomic_scan_wake_priority(engine, monkeypatch, order, expected):
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, replace(LIVE, level=6))
    # 直接检查每一次读、写与清空都在同一个锁内，不依赖线程调度碰巧撞上竞态。
    def checked(fn):
        def call():
            assert engine._lock._is_owned()
            return fn()
        return call

    for name in ("is_set", "set", "clear"):
        monkeypatch.setattr(engine._rescan, name, checked(getattr(engine._rescan, name)))
    for action in order.split("_"):
        if action == "hot":
            engine._publish_live(epoch, replace(LIVE, level=7))
        elif action == "manual":
            engine.rescan()
        else:
            engine.reset_calibration()

    scans = []

    def scan(det, rect, *, full, reason, **kwargs):
        scans.append((full, reason))
        engine._stop.set()

    monkeypatch.setattr(window, "find_game_window", lambda: 1)
    monkeypatch.setattr(window, "client_rect", lambda _: window.Rect(0, 0, 1920, 1080))
    monkeypatch.setattr(window, "is_foreground", lambda _: True)
    monkeypatch.setattr(engine, "_sync_vision_thread", lambda: None)
    monkeypatch.setattr(engine, "_sync_augment_tables", lambda _: None)
    monkeypatch.setattr(engine, "_observed_scan", scan)
    engine._detector = SimpleNamespace(ensure_calibration=lambda *_: None, calibrated_for=lambda *_: True,
                                       confirmed_for=lambda *_: True)
    engine._vision_run()
    assert scans == [expected]
    assert engine._take_rescan() is None and not engine._hot_wake


def test_idle_resets_hot_wake_but_keeps_new_game_request(engine, monkeypatch):
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    for level in (6, 7):
        engine._publish_live(epoch, replace(LIVE, level=level))
    assert engine._hot_wake
    engine._set(phase="client")

    def wait(_):
        assert not engine._hot_wake and not engine._rescan.is_set()
        assert not engine._lock._is_owned()
        engine._set(phase="ingame")
        engine.rescan()
        engine._stop.set()

    monkeypatch.setattr(engine, "_sync_vision_thread", lambda: None)
    monkeypatch.setattr(engine._rescan, "wait", wait)
    monkeypatch.setattr(capture, "release", lambda: None)
    engine._vision_run()
    assert engine._take_rescan() == "manual"


@pytest.mark.parametrize("name,roles,text,stat", [
    ("法术流", ["marksman"], "法术穿透碎片", "法穿"), ("战士流", [], "生命值碎片", "生命"),
    ("暴击流", [], "攻击速度碎片", "攻速"), ("坦克", [], "魔法抗性碎片", "双抗"),
    ("", ["mage"], "技能急速碎片", "急速"), ("", ["tank"], "Tenacity Shard", "韧性")])
def test_shard_priority(name, roles, text, stat):
    result = comp.shard_hints([text, "关爱包裹", ""], PlaystyleBuild("x", name), roles, {})
    assert stat in result[0] and result[1:] == ("", "")


def test_shard_core_before_roles():
    build = PlaystyleBuild("x", "默认", core=(ItemEntry(1, "甲"), ItemEntry(2, "乙")))
    data = {key: {"types": ["SpellDamage"]} for key in ("1", "2")}
    assert comp.shard_hints(["法术强度碎片"], build, ["tank"], data) == ("法师优先 · 法强",)
    assert comp.shard_hints(["法术强度碎片"], None, [], {}) == ("",)


def test_shard_screen_lifecycle(mw, monkeypatch):
    monkeypatch.setattr(cloud, "get", lambda: cloud._merge({"features": {"strip_probe": False}}))
    shards = ["韧性碎片", "法术穿透碎片", "生命值与体型碎片"]
    det, _, rect, strip = _detector(monkeypatch, shards + [""] * 3 + shards * 2, [None] * 3)
    monkeypatch.setattr(capture, "grab", lambda _: strip)
    e = mw.engine
    builds = (PlaystyleBuild("ap", "法术流"), PlaystyleBuild("tank", "坦克流"))
    monkeypatch.setattr(e.store.playstyles, "get", lambda _: HeroPlaystyles("17", "", "ap", builds))
    e._set(phase="ingame", hero_id="17")

    def scan():
        det._cells, det._last_fp = [None] * 3, None
        assert e._observed_scan(det, rect, full=False, reason="titles") is None
        return e.snapshot()

    snap = scan()
    assert snap["shards"]["texts"] == tuple(shards) and not snap["offer"] and not snap["evaluation"]
    layer = mw.overlay.badges
    assert layer.windowFlags() & Qt.WindowTransparentForInput
    layer.update_from(snap, rect)
    assert [r[0]["index"] for r in layer._badge_layout(snap)] == [1]
    e._set(selected_style="tank")
    assert [r[0]["index"] for r in layer._badge_layout(e.snapshot())] == [0, 2]
    blank = scan()
    layer.update_from(blank, rect)
    assert layer.isHidden() and not det.shard_screen and "shards" not in blank
    assert scan()["shards"]
    with monkeypatch.context() as m:
        m.setattr(detector.time, "monotonic", lambda: det._non_offer_until + 1)
        assert not det.shard_screen and "shards" not in e.snapshot()
    assert scan()["shards"]
    e._set(phase="client")
    assert "shards" not in e.snapshot()


def test_real_offer_replaces_shards(monkeypatch):
    monkeypatch.setattr(cloud, "get", lambda: cloud._merge({"features": {"strip_probe": False}}))
    names = ["护甲碎片", "攻击速度碎片", "未知", "连锁反应", "喂呜喂呜", "咏叹奏鸣"]
    det, _, rect, strip = _detector(monkeypatch, names, [None] * 3)
    assert det.check_strip(strip, rect) is None
    assert det.shard_screen[1] == ("护甲碎片", "攻击速度碎片", "")
    det._cells, det._last_fp = [None] * 3, None
    assert det.check_strip(strip, rect).matched() == 3 and det.shard_screen is None


def test_shard_probe_survives_one_blank_column_and_resize_clears(monkeypatch):
    monkeypatch.setattr(cloud, "get", lambda: cloud._merge({"features": {"strip_probe": True}}))
    titles = ["护甲碎片", "攻击速度碎片", "生命值碎片"]
    det, ocr, rect, strip = _detector(monkeypatch, titles + ["", *titles[1:]], [None] * 3)
    det._probe_next = 0
    det.check_strip(strip, rect)
    assert det.shard_screen[1] == tuple(titles)
    det._probe_next = 0
    det._cells, det._last_fp = [None] * 3, None
    det.check_strip(strip, rect)
    assert ocr.calls == 6 and det.shard_screen[1] == ("", *titles[1:])
    det.ensure_calibration(rect.width, rect.height)
    assert det.non_offer_screen
    det.ensure_calibration(1280, 720)
    assert not det.non_offer_screen and det.shard_screen is None


def wheel(widget, dy=-120):
    pos = widget.rect().center()
    event = QWheelEvent(QPointF(pos), QPointF(widget.mapToGlobal(pos)), QPoint(), QPoint(0, dy),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    settle()


def test_closed_combos_scroll_form_and_open_popup_scrolls(mw):
    mw.resize(700, 526)
    mw.tabs.setCurrentIndex(2)
    settle()
    form = mw.tabs.widget(2).findChild(QScrollArea)
    combo = mw.set_update_mirror
    bar = form.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    for box in mw.findChildren(QComboBox):
        index = box.currentIndex()
        wheel(box, 120 if index > 0 else -120)
        assert box.currentIndex() == index
    bar.setValue(bar.maximum())
    wheel(combo, 120)
    assert bar.value() < bar.maximum()
    combo.addItems([f"测试线路 {i}" for i in range(80)])
    combo.showPopup()
    settle()
    try:
        assert combo.view().isVisible()
        scroll = combo.view().verticalScrollBar()
        scroll.setValue(0)
        wheel(combo.view().viewport())
        assert scroll.value() > 0
    finally:
        combo.hidePopup()
