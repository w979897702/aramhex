"""本地特殊玩法摘要与官方整套出门装的离线验证。"""
import json
from html import escape

import pytest

from lolhex import comp, item_sets
from lolhex.data import playstyles as ps
from lolhex.panel import hero_panel
from lolhex.ui.overlay import champ_select_summary
from test_playstyles import documents
from test_settings_footer import mw  # noqa: F401


def test_brief_local_only_and_refresh(tmp_path, no_network):
    cache = ps.PlaystyleCache(tmp_path, fetch=lambda _: pytest.fail("摘要不应触发网络"))
    cache.enable(True)
    try:
        (tmp_path / "index.json").write_text(json.dumps(documents()["index.json"]), encoding="utf8")
        rows = [{"slug": "teemo", "methodCount": 2, "entrySubtitle": "蘑菇 · 普攻"}]
        path = tmp_path / "special_index.json"
        path.write_text(json.dumps({"entries": [None, *rows]}), encoding="utf8")
        assert cache.special_brief(17) == (2, "蘑菇 · 普攻")
        assert cache.special_brief("21") == (0, "")
        path.unlink()
        assert cache.special_brief("17") == (2, "蘑菇 · 普攻")
        cache._files["special_index.json"] = {"entries": [dict(rows[0], methodCount=3)]}, 1
        assert cache.special_brief("17") == (3, "蘑菇 · 普攻")
        cache._files["special_index.json"] = {"entries": [dict(rows[0], methodCount=False)]}, 2
        assert cache.special_brief("17") == (0, "")
        assert not path.exists() and not cache._pending and cache._latest is None and not cache._retry
    finally:
        cache.close()


def test_missing_or_bad_indexes(tmp_path, no_network):
    (tmp_path / "index.json").write_text("{", encoding="utf8")
    cache = ps.PlaystyleCache(tmp_path)
    try:
        assert cache.special_brief("17") == (0, "")
    finally:
        cache.close()


def test_stars_and_safe_links(store, monkeypatch):
    summary = """<i>暴击</i> & ' onclick='x" 灼烧"""
    monkeypatch.setattr(store.playstyles, "special_brief", lambda hid: (2, summary) if hid == "17" else (0, ""))
    monkeypatch.setattr(store, "aram_balance", {"17": {"dmg_dealt": .9}})
    marked = dict(hero_id="17", name="提莫", grade="S", win=.55)
    other = dict(hero_id="1", name="安妮", grade="B", win=.45)
    cs = dict(mine="17", team=[marked.copy()], bench=[other, dict(marked, fills_gap=True)], cards=[marked.copy()])
    comp.select_notes(cs, store, None)
    for field in ("team", "bench", "cards"):
        assert cs[field][-1]["special_count"] == 2 and cs[field][-1]["special_summary"] == summary
    assert "special_count" not in other and "special_summary" not in other
    assert "✦" in champ_select_summary(cs)
    cs.pop("cards")
    text = champ_select_summary(cs, preview=True)
    assert text.count("✦") == 2 and "补位" in text and "[大削]" in text
    assert text.index("preview:17") < text.index("preview:1'")
    assert "title='特殊玩法：" + escape(summary, quote=True) + "'" in text
    assert " onclick='" not in text and "<i>" not in text
    assert "%" not in champ_select_summary(cs, False, preview=True)
    assert "preview:" not in champ_select_summary(cs, preview=False)


def make_styles(key="ap", name="法术流", starter=(3802,), core=()):
    def gear(ids):
        return tuple(ps.ItemEntry(i, str(i)) for i in ids)
    b = ps.PlaystyleBuild(key, name, starter=gear(starter), core=gear(core))
    sp = ps.SpecialPlay("01", "玩法", "", (), (), gear(starter))
    return ps.HeroPlaystyles("17", "teemo", key, (b,), (sp,))


def row(*items, win=.5, pick=.05):
    return {"items": list(map(str, items)), "win": win, "pick": pick}


def choose(styles, *rows):
    return ps.prefer_upgrades(styles, (), start_rows=list(rows))


@pytest.mark.parametrize("key,name,starter,guardian,part", [
    ("ap", "法术流", 3802, 3112, 1052), ("utility", "辅助流", 4642, 3112, 3070),
    ("ad", "物理流", 1038, 3177, 1036), ("crit", "暴击流", 1018, 3184, 1036),
    ("on_hit", "攻速特效流", 1043, 3184, 1042), ("lethality", "穿甲流", 3134, 3177, 1036),
    ("bruiser", "战士流", 3044, 3177, 3070), ("assassin", "刺客流", 3134, 3184, 1036),
    ("tank", "坦克流", 1011, 2051, 1028)])
