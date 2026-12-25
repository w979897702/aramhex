"""只回放内存样本，不读取真实窗口、进程或网络。"""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from lolhex import comp, i18n, lcu
from lolhex.item_sets import block_fingerprints
from lolhex.vision import capture, detector, shop_detect, window
from test_item_sets import STYLES
from test_match_reliability import LIVE, SELECT, client, engine  # noqa: F401
from test_strip_read import _detector


def start(engine, monkeypatch):
    monkeypatch.setattr(engine.store.playstyles, "get", lambda _: STYLES)
    engine._set(phase="ingame", hero_id="17", selected_style="crit", manual_lock=True,
                lcu_phase="Lobby", lcu_status="connected", imported_hero_id="17",
                imported_style_keys={"crit"}, imported_set_count=1, imported_styles={"crit": "暴击流"})
    engine._imported_playstyles = STYLES
    engine._imported_blocks = block_fingerprints("17", STYLES)
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, LIVE)
    engine._set(previous_choices=("2018",))
    assert engine.record_augment(epoch[0], "2018")
    engine.dismiss_counters(epoch[0], ("回复较多 · 重伤",))
    return epoch


@pytest.mark.parametrize("signal", [None, lcu.LcuPhase("Reconnect"), lcu.LcuPhase("InProgress")])
def test_reconnect_only_after_confirmed_hero_and_clock(engine, monkeypatch, signal):
    old = start(engine, monkeypatch)
    original = engine._match
    engine._set(phase=None)
    engine._set(phase="client")
    client(engine, signal)
    assert not engine.history.read() and engine.snapshot()["launching"]
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, None)
    assert not engine.snapshot()["picked_augments"]
    engine._publish_live(epoch, replace(LIVE, game_time=LIVE.game_time - 5))
    snap = engine.snapshot()
    assert engine._match is original and snap["picked_augments"] == ("2018",)
    assert snap["dismissed_counters"] == ("heal",)
    assert snap["selected_style"] == "crit" and snap["manual_lock"]
    assert snap["shop_set_covered"] and snap["shop_set_name"] == "暴击流"
    engine._publish_live(old, replace(LIVE, result="Lose"))
    assert not engine.history.read()
    engine._publish_live(engine._poll_context("ingame"), replace(LIVE, result="Win"))
    engine._set(phase="client")
    row, = engine.history.read()
    assert row["result"] == "Win" and row["augments"] == ["2018"]
    assert engine._suspended is None


@pytest.mark.parametrize("signal", [False, SELECT, lcu.LcuPhase("Lobby"), lcu.LcuPhase("EndOfGame"),
                                    lcu.LcuPhase("None"), lcu.LcuPhase("ChampSelect")])
def test_new_client_signal_settles_once(engine, monkeypatch, signal):
    stale = engine._poll_context("client")
    start(engine, monkeypatch)
    engine._set(phase="client")
    engine._publish_lcu(stale, False)
    assert not engine.history.read()
    client(engine, signal)
    client(engine, signal)
    row, = engine.history.read()
    assert row["result"] == "unknown" and row["style"] == "暴击流"
    assert engine._suspended is None and not engine.snapshot()["manual_lock"]
    if signal == SELECT:
        assert engine.snapshot()["hero_id"] == SELECT.mine


@pytest.mark.parametrize("new", [replace(LIVE, game_time=LIVE.game_time - 5.01),
                                 replace(LIVE, hero_name="Annie"), replace(LIVE, game_mode="CLASSIC")])
def test_new_match_does_not_restore_old_state(engine, monkeypatch, new):
    old = start(engine, monkeypatch)
    engine._set(phase="client")
    engine._set(phase="ingame")
    engine._publish_live(engine._poll_context("ingame"), new)
    snap = engine.snapshot()
    assert snap["match"].session_id != old[0]
    assert not snap["picked_augments"] and not snap["dismissed_counters"] and not snap["manual_lock"]
    assert not snap["shop_set_covered"] and not snap["imported_hero_id"]
    row, = engine.history.read()
    assert row["hero_id"] == "17" and row["augments"] == ["2018"]


@pytest.mark.parametrize("event", ["clock", "client", "live", "stop", "ocr"])
def test_suspension_ends_once(engine, monkeypatch, event):
    now = [100.]
    monkeypatch.setattr("lolhex.engine.time.monotonic", lambda: now[0])
    start(engine, monkeypatch)
    engine._set(phase="client")
    client(engine, None)
    now[0] += 119.99
    engine._set(phase="client")
    assert engine._suspended and not engine.history.read()
    if event == "live":
        engine._set(phase="ingame")
    if event not in ("stop", "ocr"):
        now[0] += .02
    if event == "clock":
        engine._set(phase="client")
    elif event == "client":
        client(engine, lcu.LcuPhase("Reconnect"))
    elif event == "live":
        engine._publish_live(engine._poll_context("ingame"), LIVE)
        assert not engine.snapshot()["picked_augments"]
    elif event == "ocr":
        engine._apply_champ_select({"mine": "1", "team": [], "bench": []})
    else:
        engine.stop()
    assert engine._suspended is None and len(engine.history.read()) == 1
    engine.stop()
    assert len(engine.history.read()) == 1


