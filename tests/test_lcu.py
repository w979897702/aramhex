import base64
import ctypes
import stat
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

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
    monkeypatch.setattr(lcu, "_client_pid", lambda: None)
    results = []
    poll = lcu.LcuPoller(lambda: 1, lambda _, r: results.append(r), Event())
    assert poll.step() == 1.2 and results == [None]


@pytest.mark.parametrize("args", [
    "--app-port=8508 --remoting-auth-token=test_+-/=",
    '"--remoting-auth-token=test_+-/=" "--app-port=8508"',
    '--app-port="8508" --remoting-auth-token="test_+-/="',
])
def test_cmdline_credentials(args):
    conn = lcu.parse_cmdline_credentials('"X:/League Client/LeagueClientUx.exe" ' + args)
    assert conn.port == 8508 and "test_" not in repr(conn)
    assert conn.headers == {"Authorization": "Basic " + base64.b64encode(b"riot:test_+-/=").decode()}


@pytest.mark.parametrize("port", ["0", "-1", "+80", "65536", "3.5", "abc", "１２", "1" * 5000])
def test_invalid_port(port):
    assert lcu.parse_cmdline_credentials(f"--app-port={port} --remoting-auth-token=test") is None


@pytest.mark.parametrize("token", ["", "x" * 257, "非ASCII", "a\x7fb", "a\x00b", "a'b", '"a b"', 'a"'])
def test_invalid_token(token):
    assert lcu.parse_cmdline_credentials(f"--app-port=1 --remoting-auth-token={token}") is None


def test_only_complete_distinct_flags():
    args = "--app-port=65535 --remoting-auth-token=" + "x" * 256
    assert lcu.parse_cmdline_credentials(args).port == 65535
    for invalid in ("", "--app-port=5", "x" + args, args + " --app-port=1",
                    args + " --remoting-auth-token=y", f'--other="foo {args} bar"'):
        assert lcu.parse_cmdline_credentials(invalid) is None


@pytest.fixture
def fake_client(tmp_path, monkeypatch):
    monkeypatch.setattr(lcu, "_client_pid", lambda: 42)
    monkeypatch.setattr(lcu, "_image_path", lambda pid: tmp_path / "LeagueClientUx.exe" if pid == 42 else None)
    cmd = Mock(return_value='"--app-port=8508" "--remoting-auth-token=offline"')
    monkeypatch.setattr(lcu, "_process_cmdline", cmd)
    return tmp_path / "lockfile", cmd


def test_lockfile_first_and_fallback_for_invalid_content(fake_client):
    lock, cmd = fake_client
    lock.write_bytes(b"LeagueClient:42:45678:mock:https")
    assert lcu.client_credentials().port == 45678
    cmd.assert_not_called()
    for raw in (b"bad", b" \n", b"LeagueClient:43:45678:mock:https"):
        lock.write_bytes(raw)
        assert lcu.client_credentials().port == 8508
    assert cmd.call_count == 3
    cmd.side_effect = PermissionError
    assert lcu.client_credentials() is None


def test_lock_owner_and_fallback_both_denied(fake_client, monkeypatch):
    lock, cmd = fake_client
    lock.write_bytes(b"LeagueClient:43:45678:mock:https")
    monkeypatch.setattr(lcu, "_image_path", Mock(side_effect=[lock.parent / "LeagueClientUx.exe", PermissionError]))
    cmd.side_effect = PermissionError
    with pytest.raises(PermissionError):
        lcu.client_credentials()


def test_reject_link_and_wrong_image(fake_client, monkeypatch):
    lock, cmd = fake_client
    # 模拟断开的链接，避免测试依赖 Windows 创建符号链接的权限。
    with monkeypatch.context() as patch:
        patch.setattr(type(lock), "lstat", lambda _: SimpleNamespace(st_mode=stat.S_IFLNK, st_size=0))
        assert lcu.client_credentials() is None
    monkeypatch.setattr(lcu, "_image_path", lambda pid: lock.parent / "Other.exe")
    assert lcu.client_credentials() is None
    cmd.assert_not_called()


@pytest.mark.parametrize("missing", [True, False])
def test_poll_with_missing_or_empty_file(fake_client, missing, monkeypatch):
    lock, cmd = fake_client
    if not missing:
        lock.write_bytes(b"")
        assert lcu.read_selection(lock) is None
        cmd.assert_not_called()
    get = Mock(side_effect=["ChampSelect", selection(), {"map": {"id": 12, "gameMode": "ARAM"}}])
    poll = lcu.LcuPoller(lambda: 1, lambda *_: None, Event())
    monkeypatch.setattr(poll.session, "get", get)
    assert poll.read().mine == "17"
    cmd.assert_called_once_with(42)
    assert [call.args[:2] for call in get.call_args_list] == [(8508, lcu.PHASE), (8508, lcu.SESSION), (8508, lcu.FLOW)]
    poll.close()
    cmd.side_effect = PermissionError
    assert poll.read() is None and get.call_count == 3


def test_poll_connection_reuse_and_intervals(fake_client, monkeypatch):
    _, cmd = fake_client
    poll = lcu.LcuPoller(lambda: 1, lambda *_: None, Event())
    get = Mock(side_effect=["Lobby", "ChampSelect", selection(), {"map": {"id": 11, "gameMode": "CLASSIC"}},
                            OSError(), "Lobby"])
    monkeypatch.setattr(poll.session, "get", get)
    assert poll.step() == 2.5
    assert poll.step() == .6
    assert cmd.call_count == 1
    assert poll.step() == 1.2 and poll.status == "api_error"
    assert poll.step() == 2.5 and cmd.call_count == 2
    monkeypatch.setattr(lcu, "_client_pid", lambda: None)
    assert poll.read() is None and poll.status == "not_running"
    assert poll._creds is None


