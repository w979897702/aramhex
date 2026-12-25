"""第二波功能仅使用固定样本、临时目录与离屏控件。"""
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QMessageBox

from lolhex import history, i18n
from lolhex.data import store as data_store
from lolhex.data.playstyles import PlaystyleCache
from lolhex.liveclient import parse_live
from lolhex.ui.mainwindow import Tray
from lolhex.ui.reference import augment_rows, suitable_heroes
from scripts.update_aram_balance import parse_lua
from test_item_sets import STYLES, client, engine, entries, offline  # noqa: F401
from test_liveclient import response
from test_overlay_on_demand import scene  # noqa: F401
from test_settings_footer import mw, settle, fully_visible  # noqa: F401


def test_peek_does_not_steal_queue(tmp_path):
    cache = PlaystyleCache(tmp_path)
    try:
        job = Mock()
        cache._latest = "1"
        cache._queued = ("1", job)
        cache._results["17"] = STYLES
        assert cache.peek("17") is STYLES and cache.peek("22") is None
        assert cache._latest == "1" and cache._queued == ("1", job)
        job.cancel.assert_not_called()
    finally:
        cache._queued = None
        cache.close()


def test_preview_no_mine_get_and_no_other_modes(engine, monkeypatch):
    cache = engine.store.playstyles
    mine = replace(STYLES, blue_win_rate=.49)
    cache._results["17"] = mine
    get = Mock(return_value=None)
    monkeypatch.setattr(cache, "get", get)
    engine._set(champ_select={"mine": "17", "side": 1}, preview_hero_id="1", target_mode=True)
    assert "蓝方" in str(engine.snapshot()["champ_select"]["notes"])
    get.assert_called_once_with("1")
    engine.settings.show_winrate = False
    assert not engine.snapshot()["champ_select"]["notes"]
    engine._set(target_mode=False)
    assert "notes" not in engine.snapshot()["champ_select"]


def test_augment_names_use_translation(engine, monkeypatch):
    monkeypatch.setattr(i18n, "chinese_augment_name", lambda _: "后备名")
    engine._set(phase="ingame", evaluation={"slots": [{"augment_id": i} for i in ("3170", "9999999")]})
    names = engine.snapshot()["augment_names"]
    assert "强化 Q" in names["3170"] and names["9999999"] == "后备名"


def test_balance_parser_and_format(tmp_path, monkeypatch):
    lua = """return {
  ["Aatrox"] = { ["id"] = 266, ["other"] = { ["id"] = 1 }, -- 英雄
    ["aram"] = { ["dmg_dealt"] = 1.05, ["dmg_taken"] = 1, ["healing"] = 0.9,
        ["shielding"] = 1, ["ability_haste"] = -15, ["tenacity"] = 1.2,
        ["total_as"] = 1, ["energyregen_mod"] = 1.2 } },
  [Annie] = { [aram] = { [total_as] = 1.025 }, [id] = 1 },
  [Teemo] = { [id] = 17, [aram] = { [dmg_taken] = 1, [ability_haste] = 0 } },
}"""
    data = parse_lua(lua)
    assert set(data) == {"266", "1"}
    assert data_store.balance_text(data["266"]) == "乱斗平衡：输出+5% · 治疗-10% · 技能急速-15 · 韧性+20% · 能量回复+20%"
    assert "攻速+2.5%" in data_store.balance_text(data["1"])
    with pytest.raises(ValueError):
        parse_lua(lua[:-1])
    monkeypatch.setattr(data_store, "BALANCE", tmp_path / "missing.json")
    assert data_store.DataStore(tmp_path).aram_balance == {}


def test_fingerprint_for_only_changed_build(engine, client, monkeypatch):
    assert engine._item_set_tick().result(3)[0]
    engine._set(phase="ingame", champ_select=None, selected_style="ap")
    assert engine.snapshot()["shop_set_covered"]
    old, crit = STYLES.builds
    fresh = replace(STYLES, builds=(replace(old, pick_rate=.6), crit))
    monkeypatch.setattr(engine.store.playstyles, "get", lambda h: fresh)
    assert engine.snapshot()["shop_set_covered"]
    fresh = replace(STYLES, builds=(replace(old, core=entries(3089)), crit))
    assert not engine.snapshot()["shop_set_covered"] and not engine.snapshot()["shop_set_name"]
    engine._set(selected_style="crit")
    assert engine.snapshot()["shop_set_covered"]


