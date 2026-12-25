"""离线回放选卡、补记、撤销与购买装备，覆盖两端展示。"""
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QLabel

from lolhex import item_rules, recommend
from lolhex.data.playstyles import AugmentPair, FlowScore, HeroPlaystyles, ItemEntry, PlaystyleBuild, SpecialPlay
from lolhex.match_session import MatchSession
from lolhex.vision.detector import Calibration
from test_combat_prompts import cards
from test_match_reliability import LIVE
from test_overlay_on_demand import scene  # noqa: F401
from test_settings_footer import mw, settle  # noqa: F401


NAMES = {"1152": "钢化你心", "2": "乙", "3": "丙", "4": "丁"}
STEEL = ItemEntry(3084, "心之钢", price=3000)
SPECIAL = SpecialPlay("s", "叠钢流", "", ("钢化你心",), ("乙",), (STEEL,),
                      required_ids=("1152",), priority_ids=("2",))
PAIR = AugmentPair(("2", "1152"), 400, .654, 100)


def styles(*, pairs=(), scores=(), specials=(), low=False):
    builds = (PlaystyleBuild("ap", "法术流", augment_scores=scores, low_sample=low),
              PlaystyleBuild("ad", "普攻流", augment_scores=(FlowScore("3", .04, 400, 100),
                                                        FlowScore("4", -.015, 400, 100))),
              PlaystyleBuild("hp", "坦克流", core=(STEEL,), items=(STEEL,)))
    return HeroPlaystyles("17", "teemo", "ap", builds, specials, combinations=pairs)


def test_combo_best_partner_and_conclusions():
    ev = cards(3, 1, -1, -3)
    recommend._conclusions(ev)
    assert "必留" in ev["advice"]
    s = styles(pairs=(replace(PAIR, ids=("2", "3"), win_rate=.58), PAIR,
                      replace(PAIR, games=99, win_rate=.95), replace(PAIR, win_rate=1.1)))
    recommend.decorate_synergies(ev, s, (), ("3", "1152"), augment_names=NAMES)
    a, b, c, d = ev["slots"]
    assert [r["score"] for r in ev["slots"]] == [3, 1, -1, -3]
    assert ev["best_index"] == 1 and [r["verdict"] for r in ev["slots"]].count("best") == 1
    assert not a.get("conclusion") and d["conclusion"] == "⚠ 慎选"
    assert b["synergy_promoted"] and b["synergy_kind"] == "combo" and b["effective_score"] == 5.5
    assert b["combo_details"] == dict(partner_id="1152", partner_name="钢化你心", win_rate=.654, games=400)
    assert "连携「钢化你心」65.4%" in ev["advice"] and ev["advice"] in b["reasons"]
    assert "必留" not in ev["advice"] and c["verdict"] == "reroll"


@pytest.mark.parametrize("change", [dict(thin="few"), dict(sample_warning=True), dict(verdict="nodata"),
                                    dict(verdict="unknown"), dict(score=None)])
def test_unreliable_card_never_promoted(change):
    ev = cards(1, .9, 0)
    b = ev["slots"][1]
    b.update(change)
    recommend.decorate_synergies(ev, styles(pairs=(PAIR,)), (), ("1152",))
    assert b["synergy_bonus"] == 0 and ev["best_index"] == 0
    assert not b["synergy_promoted"] and b["combo_details"]


@pytest.mark.parametrize("games,minimum,rate,bonus", [
    (100, 101, .6, 0), (99, 10, .6, 0), (300, 300, .56, .8), (300, 300, .58, 1.5),
    (300, 100, None, 0), (300, 100, float("nan"), 0), (300, 100, .54, 0)])
def test_combo_lift_after_base_and_single_score(games, minimum, rate, bonus):
    ev = cards(2.5, 1, 0)
    ev["base_win"] = .54
    pair = AugmentPair(("2", "1152"), games, rate, minimum)
    recommend.decorate_synergies(ev, styles(pairs=(pair,)), (), ("1152",))
    assert ev["slots"][1]["synergy_bonus"] == bonus
    assert ev["best_index"] == 0