def test_suspended_game_respects_local_settings_and_clear(engine, monkeypatch):
    start(engine, monkeypatch)
    engine._set(phase="client")
    monkeypatch.setattr(lcu, "remove_item_sets", lambda: (True, "已清除"))
    assert engine.clear_item_sets_async().result(3)[0]
    engine._set(phase="ingame")
    engine._publish_live(engine._poll_context("ingame"), LIVE)
    assert not engine.snapshot()["shop_set_covered"]
    engine._set(phase="client")
    engine.settings.match_data_enabled = False
    engine.local_settings_changed()
    engine.stop()
    assert not engine.history.read()


def test_reconnect_merges_temporary_picks_and_refreshes(engine, monkeypatch):
    start(engine, monkeypatch)
    engine._set(phase="client")
    engine._set(phase="ingame")
    engine._match.confirm_augment("2018")
    engine._match.confirm_augment("1152")
    engine._prefetch_hero = Mock()
    engine._publish_live(engine._poll_context("ingame"), LIVE)
    engine._prefetch_hero.assert_called_once_with("17")
    assert engine.snapshot()["picked_augments"] == ("2018", "1152")
    engine._set(phase="client")
    engine._data_wake.clear()
    engine.settings.match_data_enabled = False
    engine.local_settings_changed()
    assert engine._suspended is None and engine._data_wake.is_set()


def test_smart_shop_coverage_uses_actual_blocks(engine, monkeypatch):
    start(engine, monkeypatch)
    scan = Mock(return_value=True)
    monkeypatch.setattr(shop_detect.ShopDetector, "scan", scan)
    engine._set(shop_open=True)
    engine._shop_step(None, 1, False)
    scan.assert_not_called()
    assert not engine.state["shop_open"]
    engine._set(full_assist_session=engine._match.session_id)
    engine._shop_step(None, 2, False)
    scan.assert_called_once()
    engine._set(full_assist_session=None)
    newer = replace(STYLES, builds=(STYLES.builds[0], replace(STYLES.builds[1], core=STYLES.builds[0].core)))
    monkeypatch.setattr(engine.store.playstyles, "get", lambda _: newer)
    assert not engine.snapshot()["shop_set_covered"]
    engine._shop_step(None, 3, False)
    assert scan.call_count == 2 and engine.state["shop_open"]
    engine._set(selected_style="ap")
    engine._shop_step(None, 4, False)
    assert scan.call_count == 2 and not engine.state["shop_open"]
    engine.settings.overlay_assist_mode = "always"
    engine._shop_step(None, 5, False)
    assert scan.call_count == 3


@pytest.mark.parametrize("phase,scan", [("Lobby", False), ("InProgress", False), ("None", False),
                                        ("ChampSelect", True), ("ReadyCheck", True), ("", True)])
def test_skip_only_known_nonselect_phases(engine, monkeypatch, phase, scan):
    monkeypatch.setattr(window, "find_game_window", lambda: None)
    monkeypatch.setattr(window, "find_client_window", lambda: 10)
    monkeypatch.setattr(window, "is_foreground", lambda _: True)
    engine._champ_select_scan = Mock()
    release = Mock()
    monkeypatch.setattr(capture, "release", release)
    engine._set(lcu_status="connected", lcu_phase=phase)
    engine._observe_once()
    assert engine._champ_select_scan.called == scan
    assert release.called != scan
    engine._set(lcu_status="api_error")
    engine._observe_once()
    assert engine._champ_select_scan.call_count == 1 + scan


def test_observer_releases_capture_on_phase_change(engine, monkeypatch):
    release = Mock()
    monkeypatch.setattr(capture, "release", release)
    monkeypatch.setattr(window, "find_game_window", lambda: 10)
    monkeypatch.setattr(window, "find_client_window", lambda: None)

    def wait(_):
        release.assert_called_once()
        engine._stop.set()

    monkeypatch.setattr(engine._stop, "wait", wait)
    engine._observer_loop()


@pytest.mark.parametrize("text,conf,reads", [("地形", .449, 1), ("地形", .45, 3), (" ", 1., 1),
                                             ("连锁反应", .1, 3)])
def test_probe_uses_confidence_only_for_unmatched(monkeypatch, text, conf, reads):
    det, ocr, rect, strip = _detector(monkeypatch, [], [None]*3)
    ocr.recognize = Mock(return_value=(text, conf))
    det.check_strip(strip, rect)
    assert ocr.recognize.call_count == reads


def test_ultrawide_band_and_cached_crosses():
    for w in (1280, 1920, 2560, 3840):
        left, _, right, _ = detector._band(w, 1080)
        assert left + right == pytest.approx(w, abs=1)
        assert right - left == pytest.approx(min(w, 1080 * (3 * detector.CARD_SPACING_H + .34)), abs=1)
    crosses = shop_detect._cross_templates()
    assert crosses is shop_detect._cross_templates() and [len(c) for c in crosses] == [10, 14, 18]


@pytest.mark.parametrize("locale", ["zh_MY", "ja_JP"])
def test_shards_in_bundled_locales(locale):
    titles = i18n._table()["shards"][locale]
    for role, expected in [("mage", 3), ("marksman", 4), ("support", 3), ("tank", 5), ("assassin", 3)]:
        hints = comp.shard_hints(titles, None, [role], {})
        assert sum(map(bool, hints)) == expected
