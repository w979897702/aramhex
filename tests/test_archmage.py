"""仅使用冷却快照、模拟的 2999 响应和离屏窗口验证大法师提示。"""
import json
from datetime import date
from itertools import combinations
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from lolhex import archmage, liveclient, patch
from lolhex.data import store as data_store
from lolhex.data.playstyles import HeroPlaystyles, PlaystyleBuild, SpecialPlay
from lolhex.ui.build_widget import BuildWidget
from scripts.update_spell_cooldowns import generate, parse_champion
from test_liveclient import response
from test_match_reliability import engine  # noqa: F401
from test_settings_footer import mw, settle  # noqa: F401


TABLE = json.loads(data_store.SPELL_COOLDOWNS.read_text(encoding="utf-8"))["heroes"]


def test_cdragon_ammo_and_normal_spells(tmp_path):
    data = {"id": 22, "spells": [
        {"spellKey": "e", "cooldownCoefficients": [1]*6,
         "ammo": {"maxAmmo": [2]*6, "ammoRechargeTime": [90, 80, 70, 60, 50, 1]}},
        {"spellKey": "r", "cooldownCoefficients": [100, 80, 60, 1, 1, 1],
         "ammo": {"maxAmmo": [0, 0, 0, 1, 1, 1], "ammoRechargeTime": [1]*6}},
        {"spellKey": "W", "cooldownCoefficients": [7.12346, 6, 5, 4, 0, 0],
         "ammo": {"maxAmmo": [1]*6, "ammoRechargeTime": [0]*6}},
        {"spellKey": "q", "cooldownCoefficients": [0, 0, 0, 0, 0, 9]},
        {"spellKey": "P", "cooldownCoefficients": [20]*6}, None]}
    (tmp_path / "22.json").write_text(json.dumps(data), encoding="utf-8")
    rows = generate(tmp_path, date(2026, 12, 25))
    assert rows["updated"] == "2026-12-25"
    assert rows["heroes"]["22"] == {"W": {"cd": [7.123, 6, 5, 4, 0], "ammo": False},
                                    "E": TABLE["22"]["E"], "R": TABLE["22"]["R"]}
    assert parse_champion({"spells": None}) == {}
    (tmp_path / "23.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        generate(tmp_path, date.today())


@pytest.mark.parametrize("contents", [None, "{", "[]", '{"heroes": []}', '{"heroes":{"22":null}}'])
def test_invalid_cooldown_table(tmp_path, monkeypatch, contents):
    path = tmp_path / "无效.json"
    if contents:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(data_store, "SPELL_COOLDOWNS", path)
    assert data_store.DataStore(tmp_path).spell_cooldowns == {}


def test_packaging_and_all_champions(store):
    assert len(TABLE) == 173 and store.spell_cooldowns == TABLE
    spec = Path(__file__).parents[1] / "packaging/lolhex.spec"
    assert '("../lolhex/data/spell_cooldowns.json", "lolhex/data")' in spec.read_text("utf-8")
    assert patch.is_patchable("_internal/lolhex/data/spell_cooldowns.json")
    for hid, spells in TABLE.items():
        for skills in combinations(spells, 2):
            plan = archmage.plan(hid, skills, TABLE)
            assert plan.minimum >= 234 and plan.recommendation
            assert all(spells[skills[0]]["cd"][i-1] > 0 and spells[skills[1]]["cd"][j-1] > 0
                       for i, j, _ in plan.costs)


def test_cdragon_table_round_trip(tmp_path):
    # 由内置快照合成六级数组，覆盖全部常规与充能技能，仅读写临时目录。
    for hid, spells in TABLE.items():
        rows = []
        for key, info in spells.items():
            cd = info["cd"] + [0] * (6 - len(info["cd"]))
            row = {"spellKey": key.lower(), "cooldownCoefficients": cd}
            if info["ammo"]:
                row.update(cooldownCoefficients=[1]*6, ammo={"maxAmmo": [2]*6, "ammoRechargeTime": cd})
            rows.append(row)
        (tmp_path / f"{hid}.json").write_text(json.dumps({"id": int(hid), "spells": rows}), encoding="utf-8")
    assert generate(tmp_path, date.today())["heroes"] == TABLE


@pytest.mark.parametrize("hid,pair,expected,warning", [
    ("22", "ER", "2级E+2级R / 4级E+3级R", "勿点满5级E"),
    ("51", "WR", "1级W+任意级R", "勿升W"),
    ("245", "WR", "1级W+3级R", "勿升W"),
    ("81", "ER", "1级E+3级R", "勿升E"),
    ("53", "WR", "任意级W+3级R", ""),
    ("12", "QW", "同级Q+W 1~5级均可", "")])
def test_best_ranks(hid, pair, expected, warning):
    plan = archmage.plan(hid, tuple(pair), TABLE)
    assert expected in plan.recommendation
    assert warning in plan.warning if warning else not plan.warning


def test_ashe_thresholds_and_recovery():
    plan = archmage.plan("22", ("E", "R"), TABLE)
    assert plan.minimum == 234 and "300 急速" in plan.warning
    assert "已达理论无限循环" in plan.live_status({"E": 2, "R": 2}, 234)
    assert "还差 0.5 急速" in plan.live_status({"E": 4, "R": 3}, 233.5)
    assert "还差 0.01 急速" in plan.live_status({"E": 4, "R": 3}, 233.99999)
    current = plan.live_status({"E": 2, "R": 3}, 230)
    assert "230/345" in current and "还差 115 急速" in current
    assert "升至 4级E+3级R 可降至 234 急速" in current
    over = plan.live_status({"E": 5, "R": 3}, 290)
    assert "290/300" in over and "升至" not in over
    unlearned = plan.live_status({"E": 3, "R": 0}, 500)
    assert "4级E+3级R" in unlearned and "已达" not in unlearned
    assert "已达" not in plan.live_status({"E": 2, "R": 2}, None)
    assert not plan.live_status({"E": 6, "R": 1}, 0)
    assert not plan.live_status({"E": 2}, 500)
    assert archmage.minimum_haste(0.1, 0.12) == 300


@pytest.mark.parametrize("loop", [(), ("E",), ("E", "E"), ("Q", "R"), ("Q", "W", "E"), ("P", "W")])
def test_invalid_pair(loop):
    assert archmage.plan("22", loop, TABLE) is None


def _live_data():
    raw = response()
    active = raw["activePlayer"]
    active["abilities"] = {key: {"abilityLevel": n} for key, n in zip("QWER", (0, 4, 2, 3))}
    active["championStats"] = {"abilityHaste": 230.5}
    raw["allPlayers"][0]["championStats"] = {"abilityHaste": 999}
    return raw


@pytest.mark.parametrize("bad", [-1, None, True, "1", float("nan"), float("inf")])
def test_invalid_live_data(bad):
    raw = _live_data()
    active = raw["activePlayer"]
    active["abilities"]["E"]["abilityLevel"] = bad
    active["abilities"]["W"]["abilityLevel"] = 2.5
    active["championStats"]["abilityHaste"] = bad
    live = liveclient.parse_live(raw)
    assert live.ability_levels == {"Q": 0, "R": 3} and live.ability_haste is None
    active.update(abilities=[], championStats=[])
    live = liveclient.parse_live(raw)
    assert live.ability_levels is None and live.ability_haste is None


def test_live_session_isolated_from_preview_and_disconnect(engine):
    live = liveclient.parse_live(_live_data())
    assert live.ability_levels == {"Q": 0, "W": 4, "E": 2, "R": 3} and live.ability_haste == 230.5
    engine._set(phase="ingame")
    epoch = engine._poll_context("ingame")
    engine._publish_live(epoch, live)
    snap = engine.snapshot()
    assert snap["ability_levels"] == live.ability_levels and snap["ability_haste"] == 230.5
    snap["ability_levels"]["E"] = 1
    assert engine.snapshot()["ability_levels"]["E"] == 2
    engine._set(preview_hero_id="1")
    assert engine.snapshot()["ability_levels"] is None and engine.snapshot()["ability_haste"] is None
    engine._set(preview_hero_id=None, hero_id="1")
    assert engine.snapshot()["ability_haste"] is None
    engine._set(hero_id="17")
    engine._publish_live(epoch, None)
    snap = engine.snapshot()
    assert snap["match"].ability_levels is None and snap["match"].ability_haste is None
    assert snap["ability_levels"] is None and snap["ability_haste"] is None


def _styles(loop=("E", "R")):
    special = SpecialPlay("1", "大法师", "循环玩法", ("大法师",), (), (), archmage_loop=loop)
    return HeroPlaystyles("22", "ashe", "ad", (PlaystyleBuild("ad", "射手"),), (special,))


@pytest.mark.parametrize("compact,width", [(True, 320), (True, 360), (False, 620)])
def test_widget_wrap_and_live_changes(engine, compact, width):
    app = QApplication.instance() or QApplication([])
    widget = BuildWidget(engine, compact=compact)
    styles = _styles()
    widget.resize(width, 450)
    try:
        widget.render(styles, "special:1", live_connected=True, ability_levels={"E": 2, "R": 3}, ability_haste=220)
        settle()
        labels = widget.content.findChildren(QLabel)
        assert any("大法师循环  E ⇄ R" in label.text() for label in labels)
        assert any("理论最低 234" in label.text() for label in labels)
        assert any("勿点满5级E" in label.text() for label in labels)
        assert "可降至 234" in widget._loop_live.text()
        for label in labels:
            assert label.geometry().right() < widget.content.width()
            assert label.height() >= label.heightForWidth(label.width()), label.text()
        if compact:
            assert widget.scroll.horizontalScrollBar().maximum() == 0
        content = widget.content
        widget.render(styles, "special:1", live_connected=True, ability_levels={"E": 4, "R": 3}, ability_haste=234)
        assert widget.content is content and "已达理论无限循环" in widget._loop_live.text()
        widget.render(styles, "special:1")
        assert widget._loop_live.isHidden() and not widget._loop_live.text()
        widget.render(_styles(("Q", "W", "R")), "special:1")
        assert widget._loop_live is None
        assert any("大法师循环" in label.text() for label in widget.content.findChildren(QLabel))
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()


def test_real_views_follow_own_hero(mw, monkeypatch):
    e = mw.engine
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    monkeypatch.setattr(e.store.playstyles, "get", lambda _: _styles())
    raw = _live_data()
    raw["allPlayers"][1]["rawChampionName"] = "game_character_displayname_Ashe"
    e._set(phase="ingame", hero_id="22")
    e._publish_live(e._poll_context("ingame"), liveclient.parse_live(raw))
    e._set(selected_style="special:1")
    mw.refresh()
    mw.overlay.panel._refresh_body(e.snapshot())
    settle()
    for widget in (mw.build_widget, mw.overlay.panel.build_widget):
        assert "230.5/345" in widget._loop_live.text()
