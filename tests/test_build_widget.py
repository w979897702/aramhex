from PySide6.QtWidgets import QApplication, QLabel

from lolhex.config import Settings
from lolhex.data.playstyles import parse_hero
from lolhex.engine import Engine
from lolhex.ui.build_widget import BuildWidget
from test_playstyles import documents


def test_archmage_selection_refresh_and_tab_switch(store, tmp_path):
    from lolhex.data.playstyles import HeroPlaystyles, PlaystyleBuild, SpecialPlay

    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(), home=tmp_path, store=store)
    special = SpecialPlay("1", "大法师", "循环玩法", (), (), (), archmage_loop=("W", "R"))
    styles = HeroPlaystyles("51", "caitlyn", "ad", (PlaystyleBuild("ad", "射手"),), (special,))
    store.playstyles._results["51"] = styles
    engine._set(hero_id="51")
    widget = BuildWidget(engine, compact=True)
    live = dict(live_connected=True, ability_levels={"W": 1, "R": 3}, ability_haste=436)
    try:
        widget.resize(320, 450)
        widget.render(styles, "special:1", picked_augments=("12018",), **live)
        app.processEvents()
        assert "需纯粹主义者-术师（436 急速）" in widget._loop_live.text()
        assert widget.scroll.horizontalScrollBar().maximum() == 0
        content = widget.content
        widget.render(styles, "special:1", picked_augments=("1", "2018"), **live)
        assert widget.content is content
        assert "436/436 · 已达理论无限循环" in widget._loop_live.text()
        widget.tabs.setCurrentIndex(0)
        widget.tabs.setCurrentIndex(1)
        assert "436/436" in widget._loop_live.text()
        widget.render(styles, "special:1", picked_augments=(), **live)
        assert "436/500上限" in widget._loop_live.text()
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()
        engine.stop()


def test_shared_tabs_and_tooltips(store, tmp_path):
    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(), home=tmp_path, store=store)
    data = documents()
    styles = parse_hero(data["heroes/teemo.json"], data["resources/items.json"],
                        data["special-plays/teemo.json"])
    store.playstyles._results["17"] = styles
    engine._set(hero_id="17")
    main, overlay = BuildWidget(engine), BuildWidget(engine, compact=True)
    try:
        for view in (main, overlay):
            view.resize(330, 350)
            view.render(styles)
            view.show()
        app.processEvents()
        assert "#9a6b00" in main.summary.styleSheet()
        main._pixmaps["过期"] = object()
        main._icon_version = -100
        main.render(styles)
        assert "过期" not in main._pixmaps
        assert main.tabs.count() == 4 and main.tabs.currentIndex() == 1
        assert "热 30.0%" in main.tabs.tabText(1)
        assert any("主 E" in w.text() for w in main.findChildren(QLabel))
        assert main.scroll is None and "#dceaff" in main.tabs.styleSheet()
        assert not overlay.all_styles.isHidden() and "特殊" in overlay.style_buttons[3].accessibleName()
        previous = main.content
        main.render(styles, owned_items={3089}, suggested_style="AD")
        assert main.content is previous and not main.suggestion.isHidden()
        label = next(w for w, item, kind in main._icons if item.id == 3089)
        assert "3500" in label.toolTip() and "法术强度" in label.toolTip()
        assert not label.mark.isHidden() and "✓ 已拥有" in label.toolTip()
        overlay.render(styles, "AP", suggested_style="AD")
        tall = overlay.scroll.maximumHeight()
        overlay.tabs.setCurrentIndex(3)
        assert overlay.suggestion.isHidden()
        assert overlay.scroll.maximumHeight() < tall
        overlay.tabs.setCurrentIndex(1)
        assert overlay.scroll.maximumHeight() == tall and not overlay.suggestion.isHidden()
        main.suggestion.click()
        assert engine.selected_style == "AD"
        overlay.render(styles, engine.selected_style)
        assert overlay.tabs.currentIndex() == 0
        overlay.tabs.setCurrentIndex(3)
        assert engine.selected_style == "special:01"
        main.render(styles, engine.selected_style)
        assert any("必备海克斯" in w.text() and "虚幻武器" in w.text() for w in main.findChildren(QLabel))
        assert any("利用蘑菇" in w.text() for w in overlay.findChildren(QLabel))
        main.render(None)
        assert main.isHidden()
    finally:
        for view in (main, overlay):
            view.close()
            view.deleteLater()
        app.processEvents()
        engine.stop()


