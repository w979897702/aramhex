import json
import ssl
from threading import Event

from lolhex import liveclient as live
from lolhex.config import Settings
from lolhex.engine import Engine


def response():
    return {"activePlayer": {"riotId": "本人#1", "level": 9, "currentGold": 121.5},
            "gameData": {"gameTime": 100, "gameMode": "ARAM"},
            "allPlayers": [{"riotId": "其他#2"}, {"riotId": "本人#1", "isDead": False,
                            "rawChampionName": "game_character_displayname_Teemo",
                            "items": [{"itemID": 3003, "slot": 3}, {"itemID": 1001, "slot": 1}]}]}


def test_fixed_local_get_and_parse(monkeypatch):
    calls = []

    class Connection:
        status = 200

        def __init__(self, host, port, timeout, context):
            assert host == "127.0.0.1" and port == 2999 and timeout == .8
            assert not context.check_hostname and context.verify_mode == ssl.CERT_NONE

        def request(self, method, path, headers):
            calls.append((method, path, headers))

        def getresponse(self):
            return self

        def read(self, limit):
            return json.dumps(response()).encode()

        def close(self):
            calls.append("关闭")

    monkeypatch.setattr(live, "HTTPSConnection", Connection)
    poll = live.LiveClientPoller(None, None, None)
    sample = poll.read()
    assert poll.read() == sample
    poll.close()
    assert calls == [("GET", "/liveclientdata/allgamedata", {})] * 2 + ["关闭"]
    assert sample.items == (1001, 3003) and sample.gold == 121.5
    assert sample.level == 9 and sample.game_mode == "ARAM" and "本人" not in repr(sample)


def test_keepalive_reconnect_once(monkeypatch):
    from unittest.mock import Mock
    from http.client import HTTPException
    import pytest

    connections = [Mock() for _ in range(3)]
    for conn in connections:
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"42"
    new = Mock(side_effect=connections)
    monkeypatch.setattr(live, "_local_connection", new)
    session = live.LocalSession()
    assert session.get(2999, "/") == 42
    connections[0].request.side_effect = HTTPException()
    assert session.get(2999, "/") == 42
    connections[0].close.assert_called_once()
    connections[1].request.side_effect = OSError()
    connections[2].request.side_effect = OSError()
    with pytest.raises(OSError):
        session.get(2999, "/")
    assert new.call_count == 3 and session.conn is None


def test_invalid_or_ambiguous_sample():
    data = response()
    data["allPlayers"][0]["riotId"] = "本人#1"
    assert live.parse_live(data) is None
    data = response()
    data["allPlayers"][1]["items"][0]["itemID"] = "坏数据"
    assert live.parse_live(data) is None
    assert live.parse_live({}) is None


def test_poller_backoff_and_stop(monkeypatch):
    samples = []
    epoch = [None]
    poller = live.LiveClientPoller(lambda: epoch[0], lambda *a: samples.append(a), Event())

    def failed():
        raise OSError("本机断开")

    monkeypatch.setattr(poller, "read", failed)
    assert poller.step() == .3 and not samples
    epoch[0] = 42
    assert [poller.step() for _ in range(4)] == [.8, 1.6, 3, 3]
    assert samples == [(42, None)] * 4
    monkeypatch.setattr(poller, "read", lambda: live.parse_live(response()))
    assert poller.step() == .4
    poller.stop.set()
    poller.step()
    assert len(samples) == 5


def test_engine_rejects_late_results(store, tmp_path, monkeypatch):
    engine = Engine(Settings(), home=tmp_path, store=store)
    monkeypatch.setattr(engine, "_prefetch_hero", lambda _: None)
    try:
        assert engine._poll_context("ingame") is None
        engine._set(phase="ingame")
        sample = live.parse_live(response())
        engine._publish_live(engine._poll_context("ingame"), sample)
        snap = engine.snapshot()
        assert snap["hero_id"] == "17" and snap["hero_source"] == "liveclient"
        assert snap["owned_items"] == (1001, 3003) and snap["live_connected"]
        old = engine._poll_context("ingame")
        engine._set(phase="client")
        engine._set(phase="ingame")
        engine._publish_live(old, sample)
        assert not engine.snapshot()["live_connected"]
        old = engine._poll_context("ingame")
        engine.settings.match_data_enabled = False
        engine.local_settings_changed()
        assert engine._poll_context("ingame") is None
        engine.settings.match_data_enabled = True
        engine._publish_live(old, sample)
        assert not engine.snapshot()["owned_items"]
    finally:
        engine.stop()
