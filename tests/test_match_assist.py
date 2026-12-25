"""全离线回放选人、选卡、局内背包和对方出装。"""
from dataclasses import replace

import pytest

from lolhex import comp, lcu, recommend
from lolhex.data.playstyles import parse_hero
from lolhex.liveclient import parse_live
from lolhex.match_session import MatchSession
from lolhex.ui.overlay import champ_select_summary
from test_playstyles import documents
from test_liveclient import response
from test_overlay_on_demand import scene  # noqa: F401
from test_settings_footer import mw  # noqa: F401


def styles():
    data = documents()
    raw, sp = data["heroes/teemo.json"], data["special-plays/teemo.json"]
    raw.update(ranking={"blueWinRate": .52, "redWinRate": .47},
               gameplay={"summary": ["第一句", "第二句", "第三句", "忽略"]},
               augments={"combinations": [{"augmentIds": [1152, 1080], "sampleCount": 105,
                                           "selectionMinSamples": 100, "winRate": .58},
                                          {"ids": [1152, 1081], "sampleCount": 2}, {"ids": [1]}]})
    raw["builds"][1]["augmentScores"] = {"flowMin": 100, "gold": [
        {"id": 1080, "flowDelta": .03, "sampleCount": 110},
        {"id": 1081, "flowDelta": .09, "sampleCount": 10},
        {"id": 1082, "flowDelta": .001, "sampleCount": 500}]}
    sp["assets"]["augments"] = {"虚幻武器": {"id": 1080}, "大力": {"id": 1081}}
    sp["categories"][0]["methods"][0]["archmageLoop"] = {"skills": ["E", "R"]}
    return parse_hero(raw, special=sp)


@pytest.mark.parametrize("side", [1, 2, 3, None])
def test_lcu_own_spells_and_side(side):
    session = {"localPlayerCellId": 2, "myTeam": [
        {"cellId": 1, "championId": 1, "spell1Id": 3, "spell2Id": 4, "team": 1},
        {"cellId": 2, "championId": 17, "spell1Id": 32, "spell2Id": 4, "team": side}]}
    selected = lcu.parse_select(session)
    assert selected.my_spells == (32, 4) and selected.side == (side if side in (1, 2) else None)
    session["myTeam"][1]["spell2Id"] = 0
    assert not lcu.parse_select(session).my_spells


@pytest.mark.parametrize("role,gap", [("mage", "缺物理"), ("marksman", "缺魔法")])
def test_team(role, gap):
    heroes = {str(i): {"roles": [role]} for i in range(5)}
    team = list(heroes)
    heroes.update({"10": {"roles": ["tank"]}, "11": {"roles": ["tank"]}})
    bench = [{"hero_id": "10", "win": .52}, {"hero_id": "11", "win": .46}]
    summary, choices = comp.check_team(team, bench, heroes)
    assert gap in summary and "缺前排" in summary and choices == ("10",)
    assert comp.check_team(team[:4], bench, heroes) == ("", ())


def test_spells_and_side_in_preview(scene, monkeypatch):
    e = scene.engine
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    monkeypatch.setitem(e.store.playstyles._results, "17", styles())
    rows = [{"games": 1200, "win": .51, "pick": .6, "spells": ["4", "32"]}]
    monkeypatch.setattr(e.store, "hero_spells", lambda _: (rows, "全体"))
    e._set(phase="client")
    e._publish_lcu(e._poll_context("client"), lcu.LcuChampSelect("17", ("17",), ("1",), "a",
                                                                 "ARAM", 12, (4, 14), 2))
    e.search_hero("1")
    cs = e.snapshot()["champ_select"]
    text = champ_select_summary(cs)
    assert "红方" in text and "47.0%" in text and "标记" in text
    assert not comp.spell_hint((32, 4), rows, e.store.spells)
    assert not comp.spell_hint((4, 14), [{**rows[0], "games": 3}], e.store.spells)


def test_summary_linkage_and_sorting():
    s = styles()
    assert s.gameplay_summary == ("第一句", "第二句", "第三句")
    assert s.blue_win_rate == .52 and s.specials[0].archmage_loop == ("E", "R")
    ev = {"slots": [{"augment_id": aid, "name": name, "score": i} for i, (aid, name) in
                    enumerate([("1080", "别名"), ("1081", "别名"), ("1082", "虚幻武器")])]}
    recommend.decorate_synergies(ev, s, (), ("1152",), "AP")
    a, b, c = ev["slots"]
    assert a["special_matches"][0][0] == "必备" and b["special_matches"][0][0] == "优先"
    assert "special_matches" not in c and a["combo_with"] == ("1152",)
    assert a["flow_synergy"] and not recommend.synergy_badges(b) and not recommend.synergy_badges(c)
    assert [row["score"] for row in ev["slots"]] == [0, 1, 2]
    ev = {"slots": [{"augment_id": "1080"}]}
    recommend.decorate_synergies(ev, s, (), (), "AD")
    assert recommend.synergy_badges(ev["slots"][0]) == ["偏" + s.select("AP").name]
    assert ev["slots"][0]["synergy_bonus"] == 0


