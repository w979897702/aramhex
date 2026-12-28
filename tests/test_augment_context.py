"""局势修正只消费本人实时快照与核实过的静态编号。"""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from lolhex import augment_context as ac, comp, item_rules, recommend
from lolhex.data.playstyles import AugmentPair, FlowScore
from test_combat_prompts import cards
from test_dynamic_synergies import styles
from test_match_reliability import LIVE, engine  # noqa: F401
from test_settings_footer import mw  # noqa: F401


def test_ids_match_bundled_mechanics():
    path = Path(ac.__file__).parent / "data" / "static_bundled.json"
    data = json.loads(path.read_text(encoding="utf-8"))["augments"]
    assert len(data) == 320
    # 独立列出说明中的关键依据，数据包更换机制时要求人工复核映射。
    checks = {
        "任务": "1068 1152 1154 2055 2103 2116 3048",
        "永久": "1204 1390 2083 3016 3053",
        "层": "1136 1353 3132",
        "参与击杀": "1388 3081",
        "最大生命值": "1036 1133 1996 2098 2133 1056 1181 1375",
        "击碎": "1028", "护甲穿透": "1084", "敌方英雄体型": "1195",
        "魔法抗性": "3264", "护甲": "3265",
        "获得暴击几率": "1047", "技能急速": "1030 1103 1150 1151 2100",
        "暴击": "1048 1092 3123 1077 1336 3018",
        "技能可施加": "1029", "攻击特效": "2010 3086 2016 3052 3058",
        "灼烧": "1045 2102", "护盾": "1037 1076 1095 1118 1141 2004 2104 3149 3163 1005 3025 2144",
        "生命值": "1013 1041",
    }
    verified = set()
    for phrase, ids in checks.items():
        for aid in ids.split():
            assert phrase in data[aid]["desc"], aid
            verified.add(aid)
    assert data["1338"]["name"] == "升级：狂妄" and 6697 in item_rules.AUGMENT_ITEMS["1338"]
    assert "获得移动速度" in data["1098"]["desc"] and "1098" not in ac.HASTE_ONLY
    assert all("技能急速" in data[aid]["desc"] for aid in ac.HASTE_ONLY)
    assert ac.CRIT_ONLY == {"1047"}
    groups = [core | other for _, core, other in ac.SYSTEMS]
    assert set.union(ac.GROWTH, ac.ANTI_TANK, ac.ARMOR, ac.MAGIC_RESIST, ac.HASTE_ONLY,
                     ac.CRIT_ONLY, *groups) == verified | {"1338"}


def offer(*ids):
    ev = cards(*(1 - i * .1 for i in range(len(ids))))
    for card, aid in zip(ev["slots"], ids):
        card["augment_id"] = aid
    return ev


@pytest.mark.parametrize("level", [10, 11, 15])
def test_growth_and_redecoration(level):
    ev = offer("1152", "2", "1353", "1338")
    recommend.decorate_synergies(ev, None, (), context={"level": level})
    for i in (0, 2, 3):
        row = ev["slots"][i]
        assert row["synergy_bonus"] == (-1.5 if level >= 11 else 0)
        assert ("后期叠层慢" in recommend.synergy_badges(row)) == (level >= 11)
    assert ev["best_index"] == int(level >= 11)
    if level >= 11:
        assert "后期叠层慢" in ev["advice"] and "流派" not in ev["advice"]
    recommend.decorate_synergies(ev, None, ())
    assert ev["best_index"] == 0 and ev["advice"] == "首选「甲」"
    assert "后期叠层慢" not in str(ev)


def test_opposing_adjustments_keep_both_reasons():
    ev = offer("1152", "2", "3")
    data = styles(scores=(FlowScore("1152", .06, 300, 100),))
    recommend.decorate_synergies(ev, data, (), context={"level": 11})
    row = ev["slots"][0]
    assert row["synergy_bonus"] == 0 and row["effective_score"] == row["score"]
    assert ev["best_index"] == 0 and not row["synergy_promoted"]
    assert "后期叠层慢 -1.50 分" in row["reasons"]
    assert "契合「法术流」 +1.50 分" in row["reasons"]


@pytest.mark.parametrize("aid,partner", [("3063", "1181"), ("1181", "3063")])
def test_health_conversion_does_not_synergize_with_bonus_health(aid, partner):
    ev = offer("1", aid, "3")
    recommend.decorate_synergies(ev, None, (), [partner], context={"level": 7})
    assert ev["slots"][1]["context_bonus"] == 0
    assert "体系·体型生命" not in recommend.synergy_badges(ev["slots"][1])


def test_context_tooltip_survives_missing_description(mw):
    ev = offer("1338", "1152", "3")
    ev["slots"][0]["desc"] = ""
    ev["slots"][1]["desc"] = "任务说明"
    recommend.decorate_synergies(ev, None, (), context={"level": 11})
    mw._render_offer(ev, False)
    assert mw.offer_cards[0].toolTip() == "<b>后期叠层慢</b>"
    assert "后期叠层慢" in mw.offer_cards[1].toolTip() and "任务说明" in mw.offer_cards[1].toolTip()
    mw._render_offer(offer("1", "2", "3"), False)
    assert not mw.offer_cards[0].toolTip()


