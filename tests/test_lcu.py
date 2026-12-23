from threading import Event

from lolhex import lcu
from lolhex.config import Settings
from lolhex.engine import Engine


def selection():
    return {"gameId": 15, "localPlayerCellId": 2,
            "myTeam": [{"cellId": 1, "championId": 1}, {"cellId": 2, "championId": 17}],
            "benchChampions": [{"championId": 22}, {"championId": 22}, {"championId": 0}]}


def test_only_select_endpoints(tmp_path, monkeypatch):
    lock = tmp_path / "lockfile"
    lock.write_bytes(b"LeagueClient:42:45678:mock:https")
    monkeypatch.setattr(lcu, "_image_path", lambda pid: tmp_path / "LeagueClient.exe" if pid == 42 else None)
    calls = []

    def get(port, path, headers):
        assert port == 45678 and headers["Authorization"].startswith("Basic ")
        calls.append(path)
        return "ChampSelect" if path == lcu.PHASE else selection()

    monkeypatch.setattr(lcu, "_local_get", get)
    assert lcu.read_selection(lock) == lcu.LcuChampSelect("17", ("1", "17"), ("22",), "15")
    assert calls == ["/lol-gameflow/v1/gameflow-phase", "/lol-champ-select/v1/session"]
    for raw in [b"bad", b"LeagueClient:43:45678:mock:https", b"LeagueClient:42:45678:mock:http"]:
        lock.write_bytes(raw)
        assert lcu.read_selection(lock) is None
    assert len(calls) == 2 and lcu.parse_select({}) is None


def test_client_offline(monkeypatch):
    monkeypatch.setattr(lcu, "client_lockfile", lambda: None)
    results = []
    poll = lcu.LcuPoller(lambda: 1, lambda _, r: results.append(r), Event())
    assert poll.step() == 1.2 and results == [None]


def test_client_merges_boxes_and_falls_back(tmp_path, store, monkeypatch):
    engine = Engine(Settings(), home=tmp_path, store=store)
    monkeypatch.setattr(engine, "_prefetch_hero", lambda _: None)
    try:
        engine._set(phase="client")
        selected = lcu.parse_select(selection())
        engine._publish_lcu(engine._poll_context("client"), selected)
        snap = engine.snapshot()
        assert snap["hero_id"] == "17" and snap["hero_source"] == "lcu"
        assert snap["lcu_connected"] and engine._lcu_session == "15"
        screen = {"mine": "1", "team": [], "bench": [{"hero_id": "22", "box": (1, 2, 3, 4)}]}
        engine._apply_champ_select(screen)
        merged = engine.snapshot()["champ_select"]
        assert merged["mine"] == "17" and merged["bench"][0]["box"] == (1, 2, 3, 4)
        engine._publish_lcu(engine._poll_context("client"), None)
        assert not engine.snapshot()["lcu_connected"] and engine.snapshot()["champ_select"] == merged
        engine._apply_champ_select(dict(screen, mine="17"))
        assert engine.snapshot()["hero_source"] == "ocr"
        before = engine._poll_context("client")
        engine.settings.client_data_enabled = False
        engine.local_settings_changed()
        engine._publish_lcu(before, selected)
        assert not engine.snapshot()["lcu_connected"] and engine._poll_context("client") is None
    finally:
        engine.stop()


def test_new_selection_resets_manual_choice(tmp_path, store, monkeypatch):
    from dataclasses import replace
    engine = Engine(Settings(), home=tmp_path, store=store)
    monkeypatch.setattr(engine, "_prefetch_hero", lambda _: None)
    try:
        engine._set(phase="client")
        current = lcu.parse_select(selection())
        engine._publish_lcu(engine._poll_context("client"), current)
        engine.set_hero("1")
        engine._publish_lcu(engine._poll_context("client"), current)
        assert engine.state["hero_id"] == "1"
        engine._publish_lcu(engine._poll_context("client"), replace(current, session_id="16"))
        assert engine.state["hero_id"] == "17" and engine.state["hero_source"] == "lcu"
    finally:
        engine.stop()


def test_kernel32_loaded_only_once(monkeypatch):
    from unittest.mock import Mock
    dll = Mock()
    dll.OpenProcess.return_value = 0
    load = Mock(return_value=dll)
    monkeypatch.setattr(lcu.ctypes, "WinDLL", load, raising=False)
    lcu._kernel32.cache_clear()
    try:
        assert lcu._image_path(1) is None and lcu._image_path(2) is None
        load.assert_called_once_with("kernel32", use_last_error=True)
        assert dll.OpenProcess.call_count == 2
    finally:
        lcu._kernel32.cache_clear()