def test_compact_ownership_and_cached_icons(tmp_path, store, monkeypatch):
    import pytest
    from PySide6.QtGui import QPixmap
    from lolhex.data.playstyles import HeroPlaystyles, ItemEntry, PlaystyleBuild
    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(), home=tmp_path, store=store)
    path = str(tmp_path / "icon.png")
    pix = QPixmap(32, 32)
    pix.fill()
    assert pix.save(path)
    monkeypatch.setattr(engine.icons, "external", lambda *a: path)
    widget = BuildWidget(engine, compact=True)
    build = PlaystyleBuild("ap", "法术流", .532, .21, core=(ItemEntry(3031, "无尽", price=3000),))
    styles = HeroPlaystyles("17", "teemo", "ap", (build,))
    try:
        widget.render(styles, live_connected=True)
        assert widget.tabs.tabText(0) == "法术流 53%"
        assert widget.summary.text() == "热度 21.0%"
        icon = widget._icons[0][0]
        assert "无尽 · 3000 金币" in icon.toolTip() and icon.mark.isHidden()
        assert len(widget._pixmaps) == 1 and "2px solid" not in icon.styleSheet()
        assert icon.findChildren(QLabel) == [icon.mark]
        monkeypatch.setattr("lolhex.ui.build_widget.QPixmap", lambda *_: pytest.fail("不应重复解码图标"))
        widget.render(styles, owned_items=(3031,), live_connected=True)
        assert not icon.mark.isHidden() and "已拥有" in icon.toolTip()
        widget.render(styles, live_connected=True)
        assert icon.mark.isHidden() and "已拥有" not in icon.toolTip()
    finally:
        widget.close()
        engine.stop()


def test_early_item_only_when_connected(tmp_path, store):
    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(), home=tmp_path, store=store)
    raw = documents()["heroes/teemo.json"]
    raw["builds"][1]["items"] = {"core": [{"id": 3003}]}
    styles = parse_hero(raw)
    widget = BuildWidget(engine, compact=True)
    try:
        for connected, owned, expected in [(False, (), False), (True, (), True), (True, (3070,), False)]:
            widget.render(styles, owned_items=owned, live_connected=connected)
            assert any(w.text() == "早买小件" for w in widget.scroll.widget().findChildren(QLabel)) == expected
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()
        engine.stop()


def test_hubris_alias_ownership_and_early_hint(tmp_path, store):
    from lolhex.data.playstyles import HeroPlaystyles, ItemEntry, PlaystyleBuild
    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(), home=tmp_path, store=store)
    widget = BuildWidget(engine, compact=True)
    try:
        for target, actual in ((6697, 126697), (126697, 6697)):
            build = PlaystyleBuild("ad", "物理", items=(ItemEntry(target, "狂妄"),))
            styles = HeroPlaystyles("17", "teemo", "ad", (build,))
            widget.render(styles, owned_items={actual}, live_connected=True)
            assert len(widget._icons) == 1
            label, item, _ = widget._icons[0]
            assert item.id == target and not label.mark.isHidden()
            assert "✓ 已拥有" in label.toolTip()
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()
        engine.stop()


def test_main_build_row_geometry_in_small_window(store, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QScrollArea, QWidget
    from lolhex.ui.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(), home=tmp_path, store=store)
    data = documents()
    styles = parse_hero(data["heroes/teemo.json"], special=data["special-plays/teemo.json"])
    monkeypatch.setattr(store.playstyles, "get", lambda hid: styles)
    window = MainWindow(engine, SimpleNamespace(set_visible=lambda *_: None))
    window.timer.stop()
    try:
        window.show()
        engine._set(phase="ingame", hero_id="17")
        window.refresh()
        window.tab_hero.setText("<br>".join(["长攻略"] * 60))
        build = window.build_widget
        assert build.findChild(QScrollArea) is None
        for height in (820, 526):
            window.resize(700, height)
            build.tabs.setCurrentIndex(3)
            app.processEvents()
            build.tabs.setCurrentIndex(1)
            for _ in range(3):
                app.processEvents()
            rows = build.content.findChildren(QWidget, "buildRow")
            assert len(rows) == 6 and window.tabs.widget(0).verticalScrollBar().maximum() > 0
            previous = -1
            for row in rows:
                rect = QRect(row.mapTo(build, QPoint()), row.size())
                assert row.isVisible() and build.rect().contains(rect)
                assert rect.top() > previous + 3
                for child in row.findChildren(QLabel):
                    if child.isVisible():
                        assert rect.contains(QRect(child.mapTo(build, QPoint()), child.size()))
                previous = rect.bottom()
            assert all(label.height() >= 32 for label, _, _ in build._icons)
            assert window.tab_hero.y() > build.geometry().bottom()
    finally:
        window.hide()
        window.deleteLater()
        app.processEvents()
        engine.stop()
