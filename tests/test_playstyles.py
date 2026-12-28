"""多流派只使用合成响应，包含缓存过期、换版本和离线安装。"""
import json
from dataclasses import replace
from threading import Event

import pytest

from lolhex import item_sets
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


def luden_documents():
    data = documents()
    for build in data["heroes/teemo.json"]["builds"]:
        build["items"]["core"] = [{"id": 6655}, {"id": 3089}]
    special = data["special-plays/teemo.json"]
    special["assets"]["items"]["卢登"] = 6655
    special["categories"][0]["methods"][0]["recommendedItems"] = ["法帽", "卢登"]
    data["resources/items.json"]["2503"] = {
        "name": "黯炎火炬", "icon": "assets/resources/items/2503.webp", "priceTotal": 2800,
        "descriptionBlocks": [{"spans": [{"text": "装备说明"}]}]}
    return data


def test_torch_updates_all_builds_shop_and_fingerprints():
    data = luden_documents()
    original = ps.parse_hero(data["heroes/teemo.json"], special=data["special-plays/teemo.json"])
    rows = [{"key": "6655", "games": 1000, "wins": 510, "win": .51},
            {"key": 2503, "games": 1000, "wins": 511, "win": .511}]
    styles = ps.prefer_torch(original, rows, data["resources/items.json"])
    torch = ps.ItemEntry(2503, "黯炎火炬", "assets/resources/items/2503.webp", 2800, "装备说明")
    for build in styles.builds:
        assert build.core[0] == build.items[0] == torch
    assert styles.specials[0].items[-1] == torch
    assert original.select().core[0].id == 6655 and original.specials[0].items[-1].id == 6655
    assert ps.prefer_torch(styles, rows) is styles
    sets = item_sets.build_item_sets("17", "提莫", styles)
    assert len(sets) == 4
    for row in sets:
        ids = [item["id"] for block in row["blocks"] for item in block["items"]]
        assert ids.count("2503") == 1 and "6655" not in ids
    before = item_sets.block_fingerprints("17", original)
    after = item_sets.block_fingerprints("17", styles)
    assert before.keys() == after.keys() and all(before[k] != after[k] for k in before)


@pytest.mark.parametrize("luden,torch", [
    ({"games": 1000, "win": .51}, {"games": 1000, "win": .5}),
    ({"games": 1000, "win": .5}, {"games": 1000, "win": .5}),
    ({"games": 999, "win": .5}, {"games": 1000, "win": .6}),
    ({"games": 1000, "win": .5}, {"games": 999, "win": .6}),
    ({}, {"games": 1000, "win": .6}),
    ({"games": 1000, "win": .5}, {"games": 1000, "wins": 1001}),
    ({"games": 1000, "win": .5}, {"games": 1000, "win": float("nan")}),
])
def test_torch_requires_both_samples_and_strict_advantage(luden, torch):
    original = ps.parse_hero(luden_documents()["heroes/teemo.json"])
    assert ps.prefer_torch(original, {6655: luden, "2503": torch}) is original


@pytest.mark.parametrize("first,last", [(2503, 6655), (6655, 2503)])
def test_torch_stable_deduplication_by_base_item(first, last):
    original = ps.parse_hero(luden_documents()["heroes/teemo.json"])
    entries = tuple(ps.ItemEntry(i, str(i)) for i in (first, 3089, last, 3003, 3040))
    build = replace(original.select(), core=entries[:3], items=entries, starter=entries, boots=entries)
    original = replace(original, builds=(build,))
    rows = {"6655": {"games": 2000, "wins": 900}, "2503": {"games": 1000, "wins": 460}}
    result = ps.prefer_torch(original, rows).select()
    assert [i.id for i in result.core] == [2503, 3089]
    assert [i.id for i in result.items] == [2503, 3089, 3003]
    assert result.items[0].name == "黯炎火炬" and result.items[0].price
    assert result.starter == entries and result.boots == entries


UPGRADES = [(6655, 2503), (3118, 2503), (3094, 3046), (2504, 4401), (6676, 3032),
            (6694, 3036)]


