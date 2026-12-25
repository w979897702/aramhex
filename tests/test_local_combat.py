"""回放本机接口与离屏界面，验证流派、装备、敌方倾向和乱斗平衡提示。"""
from dataclasses import replace

import pytest

from lolhex import comp, item_rules, liveclient, recommend
from lolhex.data.playstyles import FlowScore, HeroPlaystyles, ItemEntry, PlaystyleBuild, SpecialPlay, item_metadata
from lolhex.data.store import balance_badge
from lolhex.ui.overlay import champ_select_summary
from test_combat_prompts import cards
from test_liveclient import response
from test_match_reliability import LIVE, engine  # noqa: F401
from test_settings_footer import mw, settle  # noqa: F401


def build(key, name, delta, *, games=100, low=False):
    return PlaystyleBuild(key, name, low_sample=low, augment_scores=(FlowScore("2", delta, games, 100),))


def styles(*builds):
    return HeroPlaystyles("17", "teemo", "ap", builds)


@pytest.mark.parametrize("show", [True, False])
def test_alt_flow_display_only_in_three_views(mw, show):
    data = styles(build("ap", "法术流", .019), build("ad", "普攻流", .025),
                  build("crit", "暴击流", .033), build("low", "低样本", .09, low=True),
                  build("few", "未达标", .08, games=99))
    ev = cards(2, 1.99, 0, -1)
    recommend.decorate_synergies(ev, data, (), active="ap", show_winrate=show)
    row = ev["slots"][1]
    assert row["alt_flow"] == ("crit", "暴击流", .033)
    assert ev["best_index"] == 0 and row["synergy_bonus"] == 0 and row["effective_score"] == 1.99
    assert "暴击流" in str(row["reasons"]) and ("%" in str(row["reasons"])) == show
    boxes = [(300+i*250, 400, 480+i*250, 450) for i in range(4)]
    snap = dict(mw.engine.snapshot(), evaluation=ev, settings={"show_winrate": show},
                offer={"boxes": boxes})
    mw._render_offer(ev, show)
    mw.overlay.panel._refresh_body(snap)
    layout = mw.overlay.badges._badge_layout(snap)
    for text in (mw.offer_cards[1].text(), mw.overlay.panel.info.text(), str(layout[1][3])):
        assert "偏暴击流" in text and (show or "3.3%" not in text)


@pytest.mark.parametrize("current,other,expect", [(.02, .09, False), (0, .02499, False), (0, .025, True)])
def test_alt_flow_thresholds_and_short_label(current, other, expect):
    data = styles(build("ap", "法术", current), build("ad", "一个非常非常长的流派名", other))
    ev = cards(2, 1, 0)
    recommend.decorate_synergies(ev, data, (), active="ap")
    row = ev["slots"][1]
    assert ("alt_flow" in row) == expect
    if expect:
        label, = recommend.synergy_badges(row)
        assert label.startswith("偏") and label.endswith("…") and len(label) <= 7


def test_special_play_clears_regular_badges_on_redecoration():
    special = SpecialPlay("s", "特殊玩法", "", ("乙",), (), (), required_ids=("2",))
    data = replace(styles(build("ap", "法术流", .01), build("ad", "普攻流", .04)), specials=(special,))
    ev = cards(8, 1, 0)
    _, row, gear = ev["slots"]
    gear["reasons"] = ["单卡说明"]
    gear["augment_id"] = "1152"
    recommend.decorate_synergies(ev, data, (3084,), active="ad")
    assert row["flow_synergy"] and gear["item_synergy"]
    recommend.decorate_synergies(ev, data, (), active="ap")
    assert row["alt_flow"][0] == "ad" and "flow_synergy" not in row and "item_synergy" not in gear
    assert gear["reasons"] == ["单卡说明"] and "契合「普攻流」" not in str(row["reasons"])
    recommend.decorate_synergies(ev, data, (), active=special.key)
    assert "alt_flow" not in row and "更偏向" not in str(row["reasons"])
    assert row["special_matches"] == [("必备", special.key, special.name)]
    assert not recommend.synergy_badges(row) and not recommend.synergy_badges(gear)


def test_conflict_groups_and_upgrades():
    for group in item_rules.ITEM_CONFLICTS:
        first, second, *_ = sorted(group)
        assert item_rules.conflicting_owned(first, (second,), {}) == str(second)
        assert not item_rules.conflicting_owned(first, (first, second), {})
    assert item_rules.conflicting_owned(3004, (3040,), {"3040": {"name": "炽天使之拥"}}) == "炽天使之拥"
    assert not item_rules.conflicting_owned(3003, (3040,), {})
    assert not item_rules.conflicting_owned(3084, (3003,), {})