@pytest.mark.parametrize("delta,games,low,bonus", [
    (.02, 300, False, .5), (.2, 300, False, 2.5), (-.03, 300, False, -.525),
    (-.2, 300, False, -1.5), (-.05, 299, False, 0), (.08, 99, False, 0), (.08, 300, True, 0)])
def test_flow_weights_and_penalty(delta, games, low, bonus):
    ev = cards(1, .8, 0)
    s = styles(scores=(FlowScore("1", delta, games, 100),), low=low)
    recommend.decorate_synergies(ev, s, (), active="ap")
    a, b, _ = ev["slots"]
    assert a["synergy_bonus"] == bonus
    assert a["flow_delta"] == (None if low or games < 100 else delta)
    if bonus < 0:
        assert b["synergy_promoted"] and "契合偏低" in ev["advice"]
        assert recommend.promoted_label(b) == "流派首选"


def test_special_lock_and_independent_contributions():
    ev = cards(3, 1, 0)
    s = styles(pairs=(PAIR,), scores=(FlowScore("2", .04, 300, 100),), specials=(SPECIAL,))
    recommend.decorate_synergies(ev, s, (), ("1152",), "ap", augment_names=NAMES)
    assert ev["slots"][1]["synergy_bonus"] == 4.5 + 1 + 1.5
    assert ev["slots"][1]["synergy_kind"] == "combo"
    for active, bonus, title in [("ap", 1.2, "装备首选"), (SPECIAL.key, 4.7, "流派首选")]:
        ev = cards(2, 1, 0)
        b = ev["slots"][1]
        b.update(augment_id="1152", name="钢化你心")
        recommend.decorate_synergies(ev, s, (3084,), (), active)
        assert b["synergy_bonus"] == bonus and recommend.promoted_label(b) == title
        assert "心之钢" in str(b["reasons"])


def test_switch_precedence_and_immediate_undo():
    s = styles(specials=(SPECIAL,))
    m = MatchSession()
    m.update(m.session_id, None, {}, s, "ap")
    assert m.confirm_augment("3").suggested_reason == "augment_flow"
    live = replace(LIVE, items=(3084,))
    assert m.update(m.session_id, live, {}, s, "ap").suggested_style is None
    assert m.confirm_augment("4").suggested_style is None
    assert m.update(m.session_id, live, {}, s, "ap").suggested_reason == "equip"
    assert m.confirm_augment("1152").suggested_style == SPECIAL.key
    assert m.remove_augment("1152").suggested_style == "hp"
    assert m.update(m.session_id, live, {}, s, SPECIAL.key).suggested_style is None


def test_special_match_count_then_priority_and_exact_ids():
    other = replace(SPECIAL, id="b", required_ids=(), priority_ids=("3",))
    extra = replace(SPECIAL, id="c", required_ids=("1152", "4"))
    s = styles(specials=(SPECIAL, other, extra))
    def hint(*picked):
        return item_rules.suggest_style(s, "ap", (3084,), picked, NAMES)
    assert hint("1152", "3") == item_rules.StyleSuggestion(other.key, "augment_special", "钢化你心")
    assert hint("1152", "3", "4").style_key == extra.key
    assert hint("2").reason_kind == "equip"
    assert not item_rules.matches_augment("3", "钢化你心", SPECIAL.required_augments, SPECIAL.required_ids)


def test_flow_total_and_lead_both_required():
    hint = item_rules.suggest_style(styles(), "ap", (), ("3", "4"), NAMES)
    assert hint == item_rules.StyleSuggestion("ad", "augment_flow", "丙")
    for scores, picks in [((FlowScore("3", .016, 500, 100),), ("3",)), ((), ("4",))]:
        assert item_rules.suggest_style(styles(scores=scores), "ap", (), picks, NAMES) is None
    assert item_rules.suggest_style(styles(), "ap", (3084,), ("3",), NAMES).reason_kind == "equip"


