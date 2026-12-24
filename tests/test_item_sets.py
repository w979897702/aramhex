"""商店配装离线测试，任何测试都不能访问真实客户端。"""
import copy
import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from lolhex import item_sets, lcu, liveclient
from lolhex.config import Settings
from lolhex.data.playstyles import HeroPlaystyles, ItemEntry, PlaystyleBuild, SpecialPlay
from lolhex.engine import Engine
from lolhex.ui.mainwindow import MainWindow


def entries(*ids):
    return tuple(ItemEntry(i, str(i)) for i in ids)


BUILD = PlaystyleBuild("ap", "法术流", starter=entries(1056, 1056), core=entries(3003, 3084, 3115),
                       items=entries(3003, 3084, 3115, 3135, 3135, -1, 0, True), boots=entries(3020),
                       skill_order="主E副W")
CRIT = PlaystyleBuild("crit", "暴击流", win_rate=.534, core=entries(3031), items=entries(3031))
SPECIAL = SpecialPlay("r", "大腕暴击R流", "", ("贪欲束缚",), (), entries(3031, 3094))
STYLES = HeroPlaystyles("17", "teemo", "ap", (BUILD, CRIT), (SPECIAL,))
PATH = "/lol-item-sets/v1/item-sets/42/sets"
PLAYER = [{"uid": "wegame-1", "title": "助手以外", "extra": [{"id": "3031"}]},
          {"title": "暴击流 53.4%"}, {"uid": "frank-aramhex-2", "blocks": []}]