def upgrade_styles(*ids):
    items = tuple(ps.ItemEntry(i, str(i)) for i in ids)
    build = ps.PlaystyleBuild("crit", "暴击流", core=items[:3], items=items)
    special = ps.SpecialPlay("01", "特殊路线", "", (), (), items)
    return ps.HeroPlaystyles("17", "teemo", "crit", (build,), (special,))


@pytest.mark.parametrize("src,dst", UPGRADES)
def test_upgrade_pairs_replace_in_order_and_sync_shop(src, dst):
    original = upgrade_styles(src, 3089, dst)
    rows = {src: {"games": 1000, "wins": 500}, str(dst): {"games": 1000, "wins": 501}}
    path = f"assets/resources/items/{dst}.webp"
    meta = {str(dst): {"icon": path, "desc": "装备效果"}}
    result = ps.prefer_upgrades(original, rows, meta)
    assert ps.prefer_torch(original, rows, meta) == result
    assert result.select().core == result.select().items == result.specials[0].items
    assert [i.id for i in result.select().core] == [dst, 3089]
    first = result.select().core[0]
    assert first.icon_path == path and first.name == ps.item_metadata()[str(dst)]["name"]
    assert first.price and first.desc == "装备效果"
    assert original.select().core[0].id == src
    plans = item_sets.build_item_sets("17", "提莫", result)
    assert len(plans) == 2
    for plan in plans:
        assert [i["id"] for b in plan["blocks"] for i in b["items"]] == [str(dst), "3089"]
    assert ps.prefer_upgrades(result, rows) is result


@pytest.mark.parametrize("src,dst", UPGRADES)
@pytest.mark.parametrize("games_a,games_b,rate_b", [
    (999, 1000, .60), (1000, 999, .60), (1000, 1000, .50), (1000, 1000, .49),
])
def test_each_upgrade_requires_two_full_samples_and_higher_rate(src, dst, games_a, games_b, rate_b):
    styles = upgrade_styles(src)
    rows = [{"item": str(src), "games": games_a, "win": .50},
            {"item": str(dst), "games": games_b, "win": rate_b}]
    assert ps.prefer_upgrades(styles, rows) is styles


def test_shared_target_compares_independently_and_deduplicates():
    styles = upgrade_styles(3118, 3089, 6655, 3094, 2504, 6676)
    rows = {i: {"games": 1000, "win": .5} for i, _ in UPGRADES}
    rows.update({i: {"games": 1000, "win": .6} for _, i in UPGRADES})
    result = ps.prefer_upgrades(styles, rows)
    assert [i.id for i in result.select().core] == [2503, 3089]
    assert [i.id for i in result.select().items] == [2503, 3089, 3046, 4401, 3032]
    assert result.select().items == result.specials[0].items
    rows[3118]["win"] = .61
    rows[3046]["games"] = 999
    result = ps.prefer_upgrades(styles, rows)
    assert [i.id for i in result.select().items] == [3118, 3089, 2503, 3094, 4401, 3032]


def test_lethality_protects_collector_only_on_matching_builds_and_specials():
    styles = upgrade_styles(6676, 3094)
    build, special = styles.select(), styles.specials[0]
    styles = replace(styles, builds=(build, replace(build, key="Lethality", name="爆发流"),
                                     replace(build, key="ad", name="穿甲秒杀流"),
                                     replace(build, key="as", name="攻速特效流")),
                     specials=(special, replace(special, id="02", name="极限穿甲")))
    rows = {i: {"games": 1000, "win": rate}
            for i, rate in [(6676, .5), (3032, .6), (3094, .5), (3046, .6)]}
    result = ps.prefer_upgrades(styles, rows)
    expected = [3032, 6676, 6676, 3032, 3032, 6676]
    for build, first in zip(result.builds + result.specials, expected, strict=True):
        assert [i.id for i in build.items] == [first, 3046]
        if isinstance(build, ps.PlaystyleBuild):
            assert build.core == build.items
    plans = item_sets.build_item_sets("17", "提莫", result)
    assert [int(p["blocks"][0]["items"][0]["id"]) for p in plans] == expected