def test_stats_and_conflicts_both_views(mw):
    gear = tuple(ItemEntry(i, str(i)) for i in (3004, 3084, 3157))
    data = styles(PlaystyleBuild("ap", "法术流", starter=gear, core=gear, items=gear, boots=gear))
    for widget in (mw.build_widget, mw.overlay.panel.build_widget):
        changes = []
        widget.layout_changed.connect(lambda: changes.append(True))
        widget.render(data, owned_items=(3040,), live_connected=True)
        settle()
        icon = next(label for label, item, _ in widget._icons if item.id == 3004)
        assert not icon.mark.isHidden() and icon.mark.text() == "互斥"
        assert "rgba" in icon.mark.styleSheet() and "互斥（无法同时购买）" in icon.toolTip()
        content = widget.content
        if widget.scroll:
            widget.fit_height(110)
            bar = widget.scroll.verticalScrollBar()
            bar.setValue(12)
            offset = bar.value()
        widget.render(data, owned_items=(3040,), live_connected=True, crit_chance=100, ability_haste=500)
        assert "暴击率已满 100%" in widget.stat_notice.text() and "500 上限" in widget.stat_notice.text()
        assert widget.content is content
        if widget.scroll:
            assert changes and bar.value() == offset
        widget.render(data, owned_items=(3040,), live_connected=False, crit_chance=100, ability_haste=500)
        assert icon.mark.isHidden() and "互斥" not in icon.toolTip() and widget.stat_notice.isHidden()
        widget.render(data, owned_items=(3004,), live_connected=True)
        assert icon.mark.text() == "✓" and not icon.mark.isHidden()


def test_spellblade_passive_not_shop_limit(mw):
    metadata = item_metadata()
    assert item_rules.SPELLBLADE == {3078, 3100, 3508, 6662}
    assert item_rules.SPELLBLADE <= set(map(int, metadata["3057"]["into"]))
    data = styles(PlaystyleBuild("ap", "法术流", items=(ItemEntry(3508, "夺萃之镰"),)))
    for widget in (mw.build_widget, mw.overlay.panel.build_widget):
        widget.render(data, owned_items=(3078,), live_connected=True)
        label = widget._icons[0][0]
        assert label.mark.text() == "不叠加"
        assert "与已购「三相之力」咒刃被动不叠加" in label.toolTip()
        assert "无法同时购买" not in label.toolTip()
        del label._conflict
        widget.render(data, owned_items=(3100,), live_connected=True)
        assert "巫妖之祸" in label.toolTip()


def test_live_stats_reach_both_views_only_for_own_hero(mw, monkeypatch):
    e, p = mw.engine, mw.overlay.panel
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    monkeypatch.setattr(e.store.playstyles, "get", lambda hid: replace(
        styles(PlaystyleBuild("ap", "法术流", items=(ItemEntry(3004, "魔宗"),))), hero_id=hid))
    e._set(phase="ingame", hero_id="17")
    e._publish_live(e._poll_context("ingame"), liveclient.parse_live(enemy_data()))
    for preview in (None, "1", None):
        e._set(preview_hero_id=preview)
        mw.refresh()
        p._refresh_body(e.snapshot())
        settle()
        for widget in (mw.build_widget, p.build_widget):
            assert widget.stat_notice.isHidden() == bool(preview)
            assert ("互斥" in widget._icons[0][0].toolTip()) == (not preview)


@pytest.mark.parametrize("value,expected", [(None, None), ("100", None), (True, None), (-1, None),
                                           (float("inf"), None), (float("nan"), None),
                                           (0, 0), (1, 1), (99.9, 99.9), (100, 100), (125, 125)])
def test_crit_percent_and_limits(value, expected):
    raw = response()
    raw["activePlayer"]["championStats"] = {"critChance": value}
    sample = liveclient.parse_live(raw)
    assert sample.crit_chance == expected
    assert bool(item_rules.stat_warnings(sample.crit_chance, 499.9)) == ((expected or 0) >= 99.9)
    assert len(item_rules.stat_warnings(None, 500)) == 1
    assert not item_rules.stat_warnings(float("nan"), float("inf"))


@pytest.mark.parametrize("value", [.999, 1., 1.001])
def test_ambiguous_crit_requires_independent_evidence(value):
    assert not item_rules.stat_warnings(value, None)
    assert not item_rules.stat_warnings(value, None, (3084,))
    for evidence in (dict(owned=(3031,)), dict(picked_augments=("1152",)), dict(fractional_crit_seen=True)):
        assert "暴击率已满" in item_rules.stat_warnings(value, None, **evidence)[0]
        for other in (.9989, 1.0011, 99.89):
            assert not item_rules.stat_warnings(other, None, **evidence)