EXISTING = {"accountId": 18, "timestamp": 1, "other": {"keep": True},
            "itemSets": [PLAYER[0], {"uid": "aramhex-1-ap"}, *PLAYER[1:]]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(lcu, "_client_pid", lambda: None)
    monkeypatch.setattr(lcu, "_process_cmdline", lambda pid: pytest.fail("禁止访问真实进程"))
    monkeypatch.setattr(liveclient, "HTTPSConnection", lambda *a, **kw: pytest.fail("禁止访问真实客户端"))


def test_build_independent_sets_and_blocks():
    sets = item_sets.build_item_sets("17", "提莫", STYLES)
    assert [s["uid"] for s in sets] == ["aramhex-17-ap", "aramhex-17-crit", "aramhex-17-special:r"]
    assert [s["title"] for s in sets] == ["法术流", "暴击流 53.4%", "特殊·大腕暴击R流"]
    assert sets[0]["sortrank"] > sets[1]["sortrank"] > sets[2]["sortrank"]
    for s in sets:
        assert s["associatedChampions"] == [17] and s["associatedMaps"] == [12]
        assert s["type"] == "custom" and s["mode"] == "any" and s["map"] == "HA" and s["startedFrom"] == "blank"
        for block in s["blocks"]:
            assert block["items"]
            for item in block["items"]:
                assert item == {"id": str(int(item["id"])), "count": 1} and int(item["id"]) > 0
    blocks = sets[0]["blocks"]
    assert [b["type"] for b in blocks] == ["出门装 · 加点 主E副W", "核心三件", "后续推荐", "鞋子"]
    assert [i["id"] for i in blocks[0]["items"]] == ["1056", "3070", "3084"]
    assert blocks[2]["items"] == [{"id": "3135", "count": 1}]
    assert [b["type"] for b in sets[1]["blocks"]] == ["核心三件"]
    assert len(sets[2]["blocks"]) == 1 and sets[2]["blocks"][0]["type"] == "必备海克斯：贪欲束缚"


@pytest.mark.parametrize("rate,title", [(None, "暴击流"), (0, "暴击流 0.0%"), (.5348, "暴击流 53.5%")])
def test_title_changes_without_changing_uid_or_player_sets(rate, title):
    styles = replace(STYLES, builds=(replace(CRIT, win_rate=rate),))
    rows = item_sets.build_item_sets("17", "提莫", styles)
    assert [(row["uid"], row["title"]) for row in rows] == [
        ("aramhex-17-crit", title), ("aramhex-17-special:r", "特殊·大腕暴击R流")]
    player = {"uid": "player-crit", "title": title}
    merged = item_sets.merge_item_sets({"itemSets": [player]}, rows)
    assert item_sets.clear_item_sets(merged)["itemSets"] == [player]


def test_limit_default_and_regular_priority():
    specials = tuple(replace(SPECIAL, id=str(i), required_augments=()) for i in range(8))
    styles = replace(STYLES, specials=specials, builds=(BUILD, replace(CRIT, pick_rate=.8)))
    result = item_sets.build_item_sets("17", "提莫", styles)
    assert len(result) == item_sets.MAX_SETS_PER_HERO == 6
    assert [s["uid"] for s in result] == ["aramhex-17-crit", "aramhex-17-ap"] + [
        f"aramhex-17-special:{i}" for i in range(4)]
    assert result[-1]["blocks"][0]["type"] == "特殊玩法推荐装"
    with pytest.raises(ValueError):
        item_sets.build_item_sets("1", "安妮", STYLES)


def test_non_helper_payload_remains_unchanged():
    before = copy.deepcopy(EXISTING)
    new_sets = item_sets.build_item_sets("17", "提莫", STYLES)
    merged = item_sets.merge_item_sets(EXISTING, new_sets, 123)
    assert merged == {**EXISTING, "itemSets": PLAYER + new_sets, "timestamp": 123}
    assert item_sets.clear_item_sets(merged, 456) == {**EXISTING, "itemSets": PLAYER, "timestamp": 456}
    assert EXISTING == before
    with pytest.raises(ValueError):
        item_sets.merge_item_sets(EXISTING, [{"uid": "player"}])


@pytest.mark.parametrize("bad", [None, [], {}, {"itemSets": None}, {"itemSets": {}},
                                 {"itemSets": [None]}, {"itemSets": [{"uid": 7}]}])
def test_bad_structure_aborts(bad):
    with pytest.raises(ValueError):
        item_sets.clear_item_sets(bad)


@pytest.fixture
def client(monkeypatch, tmp_path):
    lock = tmp_path / "lockfile"
    lock.write_bytes(b"LeagueClient:456:34567:mock-token:https")
    monkeypatch.setattr(lcu, "_client_pid", lambda: 456)
    monkeypatch.setattr(lcu, "_image_path", lambda pid: tmp_path / "LeagueClient.exe" if pid == 456 else None)
    state = SimpleNamespace(calls=[], data=copy.deepcopy(EXISTING), summoner={"summonerId": 42, "accountId": 18},
                            failure=None, before_get=None, threads=[])

    class Local:
        def __init__(self, host, port, timeout, context):
            assert host == "127.0.0.1" and port == 34567 and 0 < timeout <= 1

        def request(self, method, path, headers, body=None):
            state.calls.append((method, path))
            state.threads.append(threading.get_ident())
            assert headers["Authorization"].startswith("Basic ")
            self.path = path
            self.status = 200
            if state.failure == (method, path):
                self.status = 302
            elif method == "PUT":
                assert path == PATH and headers["Content-Type"] == "application/json"
                state.data = json.loads(body)
                self.status = 204
            elif state.before_get:
                state.before_get(path)

        def getresponse(self):
            return self

        def read(self, limit):
            return json.dumps(state.summoner if self.path == lcu.SUMMONER else state.data).encode()

        def close(self):
            pass

    monkeypatch.setattr(liveclient, "HTTPSConnection", Local)
    return state


def test_sync_clear_and_already_empty(client, caplog):
    assert "Authorization" not in repr(lcu._credentials(lcu.client_lockfile()))
    ok, text = lcu.sync_item_sets("17", "提莫", STYLES)
    assert ok and "3 套" in text
    expected = [("GET", lcu.SUMMONER), ("GET", PATH), ("GET", PATH), ("PUT", PATH), ("GET", PATH)]
    assert client.calls == expected
    assert client.data["itemSets"] == PLAYER + item_sets.build_item_sets("17", "提莫", STYLES)
    assert client.data["accountId"] == 18
    client.summoner = {"accountId": "42"}
    assert lcu.remove_item_sets()[0] and client.data["itemSets"] == PLAYER
    assert client.calls == expected * 2
    assert lcu.remove_item_sets()[0] and client.calls == expected * 2 + expected[:2]
    assert "mock-token" not in caplog.text


def test_empty_lockfile_sync_and_clear(client, monkeypatch, caplog):
    lock = lcu.client_lockfile()
    lock.write_bytes(b"")
    calls = []

    def cmdline(pid):
        calls.append(pid)
        return '"--app-port=34567" "--remoting-auth-token=mock-fallback"'

    monkeypatch.setattr(lcu, "_process_cmdline", cmdline)
    assert lcu.sync_item_sets("17", "提莫", STYLES)[0]
    assert client.data["itemSets"] == PLAYER + item_sets.build_item_sets("17", "提莫", STYLES)
    assert lcu.remove_item_sets()[0] and client.data["itemSets"] == PLAYER
    assert calls == [456, 456]
    assert client.calls == [("GET", lcu.SUMMONER), ("GET", PATH), ("GET", PATH), ("PUT", PATH), ("GET", PATH)] * 2
    assert lock.read_bytes() == b"" and "mock-fallback" not in caplog.text


def test_permission_denied_no_request_or_secret(client, monkeypatch, caplog):
    creds = lcu.client_credentials()
    lcu.client_lockfile().write_bytes(b"")

    def denied(pid):
        raise PermissionError("模拟敏感信息")

    monkeypatch.setattr(lcu, "_process_cmdline", denied)
    ok, message = lcu.sync_item_sets("17", "提莫", STYLES)
    assert not ok and "无权限" in message
    assert "模拟敏感信息" not in message + caplog.text
    assert not client.calls
    assert lcu.sync_item_sets("17", "提莫", STYLES, creds=creds)[0]


@pytest.mark.parametrize("failure", [("GET", lcu.SUMMONER), ("GET", PATH), ("GET", PATH), ("PUT", PATH), ("GET", PATH)])
def test_lcu_error_no_redirect_or_blind_write(client, failure):
    client.failure = failure
    assert not lcu.sync_item_sets("17", "提莫", STYLES)[0]
    assert failure in client.calls and client.data == EXISTING
    assert not lcu.remove_item_sets()[0]
    assert failure in client.calls and client.data == EXISTING
    if failure[0] == "PUT":
        assert client.calls[-2:] == [failure, ("GET", PATH)]
    if failure[0] == "GET":
        assert all(method != "PUT" for method, _ in client.calls)


@pytest.mark.parametrize("summoner, data", [({}, EXISTING), ({"summonerId": "../123"}, EXISTING),
                                           ({"summonerId": 42}, {"itemSets": "wrong"})])
def test_malformed_get_never_writes(client, summoner, data):
    client.summoner, client.data = summoner, data
    assert not lcu.sync_item_sets("17", "提莫", STYLES)[0]
    assert not lcu.remove_item_sets()[0]
    assert all(method == "GET" for method, _ in client.calls)


def test_no_client_or_no_equipment():
    assert not lcu.remove_item_sets()[0]
    ok, msg = lcu.sync_item_sets("17", "提莫", STYLES)
    assert not ok and "未检测到" in msg
    empty = replace(STYLES, builds=(), specials=())
    assert not lcu.sync_item_sets("17", "提莫", empty)[0]


@pytest.fixture
def engine(tmp_path, store, monkeypatch):
    eng = Engine(Settings(seen_welcome=True), home=tmp_path, store=store)
    eng._set(phase="client", hero_id="17", champ_select={"mine": "17"})
    monkeypatch.setattr(store.playstyles, "get", lambda hid: STYLES)
    yield eng
    eng.stop()


def test_auto_dedup_and_upgrade_from_fallback(engine, client, monkeypatch):
    monkeypatch.setattr(engine.store.playstyles, "get", lambda hid: None)
    assert engine._item_set_tick() is None
    engine._item_set_candidate = ("17", 0)
    assert engine._item_set_tick().result(3)[0]
    assert len(client.data["itemSets"]) == len(PLAYER) + 1
    assert client.data["itemSets"][-1]["uid"] == "aramhex-17-local"
    assert engine._item_set_tick() is None
    monkeypatch.setattr(engine.store.playstyles, "get", lambda hid: replace(STYLES))
    assert engine._item_set_tick().result(3)[0]
    assert engine._item_set_tick() is None
    assert client.calls.count(("PUT", PATH)) == 2
    assert threading.get_ident() not in client.threads
    assert len(client.data["itemSets"]) == len(PLAYER) + 3


def test_new_lcu_session_releases_clear_suppression(engine, client, monkeypatch):
    monkeypatch.setattr(engine, "_prefetch_hero", lambda _: None)
    current = lcu.LcuChampSelect("17", ("17",), (), "31")
    engine._publish_lcu(engine._poll_context("client"), current)
    assert engine.clear_item_sets_async().result(3)[0]
    engine._publish_lcu(engine._poll_context("client"), current)
    assert engine._item_set_tick() is None and client.data["itemSets"] == PLAYER
    engine._publish_lcu(engine._poll_context("client"), replace(current, session_id="32"))
    assert engine._item_set_tick().result(3)[0]
    assert client.calls.count(("PUT", PATH)) == 2


def test_external_writes_remerge_once_or_abort(client):
    def mutate(path):
        if path == PATH and client.calls.count(("GET", PATH)) == 2:
            client.data["itemSets"].append({"uid": "another"})

    client.before_get = mutate
    assert lcu.sync_item_sets("17", "提莫", STYLES)[0]
    assert client.data["itemSets"][:4] == PLAYER + [{"uid": "another"}]
    assert client.calls.count(("PUT", PATH)) == 1
    client.calls.clear()
    client.before_get = lambda path: client.data["itemSets"].append({"uid": str(len(client.calls))})
    assert lcu.remove_item_sets() == (False, lcu.CONFLICT)
    assert client.calls.count(("GET", PATH)) == 3
    assert ("PUT", PATH) not in client.calls


@pytest.mark.parametrize("applied", [True, False])
def test_put_timeout_readback_before_retry(engine, client, monkeypatch, applied):
    original = lcu._put_item_sets

    def timeout(*args):
        if applied:
            original(*args)
        raise TimeoutError

    monkeypatch.setattr(lcu, "_put_item_sets", timeout)
    ok, message = engine._item_set_tick().result(3)
    assert ok is applied and client.calls[-1] == ("GET", PATH)
    if not applied:
        assert message == lcu.UNCONFIRMED
        assert engine._item_set_last is None
    assert engine._item_set_tick() is None


def test_retry_backoff_capped_and_reset(engine, client, monkeypatch):
    now = [100.]
    monkeypatch.setattr("lolhex.engine.time.monotonic", lambda: now[0])
    client.failure = ("GET", PATH)
    for _ in range(3):
        assert not engine._item_set_tick().result(3)[0]
        assert engine._item_set_last is None and engine._item_set_tick() is None
        now[0] += 2.1
    assert engine._item_set_tick() is None
    assert client.calls.count(client.failure) == 3
    client.failure = None
    engine._reset_item_sets()
    assert engine._item_set_tick().result(3)[0]
    assert engine._item_set_tick() is None


def test_transient_failure_recovers(engine, client):
    client.failure = ("GET", PATH)
    assert not engine._item_set_tick().result(3)[0]
    engine._item_set_retries["17"] = (1, 0)
    client.failure = None
    assert engine._item_set_tick().result(3)[0]
    assert engine._item_set_tick() is None


def test_manual_import_cancels_on_last_second_swap(engine, client):
    def swap(path):
        if path == PATH and client.calls.count(("GET", PATH)) == 2:
            engine._set(hero_id="1")
    client.before_get = swap
    assert not engine.import_item_sets_async("17").result(3)[0]
    assert ("PUT", PATH) not in client.calls


def test_game_start_keeps_inflight_import(engine, client):
    def launch(path):
        if path == PATH and client.calls.count(("GET", PATH)) == 1:
            engine._publish_lcu(engine._poll_context("client"), lcu.LcuPhase("GameStart"))
            engine._set(phase="ingame", champ_select=None)

    client.before_get = launch
    assert engine._item_set_tick().result(3)[0]
    assert client.calls.count(("PUT", PATH)) == 1
    assert engine._item_set_tick() is None


def test_no_auto_in_lobby_mismatch_game_or_disabled(engine, client):
    for state in ({"champ_select": None}, {"champ_select": {"mine": None}}, {"champ_select": {"mine": "1"}},
                  {"phase": "ingame", "champ_select": {"mine": "17"}}):
        engine._set(**state)
        assert engine._item_set_tick() is None
    engine._set(phase="client", champ_select={"mine": "17"})
    engine.settings.item_set_auto_import = False
    assert engine._item_set_tick() is None and not client.calls
    assert engine.import_item_sets_async("17").result(3)[0]
    engine.settings.client_data_enabled = False
    engine.settings.item_set_auto_import = True
    assert engine._item_set_tick() is None
    assert not engine.import_item_sets_async("17").result(3)[0]
    assert engine.clear_item_sets_async().result(3)[0] and client.data["itemSets"] == PLAYER
    engine.settings.client_data_enabled = True
    assert engine._item_set_tick() is None
    engine._clear_selection()
    engine._set(hero_id="17", champ_select={"mine": "17"})
    assert engine._item_set_tick().result(3)[0]


@pytest.mark.parametrize("change", ["toggle", "hero", "phase"])
def test_cancelled_read_can_import_again(engine, client, change):
    def cancel(path):
        if path == PATH:
            if change == "toggle":
                engine.settings.item_set_auto_import = False
            elif change == "hero":
                engine._set(hero_id="1", champ_select={"mine": "1"})
            else:
                engine._set(phase="ingame")

    client.before_get = cancel
    assert not engine._item_set_tick().result(3)[0]
    assert client.calls == [("GET", lcu.SUMMONER), ("GET", PATH)]
    client.before_get = None
    engine.settings.item_set_auto_import = True
    engine._set(phase="client", hero_id="17", champ_select={"mine": "17"})
    assert engine._item_set_tick().result(3)[0]
    assert client.calls.count(("PUT", PATH)) == 1
    assert engine._item_set_tick() is None


def test_clear_during_get_cancels_auto_without_holding_engine_lock(engine, client):
    entered, release = threading.Event(), threading.Event()

    def wait(path):
        if path == PATH:
            entered.set()
            assert release.wait(3)

    client.before_get = wait
    auto = engine._item_set_tick()
    try:
        assert entered.wait(2)
        assert engine._lock.acquire(timeout=.3)
        engine._lock.release()
        assert engine._item_set_tick() is None
        clear = engine.clear_item_sets_async()
        assert not clear.done()
    finally:
        release.set()
    assert not auto.result(3)[0] and clear.result(3)[0]
    assert client.calls.count(("PUT", PATH)) == 1
    assert engine._item_set_tick() is None and client.data["itemSets"] == PLAYER


def test_window_controls_and_callbacks(engine, client, registry, monkeypatch):
    app = QApplication.instance() or QApplication([])
    win = MainWindow(engine, SimpleNamespace(set_visible=lambda *_: None))
    win.timer.stop()
    try:
        win.show()
        win.refresh()
        auto = win.local_options["item_set_auto_import"]
        read = win.local_options["client_data_enabled"]
        assert auto.isChecked() and auto.isEnabled() and win.btn_import_item_sets.isEnabled()
        auto.click()
        assert not Settings.load().item_set_auto_import
        win.btn_import_item_sets.click()
        engine._item_set_pool.submit(lambda: None).result(3)
        app.processEvents()
        assert "已导入" in win.item_set_status.text() and client.data["itemSets"] != PLAYER
        read.click()
        assert not auto.isEnabled() and not win.btn_import_item_sets.isEnabled()
        win.btn_clear_item_sets.click()
        engine._item_set_pool.submit(lambda: None).result(3)
        app.processEvents()
        assert client.data["itemSets"] == PLAYER and win.save_hint.text() == "清除完成"
        read.click()
        assert auto.isEnabled() and not auto.isChecked()
    finally:
        win.hide()
        win.deleteLater()
        app.processEvents()


def test_import_coverage_and_preview_while_writing(engine, client, monkeypatch):
    monkeypatch.setattr(engine, "_prefetch_hero", lambda hid: None)
    engine._set(selected_style="crit", manual_lock=True)
    def preview(path):
        if path == PATH and client.calls.count(("GET", PATH)) == 1:
            engine.search_hero("1")
            assert engine.state["preview_hero_id"] == "1"
            assert engine.state["selected_style"] == "crit" and engine.state["manual_lock"]
    client.before_get = preview
    assert engine._item_set_tick().result(3)[0]
    before = engine.snapshot()
    assert before["imported_hero_id"] == "17" and before["imported_set_count"] == 3
    assert before["imported_style_keys"] == {"ap", "crit", SPECIAL.key} and not before["shop_set_covered"]
    engine._publish_lcu(engine._poll_context("client"), lcu.LcuPhase("GameStart"))
    engine._set(phase="ingame", champ_select=None)
    engine._set(match=replace(engine.state["match"], suggested_style=SPECIAL.key))
    snap = engine.snapshot()
    assert snap["shop_set_covered"] and snap["shop_set_name"] == "暴击流 53.4%"
    assert snap["suggested_shop_set_name"] == "特殊·大腕暴击R流"
    engine._set(hero_id="1")
    assert not engine.snapshot()["shop_set_covered"]
    engine._set(hero_id="17")
    assert engine.snapshot()["shop_set_covered"]
    engine._set(phase="client")
    assert not engine.snapshot()["imported_set_count"]


def test_only_actual_written_styles_are_covered(engine, client, monkeypatch):
    extra = tuple(replace(SPECIAL, id=str(i)) for i in range(7))
    styles = replace(STYLES, specials=extra)
    monkeypatch.setattr(engine.store.playstyles, "get", lambda hid: styles)
    assert engine._item_set_tick().result(3)[0]
    engine._set(phase="ingame", selected_style="special:5")
    assert engine.snapshot()["imported_set_count"] == 6 and not engine.snapshot()["shop_set_covered"]
    engine._set(selected_style="special:2")
    assert engine.snapshot()["shop_set_covered"]
    assert engine.clear_item_sets_async().result(3)[0]
    assert not engine.snapshot()["shop_set_covered"]


def test_local_import_survives_panel_cache_replacement(engine, client, monkeypatch):
    monkeypatch.setattr(engine.store.playstyles, "get", lambda hid: None)
    engine._item_set_candidate = ("17", 0)
    assert engine._item_set_tick().result(3)[0]
    engine._panel_cache = (None, None)
    engine._set(phase="ingame", champ_select=None)
    snap = engine.snapshot()
    assert snap["shop_set_covered"] and snap["selected_style"] == "local"
    assert snap["shop_set_name"] == "本地统计"


def test_unconfirmed_write_invalidates_previous_coverage(engine, client, monkeypatch):
    assert engine._item_set_tick().result(3)[0]
    assert engine.snapshot()["imported_set_count"] == 3
    monkeypatch.setattr(lcu, "sync_item_sets", lambda *a, **kw: (False, lcu.UNCONFIRMED))
    assert not engine.import_item_sets_async("17").result(3)[0]
    assert engine._item_set_tick() is None
    engine._set(phase="ingame")
    snap = engine.snapshot()
    assert snap["imported_hero_id"] is None and not snap["imported_style_keys"]
    assert not snap["imported_styles"] and not snap["imported_set_count"]
    assert not snap["shop_set_covered"] and engine._imported_playstyles is None


def test_health_uses_actual_hero_during_preview(engine):
    from lolhex.diagnostics import health_status
    snap = dict(engine.snapshot(), actual_hero_id="17", hero_id="1", champ_select=None,
                item_set_status=("17", "已导入 3 套配装"))
    assert next(ok for name, _, ok in health_status(snap, engine.settings) if name == "配装") is True