@pytest.mark.parametrize("hid", ["266", "81"])
def test_armor_pen_keeps_serylda_when_better(hid):
    styles = replace(upgrade_styles(6694), hero_id=hid)
    rows = {6694: {"games": 1000, "wins": 510}, 3036: {"games": 1000, "wins": 509}}
    assert ps.prefer_upgrades(styles, rows) is styles


@pytest.mark.parametrize("alternatives", [(8010,), (3137,), (8010, 3137)])
def test_void_staff_stays_in_regular_special_and_shop_builds(alternatives):
    rows = {i: {"games": 2000, "win": .6} for i in alternatives}
    rows[3135] = {"games": 2000, "win": .5}
    original = upgrade_styles(3135)
    assert ps.prefer_upgrades(original, rows) is original
    # 同套出装的其他装备仍可正常替换，法穿装保持原位。
    rows.update({6655: {"games": 2000, "win": .5}, 2503: {"games": 2000, "win": .55}})
    result = ps.prefer_upgrades(upgrade_styles(3135, 6655), rows)
    assert result.select().core == result.select().items == result.specials[0].items
    assert [i.id for i in result.select().core] == [3135, 2503]
    for plan in item_sets.build_item_sets("17", "提莫", result):
        assert [i["id"] for b in plan["blocks"] for i in b["items"]] == ["3135", "2503"]


@pytest.mark.parametrize("src", [3158, 3020, 3006])
@pytest.mark.parametrize("winner", [3008, 3009])
def test_shoes_use_holdings_only_and_sync_shop(src, winner):
    ids = [src, 3111, 3047, winner]
    styles = upgrade_styles(*ids)
    shoes = styles.specials[0].items
    styles = replace(styles, builds=(replace(styles.select(), boots=shoes, items=(), core=()),))
    rows = {i: {"games": 1000, "win": .5} for i in ids + [3008, 3009]}
    rows[winner]["win"] = .55
    assert ps.prefer_upgrades(styles, rows) is styles
    result = ps.prefer_upgrades(styles, {}, holdings_rows=rows)
    assert result.select().boots == result.specials[0].items
    assert [i.id for i in result.select().boots] == [winner, 3111, 3047]
    for plan in item_sets.build_item_sets("17", "提莫", result):
        assert [i["id"] for block in plan["blocks"] for i in block["items"]] == [str(winner), "3111", "3047"]
    for iid in (src, winner):
        rows[iid]["games"] = 999
        assert ps.prefer_upgrades(styles, {}, holdings_rows=rows) is styles
        rows[iid]["games"] = 1000
    rows[src]["win"] = .55
    assert ps.prefer_upgrades(styles, {}, holdings_rows=rows) is styles


def test_shoes_collisions_choose_fastest_winning_candidate():
    styles = upgrade_styles(3158, 3020, 3006, 3089)
    rows = {i: {"games": 1000, "win": .5} for i in (3158, 3020, 3006, 3008, 3009)}
    rows[3008]["win"], rows[3009]["win"] = .54, .56
    result = ps.prefer_upgrades(styles, [], holdings_rows=rows)
    assert [i.id for i in result.specials[0].items] == [3009, 3089]


def test_fallback_uses_full_item_stats_not_only_six_display_rows(store, monkeypatch):
    from lolhex.panel import hero_panel
    rows = [{"item": str(i), "games": 2000, "win": .5} for i in range(1001, 1007)]
    rows[0]["item"] = "3020"
    monkeypatch.setattr(store, "hero_item_holdings", lambda hid: (
        [{"item": "3020", "games": 1000, "win": .5}, {"item": "3009", "games": 1000, "win": .55}], "测试"))
    rows += [{"item": "6655", "games": 1500, "win": .51}, {"item": "2503", "games": 1000, "win": .52},
             {"item": "2504", "games": 1000, "win": .5}, {"item": "4401", "games": 1000, "win": .55}]
    monkeypatch.setattr(store, "hero_items", lambda hid: (rows, "测试"))
    monkeypatch.setattr(store, "core_builds", lambda hid: [{"items": ["6655", "2504", "3089"]}])
    try:
        panel = hero_panel(store, "17", allow_network=False)
        assert len(panel["item_stats"]) == 6
        assert panel["builds"]["core"][0]["items"][0]["id"] == "6655"
        styles = panel["playstyles"]
        assert styles.source == "fallback"
        assert styles.select().boots[0].id == 3009
        assert styles.select().items[0].id == styles.select().core[0].id == 2503
        assert styles.select().items[1].id == styles.select().core[1].id == 4401
    finally:
        store.playstyles.close()