def test_guardian_roles_and_shop(key, name, starter, guardian, part):
    original = make_styles(key, name, (starter,))
    result = choose(original, row(starter, pick=.02), row(part, guardian, win=.505))
    assert [i.id for i in result.select().starter] == [part, guardian]
    assert result.select().starter[-1].name == ps.item_metadata()[str(guardian)]["name"]
    assert original.select().starter[0].id == starter and result.specials == original.specials
    plan = item_sets.build_item_sets("17", "提莫", result)[0]
    assert [i["id"] for i in plan["blocks"][0]["items"]] == [str(part), str(guardian)]


@pytest.mark.parametrize("candidate", [
    row(3112, win=.50499), row(3112, win=.7, pick=.04999), row(3112, win=1.1),
    row(3112, pick=True, win=.8), row(3112, 1036, win=.9), row(3177, win=.9),
    row(3184, win=.9), row(2051, win=.9), row(3112, 3177, win=.9),
    row(3112, 99999999, win=.9), row(3112, 0, win=.9), {"items": "3112", "win": .9, "pick": .3}])
def test_guardian_invalid_low_or_mismatched_combinations(candidate):
    styles = make_styles()
    assert choose(styles, row(3802), candidate) is styles


@pytest.mark.parametrize("existing", [3112, 3177, 3184, 2051])
def test_guardians_already_present(existing):
    styles = make_styles(starter=(existing,))
    assert choose(styles, row(3802), row(3112, win=.75)) is styles


def test_baseline_threshold_multiplicity_and_fallback():
    styles = make_styles(starter=(1052, 1052, 3070))
    best = row(3112, 1052, win=.55)
    exact = row(3070, 1052, 1052, pick=.02, win=.56)
    popular = row(3802, pick=.15)
    assert choose(styles, best, popular, exact) is styles
    weak = dict(exact, pick=.01999)
    assert choose(styles, best, weak, row(1052, 3070, pick=.02), row(1036, pick=.4)) is styles
    assert choose(styles, best, weak, popular, row(1058, pick=.05, win=.58)) is not styles
    assert choose(styles, best, row(1052, 3070, pick=.02, win=.56), popular) is not styles
    assert choose(styles, best, weak, row(3802, pick=.04999)) is styles


def test_best_guardian_respects_conflicting_and_unknown_builds():
    rows = [row(1038), row(3177, 1036, win=.55), row(3184, 1036, win=.56), row(3112, win=.9)]
    for key, name, core in [("hybrid", "混合流", (3031,)), ("ap", "穿甲流", ()),
                            ("local", "本地统计", (3031, 3089)), ("local", "本地统计", ())]:
        styles = make_styles(key, name, (1038,), core)
        assert choose(styles, *rows) is styles
    result = choose(make_styles("local", "本地统计", (1038,), (3031,)), *rows)
    assert result.select().starter[0].id == 3184


def test_both_views_update_guardian_items(mw):
    original = make_styles()
    result = choose(original, row(3802), row(1052, 3112, win=.51))
    for widget in (mw.build_widget, mw.overlay.panel.build_widget):
        widget.render(result)
        assert [item.id for _, item, _ in widget._icons] == [1052, 3112]
        widget.render(original)
        assert [item.id for _, item, _ in widget._icons] == [3802]


def test_cache_and_fallback_use_offline_start_and_recalculate(store, monkeypatch):
    cache = store.playstyles
    data = documents()
    reads = []
    starts = [row(3802, pick=.15), row(3112, 1052, win=.52, pick=.05)]

    def hero(hid, allow_network=True):
        assert not allow_network and hid == "17"
        # get() 提交后台任务后才释放锁，允许提交线程完成这一小段临界区。
        assert cache._lock.acquire(timeout=1)
        cache._lock.release()
        reads.append(hid)
        return {"builds": {"start": starts}}

    monkeypatch.setattr(store, "hero", hero)
    monkeypatch.setattr(store, "core_builds", lambda hid: [{"items": ["3089"]}])
    try:
        # 原面板按胜率排序，首套选取率过低，改用同系最热门路线作基准。
        starts.append(row(1058, win=.53, pick=.019))
        local = hero_panel(store, "17", allow_network=False, peek=True)["playstyles"]
        assert [i.id for i in local.select().starter] == [3112, 1052]
        cache._files["index.json"] = data["index.json"], 1
        cache._files["heroes/teemo.json"] = data["heroes/teemo.json"], 1
        cache._load("17")
        assert [i.id for i in cache.get("17").select("AP").starter] == [3112, 1052]
        assert cache.get("17").select("AD").starter[0].id == 3070
        starts[1] = row(3112, 1052, win=.49)
        store.dataset.revision = "更新统计"
        cache.get("17")
        cache._queued[1].result(5)
        assert [i.id for i in cache.get("17").select("AP").starter] == [3070]
        assert len(reads) >= 3
    finally:
        cache.close()
