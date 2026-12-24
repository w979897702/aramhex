"""多流派只使用合成响应，包含缓存过期、换版本和离线安装。"""
import json
from threading import Event

import pytest

from lolhex.config import Settings
from lolhex.data import playstyles as ps
from lolhex.engine import Engine


def documents():
    def build(key, rate, low=False):
        return {"key": key, "name": key, "pickRate": rate, "sampleCount": 2100, "winRate": .51,
                "lowSampleWarning": low, "skillOrder": "E>W>Q",
                "items": {"starter": [{"id": 3070}], "core": [{"id": i} for i in [3036, 3156, 3078]],
                          "recommended": [{"id": i} for i in [3036, 3033, 6673, 3100, 3020,
                                                              3074, 3748, 3089, 3118, 6653]] + [{}]}}
    return {
        "index.json": {"site": {"version": "16.24", "dataDate": "2026-12-20"},
                       "guides": [{"id": 17, "slug": "teemo"}, {"id": 21, "slug": "../escape"}]},
        "heroes/teemo.json": {"hero": {"id": 17, "slug": "teemo"}, "defaultBuildKey": "AD",
                               "summonerSpells": [{"id": 4, "name": "闪现"}],
                               "builds": [build("AD", .2), build("AP", .3), build("坦克", .5, True)]},
        "special-plays/index.json": {"entries": [{"slug": "teemo"}]},
        "special-plays/teemo.json": {
            "assets": {"items": {"法帽": 3089}},
            "categories": [{"methods": [{"id": "01", "name": "特殊路线", "summary": "利用蘑菇",
                                         "requiredAugments": ["虚幻武器"], "priorityAugments": ["大力"],
                                         "recommendedItems": ["法帽", "没有编号"]}]}]},
        "resources/items.json": {"3089": {"name": "法帽", "priceTotal": 3500,
                                          "descriptionBlocks": [{"spans": [{"text": "法术强度"}]}]}}}


def test_parse_and_choose():
    data = documents()
    styles = ps.parse_hero(data["heroes/teemo.json"], data["resources/items.json"],
                           data["special-plays/teemo.json"])
    build = styles.select()
    assert build.key == "AP" and styles.select("AD").key == "AD"
    assert [x.id for x in build.items] == [3036, 3156, 3078, 3074, 3089, 3118]
    assert build.boots[0].id == 3020 and build.starter[0].id == 3070
    assert styles.summoners[0].name == "闪现"
    special = styles.select("special:01")
    assert special.required_augments == ("虚幻武器",) and special.priority_augments == ("大力",)
    assert len(special.items) == 1 and special.items[0].desc == "法术强度"
    assert special.items[0].price == 3500
    for row in data["heroes/teemo.json"]["builds"]:
        row["lowSampleWarning"] = True
    assert ps.parse_hero(data["heroes/teemo.json"]).select().key == "AD"


def test_invalid_fields_and_resource_paths():
    raw = documents()["heroes/teemo.json"]
    raw["builds"] = [{"key": "坏", "items": {"core": [None, {}, {"id": []}]}}]
    assert ps.parse_hero(raw) is None
    assert not ps._ICON.fullmatch("assets/resources/items/../../token.png")
    assert not ps._ICON.fullmatch("https://example.com/1.webp")
    with pytest.raises(ValueError, match="公开静态资料"):
        ps.static_bytes("data/../api/private.json", 1024)
    assert ps._ICON.fullmatch("assets/resources/items/4.5bbb.webp")
    assert ps._guides(documents()["index.json"]) == {"17": "teemo"}


def test_async_cache_and_refresh(tmp_path, monkeypatch):
    data = documents()
    calls = []
    started, resume = Event(), Event()

    def fetch(path):
        calls.append(path)
        started.set()
        assert resume.wait(5)
        return data[path]

    cache = ps.PlaystyleCache(tmp_path, fetch)
    cache.online = True
    try:
        assert cache.get("17") is None and started.wait(3)
        assert cache.get("17") is None
        resume.set()
        cache._pool.submit(lambda: None).result(5)
        assert cache.get("17").select().key == "AP" and len(calls) == 5
        assert (tmp_path/"specials/teemo.json").is_file() and not list(tmp_path.rglob("*.tmp"))
        for name in ("items.json", "index.json", "heroes/teemo.json", "special_index.json"):
            assert json.loads((tmp_path/name).read_text(encoding="utf8"))
        cache._next.clear()
        cache._files["index.json"] = data["index.json"], 0
        data["index.json"]["site"]["version"] = "16.25"
        cache._load("17")
        assert cache.get("17").version == "16.25" and calls.count("heroes/teemo.json") == 2
    finally:
        resume.set()
        cache.close()
    monkeypatch.setattr(ps, "TTL", 0)

    def offline(path):
        raise OSError("网络不可用")

    other = ps.PlaystyleCache(tmp_path, offline)
    other.online = True
    other._load("17")
    assert other.get("17").version == "16.25"
    other.close()


