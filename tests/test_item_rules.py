import pytest

from lolhex.data.playstyles import ItemEntry, PlaystyleBuild, equipment
from lolhex.item_rules import conflicting_owned, early_items, legendary_items
from lolhex.recommend import decorate_destiny


@pytest.mark.parametrize("target", [3003, 3040, 3004, 3042, 3119, 3121])
def test_tear(target):
    gear = (ItemEntry(target, "成装"),)
    build = PlaystyleBuild("ap", "法师", items=gear)
    assert early_items(build, ()) == (3070,)
    assert not early_items(build, (target,))
    assert not early_items(build, (3070,))
    assert not early_items(PlaystyleBuild("ap", "法师", starter=(ItemEntry(3070, "泪"),), items=gear), ())


@pytest.mark.parametrize("other", [3135, 3137, 3302])
def test_bloodletters_conflicts_with_other_magic_pen_items(other):
    assert conflicting_owned(8010, (other,), {}) == str(other)
    assert conflicting_owned(other, (8010,), {}) == "8010"
    items, _ = equipment([ItemEntry(8010, "放血者的诅咒"), ItemEntry(other, "法穿装")])
    assert [i.id for i in items] == [8010]


def test_stacks_and_conflict():
    gear = tuple(ItemEntry(i, str(i)) for i in (3036, 3033, 3084, 6697))
    items, _ = equipment(gear)
    assert [i.id for i in items] == [3036, 3084, 6697]
    assert early_items(PlaystyleBuild("ad", "战士", items=items), {3084}) == (6697,)
    assert legendary_items((3020, 3036, 1001, 3033), {"3036": {"total": 2000}}) == (3036,)


def test_item_rules_and_augment_bindings():
    import json
    from pathlib import Path
    from lolhex.item_rules import AUGMENT_ITEMS
    from lolhex.data.playstyles import item_metadata
    from lolhex.recommend import decorate_synergies
    from lolhex.data.playstyles import HeroPlaystyles, SpecialPlay

    static = json.loads((Path(__file__).parents[1] / "lolhex/data/static_bundled.json").read_text(encoding="utf8"))
    for aid, ids in AUGMENT_ITEMS.items():
        augment = static["augments"][aid]
        for iid in ids:
            if aid == "1996" and iid in {3078, 3100, 3508, 6662}:
                assert "咒刃" in augment["desc"] and str(iid) in item_metadata()["3057"]["into"]
                continue
            name = static["items"][str(iid)]["name"]
            assert name in augment["name"] + augment["desc"]
    gear = tuple(ItemEntry(i, str(i)) for i in (3010, 3135, 3137, 3302, 3040, 3004, 3119))
    chosen, boots = equipment(gear)
    assert not boots and [e.id for e in chosen] == [3010, 3135, 3040]
    assert not legendary_items((3010,), {"3010": {"total": 2100, "into": [3027]}})
    special = SpecialPlay("1", "钢", "", ("钢化你心",), ("升级：无尽之刃",), ())
    styles = HeroPlaystyles("17", "", "ap", (PlaystyleBuild("ap", "法师"),), (special,))
    cards = [dict(augment_id=k, name=static["augments"][k]["name"], score=i)
             for i, k in enumerate(("1152", "1336", "1317", "1320"))]
    ev = dict(slots=cards, best_index=3)
    decorate_synergies(ev, styles, (3084, 3031, 3139))
    assert ev["best_index"] == 3 and [c["score"] for c in cards] == [0, 1, 2, 3]
    assert [c.get("item_synergy", False) for c in cards] == [True, True, False, False]
    assert [c["special_matches"][0][0] for c in cards[:2]] == ["必备", "优先"]


def test_destiny_prefers_matching_style_without_changing_score():
    hint = {"items": [{"style_key": "不拆", "item": "3036"}, {"style_key": "AP", "item": "3003"}]}
    card = {"augment_id": "3081", "item_hint": hint, "score": .52}
    decorate_destiny({"slots": [card]}, "ap", 3040)
    assert hint["items"][0]["preferred"] and hint["items"][0]["item"] == "3003"
    assert hint["inventory_note"] == "已出首件命中" and card["score"] == .52
    assert "preferred" not in hint["items"][1]
    decorate_destiny({"slots": [card]}, "ap", 3084)
    assert "已有其他传说装" in hint["inventory_note"]


def test_engine_decorates_only_snapshot(store, tmp_path):
    from lolhex.config import Settings
    from lolhex.data.playstyles import parse_hero
    from lolhex.data.public import Dataset
    from lolhex.engine import Engine
    from lolhex.liveclient import LiveSnapshot
    from lolhex.recommend import evaluate
    from test_playstyles import documents
    from test_public import _add_file

    cfg = {"17": {"3081": {"source": "stats", "recommendation_style": "destiny_style_v1",
                           "items": [{"item": "3036", "style": "AD", "name": "穿甲弓"},
                                     {"item": "3003", "style": "AP", "name": "大天使"}]}}}
    _add_file(store.dataset.folder, "hero_augment_items.json", cfg)
    store.dataset = Dataset(store.dataset.folder, store.dataset.origin)
    engine = Engine(Settings(), home=tmp_path, store=store)
    try:
        store.playstyles._results["17"] = parse_hero(documents()["heroes/teemo.json"])
        ev = evaluate(store, "17", ["3081"])
        engine._set(phase="ingame", hero_id="17", evaluation=ev)
        engine.set_playstyle("AP")
        sample = LiveSnapshot("Teemo", 123, 15, 6, False, (3040,), "ARAM")
        engine._publish_live(engine._poll_context("ingame"), sample)
        hint = engine.snapshot()["evaluation"]["slots"][0]["item_hint"]
        assert hint["items"][0]["item"] == "3003" and hint["inventory_note"] == "已出首件命中"
        original = ev["slots"][0]["item_hint"]
        assert original["items"][0]["item"] == "3036" and "inventory_note" not in original
        engine.set_playstyle("AD")
        assert engine.snapshot()["evaluation"]["slots"][0]["item_hint"]["items"][0]["item"] == "3036"
    finally:
        engine.stop()