def test_session_assist_and_description(scene, monkeypatch):
    e, p = scene.engine, scene.p
    monkeypatch.setattr(p, "give_back_focus", lambda: None)
    monkeypatch.setitem(e.store.augments, "1152", {"name": "钢化你心", "desc": "测试效果原文"})
    ev = {"slots": [{"augment_id": "1152", "index": 0, "name": "钢化你心", "verdict": "ok"}], "advice": "可选"}
    e._set(evaluation=ev)
    snap = dict(e.snapshot(), shop_set_covered=True, balance="乱斗平衡：承伤-10%")
    monkeypatch.setattr(e, "snapshot", lambda: snap)
    p.expanded = True
    p._refresh_body(snap)
    assert "承伤-10%" in p.hero_label.text() and not p.assist_once.isHidden()
    assert e.store.augments["1152"]["desc"] in p.info.toolTip()
    assert e.store.augments["1152"]["desc"] not in p.info.text()
    p.assist_once.click()
    assert p._assist_session == snap["match"].session_id and not p.visibility.quiet
    p.update_from(dict(snap, match=replace(snap["match"], session_id="new")))
    assert p._assist_session is None and p.visibility.quiet


@pytest.mark.parametrize("result", ["Win", "Lose", "unknown"])
def test_history_private_end_and_mode(engine, result, monkeypatch):
    monkeypatch.setattr(engine, "_prefetch_hero", lambda *_: None)
    data = response()
    data["allPlayers"][0].update(team="CHAOS", championName="Annie", items=[{"itemID": 9999}])
    data["allPlayers"][1]["team"] = "ORDER"
    data["events"] = {"Events": [{"EventName": "GameEnd", "Result": result}]}
    sample = parse_live(data)
    assert sample.result == result and sample.game_ended
    for mode in ("CLASSIC", "", "KIWI"):
        engine._set(phase="ingame", target_mode=None)
        epoch = engine._poll_context("ingame")
        engine._set(evaluation={"slots": [{"augment_id": "1152"}]})
        assert engine.record_augment(epoch[0], "1152")
        for _ in range(2):
            engine._publish_live(epoch, replace(sample, game_mode=mode))
        engine._publish_live(epoch, None)
        engine._set(phase="client")
        assert engine._suspended is None
        if mode != "KIWI":
            assert not engine.history.path.exists()
    rows = engine.history.read()
    assert len(rows) == 1 and rows[0]["result"] == result
    assert rows[0]["items"] == [1001, 3003] and rows[0]["augments"] == ["1152"]
    assert rows[0]["style"] == "法术流" and rows[0]["duration"] == 100 and rows[0]["hero_id"] == "17"
    assert not any(text in str(rows) for text in ("Annie", "本人", "其他", "riotId"))


def test_history_bounds_atomic_clear(tmp_path, monkeypatch):
    h = history.History(tmp_path)
    h.path.write_text("{}", encoding="utf8")
    assert h.read() == []
    assert h.append("17", "法术", (), (1,), 50, "Lose")
    row = h.read()[0]
    h.path.write_text(json.dumps([dict(row, name="他人")] + [row] * 200), encoding="utf8")
    h.append("17", "法术", (), (), 80, "unknown")
    h.append("17", "法术", (), (), 90, "Win")
    assert len(h.read()) == 200 and "50.0%" in history.summary(h.read()[:3])
    assert "—" in history.summary([h.read()[1]])
    with monkeypatch.context() as m:
        m.setattr(history, "atomic_write_text", Mock(side_effect=OSError))
        assert not h.clear() and len(h.read()) == 200
    assert h.clear() and h.read() == []