def test_equipment_variants_and_missing_inventory():
    items = item_rules.augment_bonus_items(("1338", "1152", "1320", "1336", "1318", "1152"), None)
    assert [b.id for b in items] == [126697, 3084, 6676, 3031, 3157]
    assert not item_rules.augment_bonus_items(("1152",), (223084,))
    assert not item_rules.early_items(styles().builds[2], (223084,))
    assert not item_rules.augment_bonus_items(("1152",), (), PlaystyleBuild(
        "a", "流派", items=(ItemEntry(3084, "3084"),)), {})
    assert not item_rules.augment_bonus_items(("1152",), (), metadata={})
    for aid, group in item_rules.AUGMENT_ITEMS.items():
        choice = ItemEntry(max(group), "当前配装")
        build = PlaystyleBuild("a", "流派", items=(choice,))
        assert item_rules.augment_bonus_items((aid,), (), build, {})[0].id == choice.id
        assert not item_rules.augment_bonus_items((aid,), (min(group),), build, {})


@pytest.mark.parametrize("show", [True, False])
def test_real_views_promote_and_redact(mw, monkeypatch, show):
    e, p = mw.engine, mw.overlay.panel
    e.settings.show_winrate = show
    s = styles(pairs=(PAIR,), specials=(SPECIAL,))
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    monkeypatch.setattr(e.store.playstyles, "get", lambda _: s)
    e._set(phase="ingame", hero_id="17")
    e._set(selected_style="ap", previous_choices=("1152",))
    sid = e._match.session_id
    assert e.record_augment(sid, "1152")
    ev = cards(3, 1, 0)
    ev["slots"][1].update(win=.51, reasons=["本英雄胜率 51.0%"])
    boxes = Calibration.default(1920, 1080).pixel_boxes(1920, 1080)
    e._set(evaluation=ev, offer={"slots": ["1", "2", "3"], "boxes": boxes})
    snap = e.snapshot()
    assert snap["suggested_reason"] == "augment_special" and snap["suggested_detail"] == "钢化你心"
    assert ev["best_index"] == 0 and "synergy_bonus" not in ev["slots"][1]
    mw.refresh()
    p._refresh_body(snap)
    settle()
    _, title, _, lines, *_ = mw.overlay.badges._badge_layout(snap)[1]
    for text in [mw.offer_cards[1].text(), p.info.text(), title + str(lines)]:
        assert "连携首选" in text and "单卡 +1.0" in text
        assert "连携「钢化你心」" in text and ("65.4%" in text) == show
        assert ("51.0%" not in text) or show
    if not show:
        row = snap["evaluation"]["slots"][1]
        assert "%" not in str(row["reasons"]) + mw.offer_advice.text() + str(recommend.synergy_badges(row))
    widgets = mw.build_widget, p.build_widget
    for widget in widgets:
        assert "已选「钢化你心」 · 切到叠钢流" in widget.suggestion.toolTip()
        assert any("建议补 心之钢" in lab.text() for lab in widget.content.findChildren(QLabel))
        widget.ignore.click()
    e._publish_live(e._poll_context("ingame"), replace(LIVE, items=(3084,)))
    mw.refresh()
    p._refresh_body(e.snapshot())
    for widget in widgets:
        assert widget.suggestion.isHidden()
        assert all("海克斯装" not in lab.text() for lab in widget.content.findChildren(QLabel))
    assert e.record_augment(sid, "1152", remove=True)
    assert e.snapshot()["evaluation"]["best_index"] == 0 and not e.snapshot()["suggested_style"]


def test_brief_prefers_shop_name_and_clears_on_undo(scene):
    scene.engine.settings.prepare_overlay()
    p = scene.p
    snap = dict(scene.engine.snapshot(), shop_set_covered=True, suggested_style="ad", suggested_detail="丙",
                suggested_reason="augment_flow", suggested_style_name="普攻流", selected_style="ap")
    p.update_from(snap)
    assert "已选「丙」" in p._brief_text and "普攻流" in p._brief_text
    p.update_from(dict(snap, suggested_style=None))
    assert not p._brief_until
    p.update_from(dict(snap, suggested_shop_set_name="普攻流 51.0%"))
    assert p._brief_text == "建议商店切到 普攻流 51.0%"