def test_fractional_crit_evidence_survives_reconnect_but_not_next_game(mw, monkeypatch):
    e, panel = mw.engine, mw.overlay.panel
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    monkeypatch.setattr(e.store.playstyles, "get", lambda hid: replace(styles(build("ap", "法术流", 0)), hero_id=hid))
    e._set(phase="ingame", hero_id="17")
    epoch = e._poll_context("ingame")
    for value, full in [(0, False), (1., False), (.25, False), (None, False), (None, False), (1., True)]:
        e._publish_live(epoch, None if value is None else replace(LIVE, items=(), crit_chance=value))
        snap = e.snapshot()
        mw.refresh()
        panel._refresh_body(snap)
        for widget in (mw.build_widget, panel.build_widget):
            assert widget.stat_notice.isHidden() == (not full)
    assert snap["fractional_crit_seen"]
    e._set(preview_hero_id="1")
    assert not e.snapshot()["fractional_crit_seen"]
    e._set(phase="client")
    e._publish_lcu(e._poll_context("client"), False)
    e._set(phase="ingame", hero_id="17")
    e._publish_live(e._poll_context("ingame"), replace(LIVE, items=(), crit_chance=1.))
    assert not e.snapshot()["match"].fractional_crit_seen


def enemy_data():
    raw = response()
    raw["activePlayer"]["championStats"] = {"critChance": 100, "abilityHaste": 500}
    raw["allPlayers"][1]["team"] = "ORDER"
    for i in range(6):
        raw["allPlayers"].append(dict(team="CHAOS", championName="Annie", summonerName="陌生人",
                                     riotId="陌生人#匿名", items=[{"itemID": 3089}],
                                     scores={"kills": 19 if i else True, "deaths": 3}))
    return raw


def test_enemy_alignment_isolation_and_no_disk(engine):
    raw = enemy_data()
    sample = liveclient.parse_live(raw)
    assert sample.enemies == (("Annie", (3089,)),) * 5
    assert sample.enemy_scores == (None,) + ((19, 3),) * 4
    assert "陌生人" not in repr(sample)
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, sample)
    snap = engine.snapshot()
    assert snap["crit_chance"] == snap["match"].crit_chance == 100 and snap["own_stats"]
    assert snap["enemy_scores"] == sample.enemy_scores
    assert "19/3" in snap["counter_hints"][0]
    engine._set(preview_hero_id="1")
    assert engine.snapshot()["crit_chance"] is None and not engine.snapshot()["own_stats"]
    engine._set(preview_hero_id=None, target_mode=False)
    snap = engine.snapshot()
    assert snap["crit_chance"] is None and not snap["enemy_scores"] and not snap.get("counter_hints")
    engine._set(target_mode=True)
    engine._publish_live(epoch, None)
    snap = engine.snapshot()
    assert snap["match"].crit_chance is None and not snap["enemy_scores"]
    engine._publish_live(epoch, replace(sample, result="Win"))
    engine._set(phase="client")
    row, = engine.history.read()
    assert set(row) == {"time", "hero_id", "style", "augments", "items", "duration", "result"}
    assert not any(text in engine.history.path.read_text("utf8") for text in
                   ("Annie", "安妮", "陌生人", "19/3", "3089", "kills", "deaths", "enemy_scores"))


def test_dismiss_counter_by_hero_and_category_across_kills_and_purchases(engine):
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    ap, ad = ("Annie", (3089,)), ("Teemo", (3031,))
    sample = replace(LIVE, enemies=(ap, ap, ap, ap, ad), enemy_scores=((8, 2),))
    engine._publish_live(epoch, sample)
    snap = engine.snapshot()
    assert "8/2" in snap["counter_hints"][0] and "4 AP / 1 AD" in snap["counter_hints"][1]
    engine.dismiss_counters(snap["match"].session_id, snap["counter_hints"])
    engine._publish_live(epoch, replace(sample, enemies=(ap, ap, ap, ad, ad), enemy_scores=((9, 3),)))
    assert not engine.snapshot()["counter_hints"]
    engine._publish_live(epoch, replace(sample, enemies=(ad, ad, ad, ap, ap), enemy_scores=((10, 2),)))
    hints = engine.snapshot()["counter_hints"]
    assert "提莫" in hints[0] and "2 AP / 3 AD" in hints[1]
    assert comp.counter_key("回复较多 · 重伤") == "heal"
    assert comp.counter_key("多坦克或心之钢 · 切坦、对应穿透") == "tank"
    engine._set(phase="client")
    engine._publish_lcu(engine._poll_context("client"), False)
    engine._set(phase="ingame")
    engine._publish_live(engine._poll_context("ingame"), sample)
    assert engine.snapshot()["counter_hints"] == snap["counter_hints"]