def test_confirm_and_disconnect():
    m = MatchSession()
    for aid in (1, "1", 2):
        m.confirm_augment(aid)
    assert m.update(m.session_id, None, {}).picked_augments == ("1", "2")
    assert m.remove_augment(2).picked_augments == ("1",)
    assert not m.clear_augments().picked_augments


def live_data():
    data = response()
    data["allPlayers"][1]["team"] = "ORDER"
    for i in range(6):
        data["allPlayers"].append({"team": "CHAOS", "championName": "Annie", "riotId": "陌生人",
                                   "scores": {"kills": 88}, "items": [{"itemID": 3084}, None]})
    return data


def test_enemies_and_hints(scene):
    data = live_data()
    sample = parse_live(data)
    assert sample.enemies == (("Annie", (3084,)),) * 5 and "陌生人" not in repr(sample)
    data["allPlayers"][1].pop("team")
    assert not parse_live(data).enemies
    e = scene.engine
    e._publish_live(e._poll_context("ingame"), sample)
    snap = e.snapshot()
    assert snap["level"] == 9 and "切坦" in str(snap["counter_hints"])
    e.dismiss_counters(snap["match"].session_id, snap["counter_hints"])
    assert not e.snapshot()["counter_hints"]
    m = {"3072": {"types": ["Damage", "LifeSteal"], "total": 3000}}
    hints = comp.counter_hints([("1", (3072,))] * 3, {"1": {"roles": ["mage"]}}, m)
    assert "护甲" in str(hints) and "重伤" in str(hints) and "魔抗" not in str(hints)
    assert "魔抗" in str(comp.counter_hints([("1", ())] * 3, {"1": {"roles": ["mage"]}}, {}))
    assert not comp.counter_hints([("1", (3072, 3072, 3072))], {}, m)


def _cards(e):
    e._set(phase="ingame", hero_id="17")
    ev = {"slots": [{"index": 0, "name": "钢化你心", "augment_id": "1152", "verdict": "ok"},
                    {"index": 1, "name": "会心防御", "augment_id": "1080", "verdict": "ok"}],
          "advice": "可选", "hero_id": "17"}
    e._set(offer={"slots": ["1152", "1080"], "pending_columns": (False, True),
                  "boxes": [(300, 400, 480, 450), (560, 400, 740, 450)]}, evaluation=ev)
    return e.snapshot()["match"].session_id


def test_panel_confirm_and_undo(scene, monkeypatch):
    p, e = scene.p, scene.engine
    monkeypatch.setattr(p, "give_back_focus", lambda: None)
    e.store.playstyles._results["17"] = styles()
    sid = _cards(e)
    p._refresh_body(e.snapshot())
    assert f"pick:{sid}:1152" in p.info.text() and f"pick:{sid}:1080" not in p.info.text()
    assert not e.record_augment(sid, "1080")
    p._link(f"pick:{sid}:1152")
    snap = e.snapshot()
    assert snap["picked_augments"] == ("1152",)
    e._set(offer={**snap["offer"], "pending_columns": ()})
    p._refresh_body(e.snapshot())
    assert "已选连携" in p.info.text() and "第三句" in p.info.text()
    assert "已选连携" in str(scene.ov.badges._badge_layout(e.snapshot())[1][3])
    p._link(f"remove:{sid}:1152")
    assert not e.snapshot()["picked_augments"]
    e._on_offer(None)
    assert e.record_augment(sid, "1080")
    e._set(phase="client")
    assert not e.snapshot()["picked_augments"] and not e.record_augment(sid, "1080")


def test_main_confirm_and_guide(mw, monkeypatch):
    e = mw.engine
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    sid = _cards(e)
    mw.refresh()
    assert "点选记录" in mw.augment_record.text()
    mw.augment_record.linkActivated.emit(f"pick:{sid}:1152")
    assert "点撤销" in mw.augment_record.text()
    mw.augment_record.linkActivated.emit(f"remove:{sid}:1152")
    assert not e.snapshot()["picked_augments"]
    mw.counter_guide.click()
    assert mw.counter_help.isVisible()


def test_owned_components_keep_full_price_in_both_widgets(mw):
    from lolhex.data.playstyles import ItemEntry
    s = styles()
    items = (ItemEntry(3089, "法帽", price=3500, desc="提高法术强度"),)
    s = replace(s, builds=(replace(s.builds[1], core=items, items=items),))
    for b in (mw.build_widget, mw.overlay.panel.build_widget):
        b.render(s, owned_items=(1058, 1058), live_connected=True)
        icon = next(lab for lab, item, _ in b._icons if item.id == 3089)
        assert icon.mark.isHidden() and "金币" not in b.summary.text()
        assert "法帽 · 3500 金币" in icon.toolTip() and "提高法术强度" in icon.toolTip()
        assert all(word not in icon.toolTip() + b.summary.text()
                   for word in ("可买", "还差", "金币足够", "估算", "已扣小件"))
        b.render(s, owned_items=(3089,), live_connected=True)
        assert not icon.mark.isHidden() and "✓ 已拥有" in icon.toolTip()
        assert "法帽 · 3500 金币" in icon.toolTip()