def test_unreadable_regular_lockfile_fallback(fake_client, monkeypatch):
    lock, cmd = fake_client
    lock.write_bytes(b"unreadable")
    monkeypatch.setattr(lcu, "_credentials", Mock(side_effect=PermissionError()))
    assert lcu.client_credentials().port == 8508
    cmd.return_value = None
    poll = lcu.LcuPoller(lambda: 1, lambda *_: None, Event())
    assert poll.read() is None and poll.status == "api_error"
    cmd.side_effect = PermissionError
    assert poll.read() is None and poll.status == "permission_denied"


def test_flow_failure_only_closes_session(fake_client, monkeypatch):
    _, cmd = fake_client
    poll = lcu.LcuPoller(lambda: 1, lambda *_: None, Event())
    get = Mock(side_effect=["ChampSelect", selection(), OSError(), "ChampSelect", selection(), {"mapId": 12}])
    monkeypatch.setattr(poll.session, "get", get)
    close = Mock()
    monkeypatch.setattr(poll.session, "close", close)
    assert poll.read().mine == "17"
    assert close.called and poll._creds and poll._pid == 42
    assert poll.read().map_id == 12 and cmd.call_count == 1


def test_flow_mode_queue_and_map():
    assert lcu._flow_mode({"gameData": {"queue": {"gameMode": "KIWI"}}, "map": {"id": "12"}}) == ("KIWI", 12)
    assert lcu._flow_mode({"gameMode": "TFT", "mapId": 22}) == ("TFT", 22)


@pytest.fixture
def api(monkeypatch, tmp_path):
    kernel, query = Mock(), Mock()
    kernel.OpenProcess.return_value = 7
    monkeypatch.setattr(lcu.window, "IS_WINDOWS", True)
    monkeypatch.setattr(lcu, "_client_pid", lambda: 42)
    monkeypatch.setattr(lcu, "_kernel32", lambda: kernel)
    monkeypatch.setattr(lcu, "_handle_path", lambda handle: tmp_path / "LeagueClientUx.exe")
    monkeypatch.setattr(lcu, "_query_process_info", lambda: query)
    return kernel, query


def test_query_retry_and_bounds(api):
    kernel, query = api
    args = '"模拟客户端" --app-port=8508 --remoting-auth-token=offline'
    raw = args.encode("utf-16-le")
    header = ctypes.sizeof(lcu._UnicodeString)

    def respond(handle, kind, buf, size, used):
        assert handle == 7 and kind == 60
        if size < 4096:
            used._obj.value = 4096
            return 0xC0000004
        used._obj.value = header + len(raw) + 2
        string = lcu._UnicodeString.from_buffer(buf)
        string.Buffer = ctypes.addressof(buf) + header
        string.Length, string.MaximumLength = len(raw), len(raw) + 2
        buf[header:header + len(raw)] = raw
        return 0

    query.side_effect = respond
    assert lcu._process_cmdline(42) == args
    kernel.OpenProcess.assert_called_once_with(0x1000, False, 42)
    assert query.call_count == 2
    kernel.CloseHandle.assert_called_once_with(7)

    def invalid(handle, kind, buf, size, used):
        used._obj.value = size
        string = lcu._UnicodeString.from_buffer(buf)
        string.Buffer = ctypes.addressof(buf) + size
        string.Length = string.MaximumLength = 4
        return 0

    query.side_effect = invalid
    assert lcu._process_cmdline(42) is None
    assert kernel.CloseHandle.call_count == 2


def test_query_requires_current_client_and_respects_denial(api, monkeypatch, tmp_path):
    kernel, query = api
    assert lcu._process_cmdline(43) is None
    kernel.OpenProcess.assert_not_called()
    with monkeypatch.context() as patch:
        patch.setattr(lcu, "_handle_path", lambda handle: tmp_path / "Other.exe")
        assert lcu._process_cmdline(42) is None
    query.assert_not_called()
    query.return_value = -1073741790  # STATUS_ACCESS_DENIED
    with pytest.raises(PermissionError):
        lcu._process_cmdline(42)
    assert kernel.CloseHandle.call_count == 2
    kernel.OpenProcess.return_value = 0
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    with pytest.raises(PermissionError):
        lcu._process_cmdline(42)
    assert kernel.CloseHandle.call_count == 2
    assert lcu.client_lockfile() is None
    assert "无权限" in lcu.remove_item_sets()[1]
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 87)
    assert "未检测到" in lcu.remove_item_sets()[1]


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
    dll = Mock()
    dll.OpenProcess.return_value = 0
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 87, raising=False)
    load = Mock(return_value=dll)
    monkeypatch.setattr(lcu.ctypes, "WinDLL", load, raising=False)
    lcu._kernel32.cache_clear()
    try:
        assert lcu._image_path(1) is None and lcu._image_path(2) is None
        load.assert_called_once_with("kernel32", use_last_error=True)
        assert dll.OpenProcess.call_count == 2
    finally:
        lcu._kernel32.cache_clear()