@pytest.mark.parametrize("iid", [6697, 226697, 126697])
def test_hubris_variants_count_as_physical(iid):
    hints = comp.counter_hints([("1", (iid,))] * 3, {"1": {"roles": ["mage"]}}, item_metadata())
    assert hints == ("敌方偏物理（0 AP / 3 AD） · 护甲",)


def test_unknown_enemy_team_and_incomplete_scores():
    raw = enemy_data()
    raw["allPlayers"][2]["scores"] = {"kills": 10}
    raw["allPlayers"][3]["scores"] = {"kills": 6, "deaths": -1}
    assert liveclient.parse_live(raw).enemy_scores[:2] == (None, None)
    raw["allPlayers"][1].pop("team")
    assert not liveclient.parse_live(raw).enemy_scores


def test_damage_votes_threat_and_ties():
    heroes = {"54": {"name": "墨菲特", "roles": ["tank", "fighter"]},
              "1": {"name": "安妮", "roles": ["mage"]}, "2": {"name": "奥拉夫", "roles": ["fighter"]}}
    enemies = [("54", (3089, 3100, 3031)), ("1", (3085,)), ("1", ()), ("1", ()), ("1", ())]
    hints = comp.counter_hints(enemies, heroes, item_metadata(), ((9, 1), (10, 4), (5, 0), None, (6, 3)))
    assert hints[0] == "重点提防：墨菲特（9/1 · 法伤） · 魔抗"
    assert "敌方偏法伤（4 AP / 1 AD） · 魔抗" in hints
    hints = comp.counter_hints(enemies, heroes, item_metadata(), ((6, 2), (8, 4)))
    assert hints[0] == "重点提防：安妮（8/4 · 物理） · 护甲"
    mixed = [("2", (3089, 3031))] * 5
    assert not comp.counter_hints(mixed, heroes, item_metadata(), ((5, 0), (6, 3)))
    assert "类型未定" in comp.counter_hints(mixed, heroes, item_metadata(), ((6, 2),))[0]
    assert "0 AP / 3 AD" in str(comp.counter_hints([("2", (1058,))] * 3, heroes, item_metadata()))
    assert "0 AP / 3 AD" in str(comp.counter_hints([("1", (999,))] * 3, heroes, {
        "999": {"types": ["ArmorPenetration"], "category": "complete_equipment"}}))


@pytest.mark.parametrize("row,tag", [({"dmg_dealt": 1.05, "dmg_taken": .95}, "大加强"),
                                     ({"dmg_taken": 1.10}, "大削"), ({"dmg_dealt": .90}, "大削"),
                                     ({"dmg_dealt": 1.0999}, ""), ({"healing": 1.3}, ""),
                                     ({"dmg_taken": True}, ""), ({"dmg_taken": float("nan")}, ""), (None, "")])
def test_balance_badge_threshold(row, tag):
    assert balance_badge(row) == tag


def test_empty_bench_no_dangling_separator():
    cs = dict(mine="17", team=[dict(hero_id="17", name="提莫", balance_tag="大削")], bench=[])
    assert champ_select_summary(dict(cs, notes=("队伍缺少前排",))) == "队伍缺少前排"
    text = champ_select_summary(cs)
    assert "待选栏" in text and "[大削]" in text and not text.endswith("：")
    assert champ_select_summary({}) == "待选栏"


def test_balance_links_sort_and_non_target(engine, monkeypatch):
    monkeypatch.setattr(engine.store, "aram_balance", {"1": {"dmg_taken": .9}, "17": {"dmg_dealt": .9}})
    cs = dict(team=[dict(hero_id="17", name="提莫", win=.4)], mine="17",
              bench=[dict(hero_id="2", name="奥拉夫", win=.45), dict(hero_id="1", name="安妮", win=.55)])
    engine._set(champ_select=cs, target_mode=True)
    rows = engine.snapshot()["champ_select"]
    assert "balance_tag" not in cs["bench"][1]
    assert rows["team"][0]["balance_tag"] == "大削" and "承伤-10%" in rows["bench"][1]["balance_text"]
    text = champ_select_summary(rows, False, preview=True)
    assert "[大削]" in text and "[大加强]" in text and "%" not in text
    assert text.index("preview:1") < text.index("preview:2")
    engine._set(champ_select=dict(cs, cards=cs["bench"]))
    assert "[大加强]" in champ_select_summary(engine.snapshot()["champ_select"])
    engine._set(target_mode=False)
    assert "balance_tag" not in engine.snapshot()["champ_select"]["cards"][1]
