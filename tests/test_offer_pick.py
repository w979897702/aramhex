"""离线重放选卡、刷新与失焦事件，不查询真实按键或游戏窗口。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from lolhex import archmage
from lolhex.ui.match_notes import augment_links
from lolhex.vision import capture, offer_pick, window as win
from lolhex.vision.detector import AugmentDetector, Calibration, Offer
from test_match_assist import styles
from test_match_reliability import LIVE, engine  # noqa: F401


def test_high_bit_only(monkeypatch):
    api = Mock()
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=api)))
    api.GetAsyncKeyState.side_effect = [1, -32768, 0]
    assert not win.left_button_down()
    assert win.left_button_down()
    assert not win.left_button_down()
    api.GetAsyncKeyState.assert_called_with(1)


@pytest.fixture
def game(engine, monkeypatch):
    e = engine
    e._set(phase="ingame", hero_id="17")
    det = e._detector = AugmentDetector(None)
    rect = win.Rect(-1920, 80, 1920, 1080)
    mouse = SimpleNamespace(hwnd=71, rect=rect, down=False, now=50., pos=None)
    monkeypatch.setattr(offer_pick, "monotonic", lambda: mouse.now)
    monkeypatch.setattr(win, "_drawn", {})
    monkeypatch.setattr(win, "find_game_window", lambda: 71)
    monkeypatch.setattr(win, "client_rect", lambda hwnd: mouse.rect)
    monkeypatch.setattr(win, "is_foreground", lambda hwnd: mouse.hwnd == hwnd)
    monkeypatch.setattr(win, "foreground_window", lambda: mouse.hwnd)
    monkeypatch.setattr(win, "left_button_down", Mock(side_effect=lambda: mouse.down))
    monkeypatch.setattr(win, "read_cursor_pos", Mock(side_effect=lambda: mouse.pos))
    monkeypatch.setattr(capture, "grab", lambda _: np.arange(300, dtype=np.uint8).reshape(10, 10, 3))
    monkeypatch.setattr(e, "_save_offer_shot", lambda _: None)
    monkeypatch.setattr(e, "_sync_vision_thread", lambda: None)
    monkeypatch.setattr(e, "_sync_augment_tables", lambda _: None)
    monkeypatch.setattr(det, "check_strip", lambda *_: mouse.offer)

    def cards(ids=("2018", "1152", "1029"), **kwargs):
        det.calibration = Calibration.default(rect.width, rect.height, count=len(ids))
        boxes = [(rect.left+x, rect.top+y, rect.left+r, rect.top+b)
                 for x, y, r, b in det.calibration.pixel_boxes(rect.width, rect.height)]
        mouse.offer = Offer(list(ids), [""]*len(ids), [100.]*len(ids), boxes, **kwargs)

    def scan():
        return e._observed_scan(det, rect, full=False, reason="titles", hwnd=71)

    def show(*args, **kwargs):
        cards(*args, **kwargs)
        e._on_offer(scan())

    def poll(down):
        mouse.down = down
        with e._lock:
            e._picker.poll(e.state, e._scan_epoch, det)

    def point(col):
        left, top, right, bottom = mouse.offer.boxes[col]
        return (left+right)//2, bottom+50

    def click(col=0, pos=None):
        mouse.pos = pos or point(col)
        poll(False)
        poll(True)

    def close(reads=3):
        for _ in range(reads):
            e._picker.miss()
        e._on_offer(None)

    return SimpleNamespace(e=e, mouse=mouse, cards=cards, show=show, scan=scan, poll=poll,
                           click=click, point=point, close=close)


def test_vision_closes_only_after_three_misses_and_activates_mage(game, monkeypatch):
    e, m = game.e, game.mouse
    game.cards()
    e._publish_live(e._poll_context("ingame"), LIVE)
    monkeypatch.setattr(e, "_strip_step", lambda *_: 0)
    frames = []

    def wait(_):
        snap = e.snapshot()
        frames.append(snap["picked_augments"])
        if len(frames) == 1:
            game.click()
            m.offer = None
        if len(frames) == 4:
            e._stop.set()

    monkeypatch.setattr(e._stop, "wait", wait)
    e._vision_run()
    e._stop.clear()  # 上面仅停止回放循环，助手仍在运行。
    assert frames == [(), (), (), ("2018",)]
    snap = e.snapshot()
    plan = archmage.plan("22", "ER", e.store.spell_cooldowns)
    assert "150/150" in plan.live_status({"E": 2, "R": 2}, 150, "2018" in snap["picked_augments"])
    assert "点撤销" in augment_links(snap) and "上轮补记" in augment_links(snap)
    e._set(phase="client")
    assert not e.history.read()
    e._publish_lcu(e._poll_context("client"), False)
    assert e.history.read()[0]["augments"] == ["2018"]
    assert not e.snapshot().get("picked_augments")


def test_first_sample_held_edge_only_last_click_and_four_columns(game):
    game.poll(True)
    win.left_button_down.assert_not_called()
    game.show(("2018", "1152", "1029", "1080"))
    game.poll(True)
    game.poll(True)
    win.read_cursor_pos.assert_not_called()
    game.click()
    game.poll(True)
    game.click(3)
    assert win.read_cursor_pos.call_count == 2
    game.e._picker.miss()
    calls = win.left_button_down.call_count
    game.poll(False)
    assert win.left_button_down.call_count == calls
    game.close(2)
    assert game.e.snapshot()["picked_augments"] == ("1080",)


def test_auto_pick_once_undo_and_manual_fallback(game, monkeypatch):
    e = game.e
    confirm = Mock(wraps=e._match.confirm_augment)
    monkeypatch.setattr(e._match, "confirm_augment", confirm)
    for _ in range(2):
        game.show()
        game.click()
        game.close()
        e._on_offer(None)
    confirm.assert_called_once_with("2018")
    sid = e._match.session_id
    assert e.record_augment(sid, "2018", remove=True)
    assert not e.snapshot()["picked_augments"]
    assert e.record_augment(sid, "1152")
    assert e.snapshot()["picked_augments"] == ("1152",)


@pytest.mark.parametrize("delay,confirm", [(.029, True), (.03, True), (.031, False), (.1, False)])
def test_click_during_empty_frame_ocr_not_retroactive(game, monkeypatch, delay, confirm):
    import lolhex.engine as module

    game.show()
    point = game.point(0)
    game.mouse.offer = None

    def scan(*_):
        game.mouse.now += delay
        game.click(pos=point)
        return None

    with monkeypatch.context() as mp:
        mp.setattr(module.time, "monotonic", lambda: game.mouse.now)
        mp.setattr(game.e._detector, "check_strip", scan)
        assert game.scan() is None
    game.close()
    assert game.e.snapshot()["picked_augments"] == (("2018",) if confirm else ())


def test_auto_pick_combination_and_manual_override(game, monkeypatch):
    e = game.e
    playstyles = styles()
    monkeypatch.setattr(e.store.playstyles, "get", lambda _: playstyles)
    game.show()
    game.click(1)
    game.close()
    game.show(("1080", "2128", "1029"))
    assert e.snapshot()["evaluation"]["slots"][0]["combo_with"] == ("1152",)
    game.click()
    assert e.record_augment(e._match.session_id, "2128")
    game.show(("1080", "2128", "1029"))
    game.click()
    game.close()
    assert e.snapshot()["picked_augments"] == ("1152", "2128")


@pytest.mark.parametrize("reason", [
    "changed", "group", "pending", "masked", "manual", "paused", "lost", "close_background",
    "discard", "timeout", "exit", "mode", "rescan", "moved", "short", "black", "shards",
])
def test_unconfirmed_click_is_never_committed(game, monkeypatch, reason):
    e, m = game.e, game.mouse
    game.show()
    game.click()
    assert e._picker.candidate == (0, "2018", m.now)
    if reason == "changed":
        game.show(("2128", "1152", "1029"))
        game.show()
    elif reason == "group":
        game.show(group_changed=True)
        game.show()
    elif reason == "pending":
        game.show(pending_columns=(True, False, False))
        game.show()
    elif reason == "masked":
        e._mask_offer_columns([True, False, False])
        game.show()
    elif reason == "manual":
        e.correct_slot(0, "2128")
    elif reason == "paused":
        e.state["vision"]["status"] = "paused"
        game.poll(False)
        e.state["vision"]["status"] = "scanning"
    elif reason == "lost":
        m.hwnd = 9
        game.poll(False)
        m.hwnd = 71
    elif reason == "close_background":
        m.hwnd = 9
    elif reason == "discard":
        e._discard_scan(e._detector, e.state["offer"]["_scan_context"], "过期")
    elif reason == "timeout":
        m.now += 3.501
    elif reason == "exit":
        e._set(phase="client")
        e._set(phase="ingame")
    elif reason == "mode":
        e._set_mode(False)
    elif reason == "rescan":
        e.rescan()
    elif reason == "moved":
        m.rect = replace(m.rect, left=100)
    elif reason in ("black", "shards"):
        m.offer = None
        if reason == "black":
            monkeypatch.setattr(capture, "is_blank", lambda _: True)
        else:
            monkeypatch.setattr(AugmentDetector, "shard_screen", (100., (), ()))
        assert game.scan() is None
    game.close(2 if reason == "short" else 3)
    assert not e._match.snapshot.picked_augments and not e._picker.active.is_set()


@pytest.mark.parametrize("area", ["panel", "refresh", "gap", "unknown", "outside", "pending"])
def test_only_card_body_can_be_picked(game, area):
    game.show()
    x, y = game.point(0)
    if area == "panel":
        win.set_drawn("ControlPanel", [win.Rect(x-5, y-5, 10, 10)])
    elif area == "refresh":
        y = game.mouse.rect.top + int(.71 * game.mouse.rect.height)
    elif area == "gap":
        x = (x + game.point(1)[0]) // 2
    elif area == "unknown":
        game.show((None, "1152", "1029"))
    elif area == "outside":
        y = game.mouse.rect.top - 1
    elif area == "pending":
        game.show(pending_columns=(True, False, False))
    game.click(pos=(x, y))
    game.close()
    assert not game.e.snapshot()["picked_augments"]


def test_unknown_card_cancels_previous_click(game):
    game.show(("2018", None, "1029"))
    game.click(0)
    assert game.e._picker.candidate
    game.click(1)
    game.close()
    assert not game.e.snapshot()["picked_augments"]


def test_click_outside_or_pending_does_not_override_valid_pick(game):
    game.show(pending_columns=(False, True, False))
    game.click(0)
    candidate = game.e._picker.candidate
    game.click(1)
    game.click(pos=(game.mouse.rect.left + 5, game.mouse.rect.bottom - 5))
    game.e._mask_offer_columns((False, False, True))
    game.show(("2018", "1152", "2128"))
    assert candidate and game.e._picker.candidate == candidate
    game.close()
    assert game.e.snapshot()["picked_augments"] == ("2018",)


@pytest.mark.parametrize("delay,confirm", [(3.49, True), (3.51, False)])
def test_close_grace_uses_click_time_only(game, delay, confirm):
    game.show()
    game.mouse.now += 1
    game.click()
    game.e._picker.miss()
    game.mouse.now += delay
    game.poll(False)
    game.close(2)
    assert bool(game.e.snapshot()["picked_augments"]) == confirm


@pytest.mark.parametrize("dy,accepted", [(.24, True), (.25, False), (.30, False)])
def test_card_bottom_boundary(game, dy, accepted):
    game.show()
    x, y, r, b = game.mouse.offer.boxes[0]
    game.click(pos=((x+r)//2, (y+b)//2 + int(dy * game.mouse.rect.height)))
    game.close()
    assert bool(game.e.snapshot()["picked_augments"]) == accepted


def test_pick_loop_waits_for_stable_screen(game, monkeypatch):
    e = game.e
    game.show()
    game.mouse.pos = game.point(1)
    delays = []

    def wait(delay):
        delays.append(delay)
        game.mouse.down = True
        if len(delays) == 2:
            e._stop.set()

    monkeypatch.setattr(e._stop, "wait", wait)
    e._pick_loop()
    assert delays == [.016, .016]
    win.read_cursor_pos.assert_called_once_with()
    assert e._picker.candidate == (1, "1152", game.mouse.now)
    assert e._take_rescan() == "hot"