def test_reference_filters_and_tabs(mw, monkeypatch):
    from PySide6.QtCore import Qt
    e = mw.engine
    monkeypatch.setattr(e, "_prefetch_hero", lambda *_: None)
    page = mw.reference
    mw.resize(700, 820)
    for idx in range(5):
        mw.tabs.setCurrentIndex(idx)
        settle()
        fully_visible(mw.tabs.tabBar())
        assert not mw.centralWidget().horizontalScrollBar().maximum()
        assert not mw.centralWidget().verticalScrollBar().maximum()
        assert mw.tabs.tabBar().tabRect(idx).right() < mw.tabs.tabBar().width()
    mw.tabs.setCurrentWidget(page)
    assert len(e.store.aram_balance) >= 134
    assert page.table.rowCount() == len(e.store.heroes)
    for col in (0, 3, 4):
        page.table.sortItems(col, Qt.AscendingOrder)
        values = [page.table.item(i, col).data(Qt.UserRole + 1) for i in range(page.table.rowCount())]
        assert values == sorted(values)
    page.filter.setCurrentIndex(page.filter.findData("mage"))
    page.search.setText("安妮")
    assert page.table.rowCount() == 1
    page.table.cellClicked.emit(0, 0)
    assert mw.tabs.currentIndex() == 0 and "乱斗平衡" in mw.hero_label.text()
    mw.tabs.setCurrentWidget(page)
    mw.band_box.setCurrentIndex(1)
    assert page.table.rowCount() == 1
    assert page.caption.text().endswith("点击英雄查看出装与加点")
    page.kind.setCurrentIndex(1)
    assert page.table.rowCount() == len(e.store.augments) >= 320
    page.table.sortItems(2, Qt.DescendingOrder)
    rates = [page.table.item(i, 2).data(Qt.UserRole + 1) for i in range(page.table.rowCount())]
    assert rates == sorted(rates, reverse=True)
    page.filter.setCurrentIndex(page.filter.findData("prismatic"))
    page.search.setText("适应之力")
    assert page.table.rowCount() > 0
    assert "适应之力" in page.detail.toPlainText()
    assert all(e.store.augments[r[0]]["rarity"] == "prismatic" for r in augment_rows(e.store, "适应之力", "prismatic"))
    assert not page.table.horizontalScrollBar().maximum()
    e.history.append("17", "法术", ["3170"], [3040, 3042, 3121], 69, "Win")
    mw.tabs.setCurrentWidget(mw.history_page)
    settle()
    assert "强化 Q" in mw.history_page.detail.text() and "100.0%" in mw.history_page.summary.text()
    assert all(name in mw.history_page.detail.text() for name in ("炽天使", "魔切", "末日寒冬"))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
    mw.history_page.clear_button.click()
    assert e.history.read()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    mw.history_page.clear_button.click()
    assert not e.history.read() and not mw.history_page.table.rowCount()


def test_tray_and_tooltip(mw, monkeypatch, registry):
    tray = mw.tray = Tray(mw.engine, mw, mw.overlay)
    tray.timer.stop()
    monkeypatch.setattr(mw, "_busy", lambda: False)
    monkeypatch.setattr(mw, "_modal_open", lambda: False)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: None)
    mw._stage_update("installer", "9.9.9", "测试")
    assert tray.act_restart in tray.contextMenu().actions() and "9.9.9" in tray.act_restart.text()
    installed = Mock()
    monkeypatch.setattr(mw, "_install", installed)
    tray.act_restart.trigger()
    installed.assert_called_once_with("测试")
    assert tray.act_restart not in tray.contextMenu().actions()
    mw._render_offer({"advice": "可选", "slots": [{"index": 0, "verdict": "ok", "desc": "原文效果"}]}, True)
    assert "原文效果" in mw.offer_cards[0].text() and "原文效果" in mw.offer_cards[0].toolTip()
    tray.deleteLater()

def test_suitable_heroes_use_band_and_sample(mw, monkeypatch):
    store = mw.engine.store
    heroes = {"1": {"win_rate": .5}, "17": {"win_rate": .5}}
    combos = {"1": {"5": {"games": 1200, "win_rate": .56}},
              "17": {"5": {"games": 20, "win_rate": .95}}}
    table = Mock(return_value=(heroes, combos))
    monkeypatch.setattr(store.dataset, "table", table)
    assert suitable_heroes(store, "5") == "安妮"
    table.assert_called_once_with(store.effective_band())


def test_missing_game_end_and_local_whitelist():
    assert parse_live(response()).result == "unknown"
    data = response()
    data["events"] = {"Events": [{"EventName": "Other", "Result": "Win"}]}
    assert parse_live(data).result == "unknown"