def test_all_bundled_heroes_offline(tmp_path, no_network):
    engine = Engine(Settings(check_data_updates=False), home=tmp_path)
    try:
        assert len(engine.store.heroes) >= 173
        for hid in engine.store.heroes:
            styles = engine.hero_panel(hid)["playstyles"]
            assert styles.source == "fallback"
            assert styles.select().core or styles.select().items
    finally:
        engine.stop()


def test_engine_style_lock_and_reset(tmp_path, store):
    engine = Engine(Settings(), home=tmp_path, store=store)
    engine._set(hero_id="17", phase="client")
    store.playstyles._results["17"] = ps.parse_hero(documents()["heroes/teemo.json"])
    assert not engine.set_playstyle("坏流派")
    assert engine.set_playstyle("AD") and engine.snapshot()["manual_lock"]
    engine._set(phase="ingame")
    assert engine.snapshot()["manual_lock"] and engine.selected_style == "AD"
    assert engine.set_playstyle("AP")
    engine._set(hero_id="1")
    assert engine.selected_style is None and not engine.snapshot()["manual_lock"]
    assert not engine.set_playstyle("AD", "17")
    engine.stop()


def test_missing_icon_webp_is_converted_in_background(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image
    from lolhex.data.icons import IconCache
    image = BytesIO()
    Image.new("RGB", (16, 16)).save(image, "WEBP")
    monkeypatch.setattr(ps, "static_bytes", lambda path, limit: image.getvalue())
    cache = IconCache(tmp_path, allow_network=False, workers=1)
    cache.external_enabled = True
    icon = "assets/resources/items/999999.abc.webp"
    assert cache.external("item", 999999, icon) is None
    cache._pool.submit(lambda: None).result(5)
    assert cache.version == 1
    with Image.open(cache.external("item", 999999, icon)) as result:
        assert result.format == "PNG"
    cache.close()


def test_retry_after_60_seconds_and_close(tmp_path, monkeypatch):
    from lolhex.data.icons import IconCache
    now = [12.]
    monkeypatch.setattr(ps.time, "monotonic", lambda: now[0])
    attempts = []

    def fetch(path):
        attempts.append(path)
        if len(attempts) == 1:
            raise OSError("暂时离线")
        return documents()[path]

    cache = ps.PlaystyleCache(tmp_path, fetch)
    cache.enable(True)
    try:
        cache._load("17")
        assert cache._next["17"] == 72.
        now[0] = 71.
        assert cache.get("17") is None and attempts == ["index.json"]
        now[0] = 72.
        cache._load("17")
        assert cache.get("17").select().key == "AP"
    finally:
        cache.close()
    icons = IconCache(tmp_path)
    icons.close()
    icons._fetch(tmp_path / "x.png", "https://example.invalid/x.png")


def test_latest_hero_skips_queued_preview(tmp_path, monkeypatch):
    cache = ps.PlaystyleCache(tmp_path)
    started, resume = Event(), Event()
    called = []

    def read(hid, online):
        called.append(hid)
        started.set()
        assert resume.wait(5)

    monkeypatch.setattr(cache, "_read", read)
    try:
        cache.get("17")
        assert started.wait(2)
        cache.get("22")
        cache.get("51")
        resume.set()
        cache._pool.submit(lambda: None).result(5)
        assert called == ["17", "51"] and not cache._pending
    finally:
        resume.set()
        cache.close()


def test_core_available_before_optional_download(tmp_path):
    data = documents()
    started, resume = Event(), Event()

    def fetch(path):
        if path == "resources/items.json":
            started.set()
            assert resume.wait(5)
        return data[path]

    cache = ps.PlaystyleCache(tmp_path, fetch)
    cache.enable(True)
    try:
        cache.get("17")
        assert started.wait(3)
        assert cache.get("17").builds and not cache.get("17").specials
        resume.set()
        cache._pool.submit(lambda: None).result(5)
        assert cache.get("17").specials
    finally:
        resume.set()
        cache.close()