def test_enemy_profile_frontline_and_resists():
    heroes = {"1": {"roles": ["mage"]}, "2": {"roles": ["tank"]}, "3": {"roles": ["fighter"]}}
    mage = ("1", ())
    for last, bonus in [(mage, -.8), (("3", ()), 0), ((None, ()), 0), (("2", (3084,)), 0), (None, 0)]:
        enemies = [mage] * 4 + ([last] if last else [])
        profile = comp.enemy_profile(enemies, heroes, {})
        ev = offer("1195", "1133", "1028")
        recommend.decorate_synergies(ev, None, (), context={"enemies_profile": profile})
        assert [r["context_bonus"] for r in ev["slots"]] == [bonus] * 3
    profile = comp.enemy_profile([mage] * 3 + [("2", (3084,)), ("1", (223084,))], heroes, {})
    assert profile["tank_count"] == 2 and profile["magic_count"] >= 3
    ev = offer("1", "1195", "3264", "3265")
    recommend.decorate_synergies(ev, None, (), context={"enemies_profile": profile})
    assert [r["context_bonus"] for r in ev["slots"]] == [0, 1.2, .8, 0]
    assert ev["best_index"] == 1 and "克多前排" in ev["advice"]
    recommend.decorate_synergies(ev, None, (), context={"enemies_profile": {"physical_count": 3}})
    assert [r["context_bonus"] for r in ev["slots"]] == [0, 0, 0, .8]
    assert "契合敌方伤害" in ev["advice"]


@pytest.mark.parametrize("haste", [459.9, 460, 500])
def test_stat_overflow_exclusions(haste):
    context = dict(crit_full=True, ability_haste=haste)
    ev = offer("1047", "1048", "1092", "1098")
    recommend.decorate_synergies(ev, None, (), context=context)
    assert [r["synergy_bonus"] for r in ev["slots"]] == [-2, 0, 0, 0]
    assert "暴击溢出" in ev["advice"]
    ev = offer("1030", "1068", "2")
    recommend.decorate_synergies(ev, None, (), context=context)
    assert [r["synergy_bonus"] for r in ev["slots"][:2]] == ([-1.5] * 2 if haste >= 460 else [0, 0])


@pytest.mark.parametrize("aid,partner,name", [
    ("1048", "1047", "暴击法术"), ("2016", "1029", "攻击特效"), ("1036", "1045", "持续灼烧"),
    ("1037", "1076", "护盾治疗"), ("1181", "1353", "体型生命")])
def test_system_is_one_bonus_without_statistical_pair(aid, partner, name):
    ev = offer("1", aid, "3")
    ctx = {"level": 7}
    recommend.decorate_synergies(ev, None, (), [partner, partner], context=ctx)
    row = ev["slots"][1]
    assert row["synergy_bonus"] == 1 and row["score"] == .9 and row["effective_score"] == 1.9
    assert recommend.promoted_label(row) == "体系首选"
    assert recommend.synergy_badges(row) == ["体系·" + name]
    data = styles(pairs=(AugmentPair((aid, partner), 300, .65, 100),),
                  scores=(FlowScore(aid, .12, 1000, 100),))
    recommend.decorate_synergies(ev, data, (), [partner], context=ctx, show_winrate=False)
    assert row["combo_with"] and row["context_bonus"] == 0 and row["synergy_bonus"] == 7
    assert "%" not in str(recommend.synergy_badges(row)) + str(row["reasons"]) + ev["advice"]


@pytest.mark.parametrize("change", [{"basis": "pbe"}, {"thin": "few"}, {"sample_warning": True},
                                    {"verdict": "nodata"}, {"score": None}])
def test_context_does_not_promote_unreliable_cards(change):
    ev = offer("1", "1195", "3")
    ev["slots"][1].update(change)
    recommend.decorate_synergies(ev, None, (), context={"enemies_profile": {"tank_count": 2}})
    assert ev["best_index"] == 0 and not ev["slots"][1]["synergy_bonus"]


def test_snapshot_gating_and_original_scores(engine):
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, replace(LIVE, level=15, crit_chance=100, ability_haste=460,
                                        enemies=(("Annie", (3084,)),) * 2))
    raw = offer("1068", "1047", "1195")
    engine._set(evaluation=raw)

    def bonuses():
        return [row["context_bonus"] for row in engine.snapshot()["evaluation"]["slots"]]

    assert bonuses() == [-3., -2., 1.2]
    assert "context_bonus" not in raw["slots"][0]
    engine._set(target_mode=False)
    assert bonuses() == [0, 0, 0]
    engine._set(target_mode=True, preview_hero_id="1")
    assert bonuses() == [0, 0, 0]
    engine._set(preview_hero_id=None)
    engine._publish_live(epoch, None)
    assert bonuses() == [0, 0, 0]


def test_three_views_four_cards(mw):
    ev = offer("1068", "1195", "1047", "3265")
    ctx = dict(level=11, ability_haste=460, crit_full=True, enemies_profile=dict(tank_count=2, physical_count=3))
    recommend.decorate_synergies(ev, None, (), context=ctx, show_winrate=False)
    boxes = [(300+i*140, 400, 400+i*140, 450) for i in range(4)]
    snap = dict(mw.engine.snapshot(), evaluation=ev, settings={"show_winrate": False}, offer={"boxes": boxes})
    mw._render_offer(ev, False)
    mw.overlay.panel._refresh_body(snap)
    layout = mw.overlay.badges._badge_layout(snap)
    assert len(layout) == 4
    for i, (row, _, _, lines, rect, *_) in enumerate(layout):
        for badge in row["context_badges"]:
            for text in (str(lines), mw.offer_cards[i].text(), mw.overlay.panel.info.text()):
                assert badge in text and "%" not in text
        if i:
            assert layout[i-1][4].right() < rect.left()