def test_torch_cache_refreshes_after_deferred_dataset_and_band_change(tmp_path, no_network, monkeypatch):
    from lolhex.data.public import PublicStore
    store = PublicStore(tmp_path / "data", check_updates=False, defer_dataset=True)
    cache = store.playstyles
    data = luden_documents()
    for build in data["heroes/teemo.json"]["builds"]:
        build["items"]["core"].append({"id": 3094})
    calls = []

    def fetch(path):
        calls.append(path)
        return data[path]

    cache.fetch = fetch
    cache.enable(True)
    try:
        cache._load("17")
        assert cache.get("17").select().core[0].id == 6655
        deadline = cache._next["17"]
        before = calls.copy()
        store.load_initial_dataset()
        assert store.dataset is not None

        def hero_items(hid):
            assert hid == "17"
            return [{"item": "6655", "games": 1000, "win": .5},
                    {"item": "2503", "games": 1000, "win": .4 if store.band else .6},
                    {"item": "3094", "games": 1000, "win": .5},
                    {"item": "3046", "games": 1000, "win": .6 if store.band else .4}], "测试"

        monkeypatch.setattr(store, "hero_items", hero_items)
        monkeypatch.setattr(store, "hero_item_holdings", lambda hid: (
            [{"item": "3020", "games": 1000, "win": .5},
             {"item": "3008", "games": 1000, "win": .55 if store.band else .45}], "测试"))
        for band, expected in ((None, 2503), ("high", 6655), (None, 2503)):
            store.set_band(band)
            cache.get("17")
            cache._pool.submit(lambda: None).result(5)
            result = cache.get("17")
            assert result.select().core[0].id == result.specials[0].items[-1].id == expected
            assert result.select().core[-1].id == (3046 if band else 3094)
            assert result.select().boots[0].id == (3008 if band else 3020)
            if expected == 2503:
                assert result.select().items[0].desc == "装备说明"
            assert cache._next["17"] == deadline and calls == before
        assert data["heroes/teemo.json"]["builds"][0]["items"]["core"][0]["id"] == 6655
    finally:
        cache.close()


def test_torch_early_publish_and_background_recalculation(store, tmp_path, monkeypatch):
    from threading import get_ident

    engine = Engine(Settings(), home=tmp_path, store=store)
    cache = store.playstyles
    data = luden_documents()
    started, resume = Event(), Event()
    reads = []

    def fetch(path):
        if path == "resources/items.json":
            started.set()
            assert resume.wait(5)
        return data[path]

    def hero_items(hid):
        reads.append(get_ident())
        rate = .46 if store.dataset.revision == "新统计" else .55
        return [{"item": "6655", "games": 1000, "win": .5},
                {"item": "2503", "games": 1000, "win": rate}], "测试"

    monkeypatch.setattr(store, "hero_items", hero_items)
    cache.fetch = fetch
    cache.enable(True)
    try:
        cache.get("17")
        assert started.wait(3)
        assert cache.get("17").select().core[0].id == 2503
        resume.set()
        cache._pool.submit(lambda: None).result(5)
        assert cache.get("17").specials[0].items[-1].id == 2503
        store.dataset.revision = "新统计"
        with engine._lock:
            engine._current_playstyles("17")
        cache._pool.submit(lambda: None).result(5)
        assert cache.get("17").select().core[0].id == 6655
        assert reads and get_ident() not in reads
    finally:
        resume.set()
        engine.stop()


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
