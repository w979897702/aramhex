from PySide6.QtWidgets import QApplication, QLabel

from lolhex.config import Settings
from lolhex.data.playstyles import parse_hero
from lolhex.engine import Engine
from lolhex.ui.build_widget import BuildWidget
from test_playstyles import documents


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
        assert main.tabs.count() == 4 and main.tabs.currentIndex() == 1
        assert "热 30.0%" in main.tabs.tabText(1)
        assert any("主 E" in w.text() for w in main.findChildren(QLabel))
        previous = main.scroll.widget()
        main.render(styles, owned_items={3089}, suggested_style="AD")
        assert main.scroll.widget() is previous and not main.suggestion.isHidden()
        label = next(w for w, item, kind in main._icons if item.id == 3089)
        assert "3500" in label.toolTip() and "法术强度" in label.toolTip()
        assert not label.mark.isHidden() and "✓ 已拥有" in label.toolTip()
        overlay.render(styles, "AP", suggested_style="AD")
        tall = overlay.scroll.maximumHeight()
        overlay.tabs.setCurrentIndex(3)
        assert not overlay.suggestion.isHidden()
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
