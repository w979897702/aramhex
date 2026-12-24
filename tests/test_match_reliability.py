"""从选人到加载、局内的离线状态回放。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lolhex import diagnostics, lcu
from lolhex.config import Settings
from lolhex.data.playstyles import item_metadata
from lolhex.engine import Engine
from lolhex.liveclient import LiveSnapshot
from lolhex.ui.data_status import data_status_html
from lolhex.ui.mainwindow import MainWindow
from lolhex.ui.overlay import Overlay


@pytest.fixture
def engine(monkeypatch, tmp_path, store):
    monkeypatch.setattr(lcu, "_client_pid", lambda: pytest.fail("禁止读取真实客户端"))
    monkeypatch.setattr(Engine, "_prefetch_hero", lambda *a: None)
    monkeypatch.setattr(store.playstyles, "get", lambda _: None)
    eng = Engine(Settings(), home=tmp_path, store=store)
    eng._set(phase="client")
    yield eng
    eng.stop()


def client(eng, value, status=None):
    eng._publish_lcu(eng._poll_context("client"), value, status)


SELECT = lcu.LcuChampSelect("17", ("17",), (), "31", "ARAM", 12)
LIVE = LiveSnapshot("Teemo", 123, 450, 9, False, (3003,), "KIWI")


@pytest.mark.parametrize("mode,mid", [("CLASSIC", 11), ("TFT", 22), ("CHERRY", 30), ("URF", 12), ("", 11)])
def test_non_target_selection_and_game_silent(engine, mode, mid):
    client(engine, replace(SELECT, game_mode=mode, map_id=mid))
    assert not engine.snapshot()["mode_allowed"] and engine._item_set_tick() is None
    engine._set(phase="ingame")
    assert not engine.snapshot()["mode_allowed"]
    engine._publish_live(engine._poll_context("ingame"), replace(LIVE, game_mode=mode))
    engine._publish_live(engine._poll_context("ingame"), None)
    assert not engine.snapshot()["mode_allowed"]
    engine._shop = Mock()
    engine._shop_step(None, 1, False)
    engine._shop.scan.assert_not_called()
    overlay = Mock(visible=True, engine=engine)
    Overlay._tick(overlay)
    for surface in (overlay.panel, overlay.badges, overlay.champ):
        surface.hide.assert_called_once()
    overlay.panel.update_from.assert_not_called()


def test_unknown_mode_then_live_confirmation(engine):
    engine.settings.scan_when_mode_unknown = False
    client(engine, replace(SELECT, game_mode="", map_id=0))
    assert not engine.snapshot()["mode_allowed"]
    engine.settings.scan_when_mode_unknown = True
    assert engine.snapshot()["mode_allowed"]
    engine._set(phase="ingame", shop_open=True)
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, replace(LIVE, game_mode="CLASSIC"))
    snap = engine.snapshot()
    assert not snap["mode_allowed"] and not snap["shop_open"]
    engine._publish_live(epoch, LIVE)
    assert engine.snapshot()["mode_allowed"]


def test_preview_lock_restore_and_hero_correction(engine):
    engine.search_hero("1")
    assert engine.snapshot()["hero_source"] == "preview"
    client(engine, SELECT)
    assert engine.state["hero_id"] == "17"
    engine.search_hero("1")
    client(engine, SELECT)
    assert engine.state["hero_id"] == "17" and engine.snapshot()["preview_hero_id"] == "1"
    client(engine, replace(SELECT, session_id="32"))
    assert engine.state["hero_id"] == "17"
    engine.search_hero("1")
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, LIVE)
    assert engine.state["hero_id"] == "17"
    engine._publish_live(epoch, replace(LIVE, is_dead=True))
    engine.search_hero("1")
    engine._publish_live(epoch, LIVE)
    assert engine.snapshot()["hero_manual"] and engine.state["hero_id"] == "1"
    assert engine._poll_context("ingame") == epoch
    assert engine.snapshot()["owned_items"] == (3003,) and engine.snapshot()["death_seq"] == 1
    engine.set_hero(None)
    assert engine.state["hero_id"] == "17" and not engine.snapshot()["hero_manual"]


@pytest.mark.parametrize("phase", ["GameStart", "InProgress"])
def test_launch_gap_is_bounded_and_lobby_releases(engine, monkeypatch, phase):
    now = [500.]
    monkeypatch.setattr("lolhex.engine.time.monotonic", lambda: now[0])
    window = SimpleNamespace(engine=engine)
    client(engine, SELECT)
    client(engine, lcu.LcuPhase(phase))
    assert not engine.state["champ_select"] and MainWindow._busy(window)
    now[0] += 44
    client(engine, lcu.LcuPhase(phase))
    assert MainWindow._busy(window)
    now[0] += 2
    assert not MainWindow._busy(window)
    client(engine, SELECT)
    client(engine, lcu.LcuPhase(phase))
    client(engine, lcu.LcuPhase("Lobby"))
    assert not MainWindow._busy(window)


@pytest.mark.parametrize("status", ["permission_denied", "api_error", "not_running"])
def test_lcu_status(engine, status):
    client(engine, None, status)
    assert engine.snapshot()["lcu_status"] == status
    assert not engine.snapshot()["lcu_connected"]
    client(engine, SELECT)
    assert engine.snapshot()["lcu_status"] == "connected"


def test_ocr_preview_survives_until_next_session(engine, monkeypatch):
    now = [123.]
    monkeypatch.setattr("lolhex.engine.time.monotonic", lambda: now[0])
    cs = {"mine": "17", "team": [], "bench": []}
    engine._apply_champ_select(cs)
    engine.search_hero("1")
    engine._apply_champ_select(cs)
    engine._set_hero_auto("17", "ocr")
    assert engine.state["hero_id"] == "17" and not engine._manual_hero
    assert engine.snapshot()["preview_hero_id"] == "1"
    engine.set_hero(None)
    assert engine.state["hero_id"] == "17"
    engine.search_hero("1")
    engine._apply_champ_select(False)
    now[0] += engine.CS_NEW_AFTER + 1
    engine._apply_champ_select(cs)
    assert engine.state["hero_id"] == "17"
    client(engine, SELECT)
    engine.search_hero("1")
    client(engine, lcu.LcuPhase("GameStart"))
    engine.set_hero(None)
    assert engine.state["hero_id"] == "17"


def test_active_metadata_falls_back_per_row():
    table = {"3003": {"total": 1234}}
    store = SimpleNamespace(dataset=SimpleNamespace(optional_table=lambda _: table))
    assert item_metadata(store)["3003"]["total"] == 1234
    assert item_metadata(store)["3070"] == item_metadata()["3070"]
    store.dataset = None
    assert item_metadata(store)["3003"] == item_metadata()["3003"]


@pytest.mark.parametrize("game,stats,warn", [("16.9", "16.10", False), ("16.10", "16.9", True),
                                              ("16.10", "16.10.0", False), ("17.xx", "16.9", False),
                                              ("16.10", "损坏", False), ("16.10", "x1.1", False)])
def test_patch_order(game, stats, warn):
    result = data_status_html(dict(dataset=True, patch=game, dataset_patch=stats))
    assert ("统计数据还没更新" in result) is warn


def test_runtime_context_does_not_query_wmi(monkeypatch):
    monkeypatch.setattr(diagnostics.platform, "release", lambda: pytest.fail("不应查询 WMI"))
    monkeypatch.setattr(diagnostics.platform, "system", lambda: pytest.fail("不应查询 WMI"))
    release = Mock(return_value="11")
    monkeypatch.setattr(diagnostics, "windows_release", release)
    diagnostics.runtime_context(Settings())
    release.assert_called_once()


def test_health_reset_and_snapshot_isolation(engine):
    assert engine.snapshot()["vision"]["blank"] is None
    engine.state["vision"]["blank"] = True
    snap = engine.snapshot()
    snap["vision"]["blank"] = False
    assert engine.state["vision"]["blank"]
    engine._on_game_end()
    assert engine.snapshot()["vision"]["blank"] is None
    client(engine, SELECT)
    engine._set(phase=None)
    snap = engine.snapshot()
    assert (snap["target_mode"], snap["lcu_phase"], snap["lcu_status"]) == (None, "", "not_running")
    engine.settings.client_data_enabled = False
    engine.local_settings_changed()
    assert engine.snapshot()["lcu_status"] == "disabled"
    engine.settings.client_data_enabled = True
    engine.local_settings_changed()
    assert engine.snapshot()["lcu_status"] == "not_running"


def test_tick_reads_one_snapshot():
    snap = Mock(return_value={"phase": "client"})
    win = SimpleNamespace(engine=SimpleNamespace(snapshot=snap), _modal_open=lambda: False,
                          _deferred_cloud={}, _deferred_toast=None, _cloud_popups=Mock())
    MainWindow._notify_tick(win)
    snap.assert_called_once()
    win._cloud_popups.assert_called_once()


def test_first_successful_frame_sets_health(engine, monkeypatch):
    import numpy as np
    from lolhex.vision import capture
    from lolhex.vision.window import Rect
    frame = np.arange(600, dtype=np.uint8).reshape(10, 20, 3)
    monkeypatch.setattr(capture, "grab", lambda *_: frame)
    detector = SimpleNamespace(scan_full=lambda *a: None, confirmed_for=lambda *a: True)
    engine._observed_scan(detector, Rect(0, 0, 20, 10), full=True, reason="离线健康检查")
    assert engine.snapshot()["vision"]["blank"] is False