def test_flow_switch_both_views_without_live_data(mw, monkeypatch):
    e, p = mw.engine, mw.overlay.panel
    s = styles()
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    monkeypatch.setattr(e.store.playstyles, "get", lambda _: s)
    e._set(phase="ingame", hero_id="17")
    e._set(selected_style="ap", previous_choices=("3",))
    assert e.record_augment(e._match.session_id, "3")
    snap = e.snapshot()
    assert snap["suggested_reason"] == "augment_flow" and snap["selected_style"] == "ap"
    mw.refresh()
    p._refresh_body(snap)
    for widget in (mw.build_widget, p.build_widget):
        assert widget.suggestion.toolTip() == f"已选「{snap['suggested_detail']}」更契合 · 切到普攻流"
    assert e.record_augment(e._match.session_id, "3", remove=True)
    assert not e.snapshot()["suggested_style"]


@pytest.mark.parametrize("basis", ["pbe", "rare", "tier_only", "global_win", None])
def test_non_hero_cards_do_not_gain_synergy_or_win(basis):
    ev = cards(1, .9, 0)
    b = ev["slots"][1]
    b["basis"] = basis
    recommend.decorate_synergies(ev, styles(pairs=(PAIR,)), (), ("1152",))
    assert ev["best_index"] == 0 and b["synergy_bonus"] == 0 and b["effective_score"] == .9
    assert b["combo_details"] and not b["synergy_promoted"]


@pytest.mark.parametrize("basis", ["pbe", "rare", "tier_only", "global_win"])
@pytest.mark.parametrize("delta,expected", [(-.1, 0), (.02, 0), (.04, 0), (.05, 1)])
def test_outside_original_requires_positive_strict_overtake(basis, delta, expected):
    ev = cards(2, 1, -2)
    ev["slots"][0]["basis"] = basis
    ev["advice"] += "（测试服数据）"
    original = ev["advice"]
    recommend.decorate_synergies(ev, styles(scores=(FlowScore("2", delta, 300, 100),)), ())
    assert ev["best_index"] == expected and ev["slots"][expected]["verdict"] == "best"
    assert sum(row["verdict"] == "best" for row in ev["slots"]) == 1
    assert "契合偏低" not in ev["advice"]
    if not expected:
        assert ev["advice"] == original


@pytest.mark.parametrize("delta", [.03, -.04, 0])
def test_unchanged_winner_keeps_advice_and_once_only_conclusion(delta):
    ev = cards(4, 0, -1)
    original = ev["advice"] + "；「丙」胜率虽高但样本偏少（未识别英雄，按全英雄数据）"
    ev["advice"] = original
    recommend._conclusions(ev)
    recommend.decorate_synergies(ev, styles(scores=(FlowScore("1", delta, 300, 100),
                                                     FlowScore("2", .02, 300, 100))), ())
    assert ev["advice"].startswith(original)
    assert ev["advice"].count("必留·别刷") == 1
    assert ("契合「法术流」" in ev["advice"]) == (delta > 0)
    assert "契合偏低" not in ev["advice"]


@pytest.mark.parametrize("scores,warning", [((-2, -2.1, -4), "建议刷新"),
                                             ((-4, -4.1, -5), "建议刷新 · ⚠ 慎选")])
def test_promoted_but_weak_card_stays_red(mw, scores, warning):
    ev = cards(*scores)
    recommend.decorate_synergies(ev, styles(scores=(FlowScore("2", .02, 300, 100),)), ())
    b = ev["slots"][1]
    assert b["synergy_promoted"] and b["conclusion"] == warning
    assert not recommend.promoted_label(b)
    snap = dict(mw.engine.snapshot(), evaluation=ev, offer={
        "boxes": Calibration.default(1920, 1080).pixel_boxes(1920, 1080)})
    mw._render_offer(ev, True)
    text = mw.offer_cards[1].text()
    assert "#b44629" in text and warning in text and "流派首选" not in text
    _, title, color, *_ = mw.overlay.badges._badge_layout(snap)[1]
    assert title == warning and color.name() == "#ff7a6b"
    mw.overlay.panel._refresh_body(snap)
    assert f"#ff7a6b'>{warning}" in mw.overlay.panel.info.text()