@pytest.mark.parametrize("cached", ["empty", "fallback", "previous_hero"])
def test_closed_panel_uses_latest_styles_for_destiny_and_suggestion(store, tmp_path, monkeypatch, cached):
    from lolhex.config import Settings
    from lolhex.data.playstyles import HeroPlaystyles
    from lolhex.engine import Engine
    from lolhex.liveclient import LiveSnapshot

    engine = Engine(Settings(), home=tmp_path, store=store)
    try:
        rows = [{"item": "3036", "style_key": "AD"}, {"item": "3003", "style_key": "AP"}]
        card = {"augment_id": "3081", "item_hint": {"items": rows}}
        engine._set(phase="ingame", hero_id="17", evaluation={"slots": [card]})
        engine._prefetch_hero("17")
        local = PlaystyleBuild("local", "本地统计", source="fallback")
        if cached == "fallback":
            data = HeroPlaystyles("17", "", "local", (local,), source="fallback")
            engine._panel_cache = ("17", {"playstyles": data})
            assert engine.selected_style == "local"
        elif cached == "previous_hero":
            engine._panel_cache = ("1", {"playstyles": HeroPlaystyles("1", "", "local", (local,))})
            assert engine.selected_style is None
        else:
            assert engine._panel_cache == (None, None)
        before = engine._panel_cache
        monkeypatch.setattr(engine, "hero_panel", lambda *_: pytest.fail("收起时不应构建面板"))
        ad = ItemEntry(6697, "狂妄", price=2950)
        ap = ItemEntry(3003, "大天使", price=2900)
        builds = (PlaystyleBuild("ad", "物理", pick_rate=.2, items=(ad,), core=(ad,)),
                  PlaystyleBuild("ap", "法师", pick_rate=.8, items=(ap,), core=(ap,)))
        store.playstyles._results["17"] = HeroPlaystyles("17", "teemo", "ad", builds)
        assert engine.selected_style == "ap"
        snap = engine.snapshot()
        first = snap["evaluation"]["slots"][0]["item_hint"]["items"][0]
        assert snap["selected_style"] == "ap" and first["item"] == "3003" and first["preferred"]
        assert rows[0]["item"] == "3036"
        sample = LiveSnapshot("Teemo", 123, 50, 6, False, (126697,), "ARAM")
        epoch = engine._poll_context("ingame")
        engine._publish_live(epoch, sample)
        assert engine.snapshot()["suggested_style"] is None
        engine._publish_live(epoch, sample)
        assert engine.snapshot()["suggested_style"] == "ad"
        assert engine._panel_cache is before and engine.selected_style == "ap"
    finally:
        engine.stop()


@pytest.mark.parametrize("name, group", [("爆发法师", "AP"), ("物理输出", "AD"), ("重装战士", "AD")])
def test_destiny_chinese_keywords(name, group):
    from lolhex.data.playstyles import HeroPlaystyles
    styles = HeroPlaystyles("17", "teemo", "other", (PlaystyleBuild("other", name),))
    rows = [{"item": "3036", "style_key": "AD"}, {"item": "3003", "style_key": "AP"}]
    card = {"augment_id": "3081", "item_hint": {"items": rows}}
    decorate_destiny({"slots": [card]}, "other", None, styles)
    assert rows[0]["style_key"] == group and rows[0]["preferred"]
    assert not rows[1].get("preferred")


@pytest.mark.parametrize("target, actual", [(6697, 126697), (126697, 6697)])
def test_hubris_aliases(target, actual):
    from lolhex.data.playstyles import HeroPlaystyles
    from lolhex.item_rules import suggest
    entry = ItemEntry(target, "狂妄", price=2950)
    ad = PlaystyleBuild("ad", "物理", items=(entry,), core=(entry,))
    styles = HeroPlaystyles("17", "teemo", "ap", (PlaystyleBuild("ap", "法师"), ad))
    assert not early_items(ad, (actual,))
    assert early_items(ad, ()) == (target,)
    assert legendary_items((actual,), {str(target): {"total": 2950}}) == (actual,)
    legendary = legendary_items((actual,), {}, styles)
    assert legendary == (actual,) and suggest(styles, "ap", legendary) == "ad"


def test_mode_item_aliases():
    from lolhex.item_rules import AUGMENT_ITEMS
    assert 223084 in AUGMENT_ITEMS["1152"] and 323222 in AUGMENT_ITEMS["1340"]