@pytest.mark.parametrize("iid", [3078, 3100, 3508, 6662])
def test_sheen_completed_item_stops_purchase_prompt_and_promotes(iid):
    assert item_rules.augment_bonus_items(("1996",), ())[0].id == 3057
    build = PlaystyleBuild("a", "流派", items=(ItemEntry(iid, "咒刃成装"),))
    assert item_rules.augment_bonus_items(("1996",), (), build)[0].id == iid
    assert not item_rules.augment_bonus_items(("1996",), (iid,))
    ev = cards(2, 1, 0)
    b = ev["slots"][1]
    b["augment_id"] = "1996"
    recommend.decorate_synergies(ev, styles(), (iid,), metadata={str(iid): {"name": "现役咒刃装"}})
    assert b["item_synergy"] and b["synergy_promoted"] and b["synergy_reason"] == "已购「现役咒刃装」"


def test_engine_uses_active_metadata_and_suppresses_non_target_suggestions(scene, monkeypatch):
    e = scene.engine
    ev = cards(2, 1, 0)
    ev["slots"][1]["augment_id"] = "1318"
    metadata = {"223157": {"name": ""}, "3157": {"name": "新版中娅"}}
    monkeypatch.setattr("lolhex.engine.item_metadata", lambda store: metadata)
    match = replace(e.state["match"], owned_items=(223157,), suggested_style="ad",
                    suggested_reason="augment_flow", suggested_detail="技能")
    e._set(evaluation=ev, match=match, target_mode=True)
    assert "新版中娅" in e.snapshot()["evaluation"]["advice"]
    e._set(target_mode=False)
    snap = e.snapshot()
    assert not any(snap.get(key) for key in ("suggested_style", "suggested_reason", "suggested_detail"))
    assert not snap["match"].suggested_style and e.state["match"].suggested_style == "ad"


def test_panel_resizes_when_only_build_changes_and_escapes_button(mw, monkeypatch):
    p = mw.overlay.panel
    s = styles()
    s = replace(s, builds=(replace(s.builds[0], items=(STEEL,), core=(STEEL,), starter=(STEEL,)), *s.builds[1:]))
    monkeypatch.setattr(mw.engine, "hero_panel", lambda hid: {"playstyles": s})
    snap = dict(mw.engine.snapshot(), hero_id="17", selected_style="ap", picked_augments=("1996",),
                augment_names={"1996": "升级：耀光"}, phase="ingame")
    changes = []
    monkeypatch.setattr(p, "_place_body", lambda: changes.append(p.build_widget.sizeHint().height()))
    p._refresh_body(snap)
    settle()
    initial = p.info.text()
    before = p.build_widget.sizeHint().height()
    changes.clear()
    p._refresh_body(dict(snap, owned_items=(3078,)))
    assert p.info.text() == initial and changes and changes[-1] < before
    assert all("海克斯装" not in label.text() for label in p.build_widget.content.findChildren(QLabel))
    changes.clear()
    p._refresh_body(dict(snap, owned_items=(3078,), suggested_style="ad", suggested_reason="augment_flow",
                         suggested_detail="甲&乙"))
    assert p.info.text() == initial and changes
    assert "甲&&乙" in p.build_widget.suggestion.text() and "甲&乙" in p.build_widget.suggestion.toolTip()


@pytest.mark.parametrize("change", [dict(hero_id="1"), dict(suggested_style=None), dict(suggested_style="hp")])
def test_collapsed_ignore_expires_when_target_changes(scene, change):
    p = scene.p
    snap = dict(scene.engine.snapshot(), suggested_style="ad", selected_style="ap")
    p.build_widget._ignored = ("17", "ad")
    p.update_from(snap)
    assert not p.expanded and p.build_widget._ignored == ("17", "ad")
    p.update_from(dict(snap, **change))
    assert not p.expanded and p.build_widget._ignored is None


def test_missing_promoted_name_and_keep_label(mw):
    ev = cards(3, 2, 1)
    b = ev["slots"][1]
    b.pop("name")
    b["rank"] = 1
    recommend.decorate_synergies(ev, styles(pairs=(PAIR,)), (), ("1152",))
    assert b["conclusion"] == "必留·别刷" and recommend.promoted_label(b) == "连携首选"
    mw.overlay.panel._refresh_body(dict(mw.engine.snapshot(), evaluation=ev))
    assert "连携首选 · 未识别" in mw.overlay.panel.info.text()
