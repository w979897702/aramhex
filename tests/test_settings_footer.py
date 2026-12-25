"""设置表单可滚动，页底检查更新始终可见，公共英雄区域在三页保持一致。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtTest import QTest


@pytest.fixture
def mw(tmp_path, monkeypatch):
    monkeypatch.setenv("ARAMHEX_HOME", str(tmp_path))
    # 其他 GUI 测试遗留的首次欢迎定时器也可能在 processEvents 时触发。
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow
    from lolhex.ui import theme
    from lolhex.ui.overlay import Overlay

    old = app.style().objectName(), app.palette(), app.styleSheet()
    theme.apply(app)  # 按真实外观量尺寸
    settings = Settings.load()
    settings.seen_welcome = True
    engine = Engine(settings)
    overlay = Overlay(engine)
    window = MainWindow(engine, overlay)
    overlay.timer.stop()
    window.show()
    window.refresh()
    for timer in window.findChildren(QTimer):
        timer.stop()
    yield window
    window.hide()
    overlay.set_visible(False)
    window.deleteLater()
    overlay.panel.deleteLater()
    overlay.badges.deleteLater()
    overlay.champ.deleteLater()
    engine.stop()
    app.removeTranslator(app._zh)
    app.setStyleSheet(old[2])
    app.setStyle(QtWidgets.QStyleFactory.create(old[0]) or "Fusion")
    app.setPalette(old[1])
    app.processEvents()


def settle():
    for _ in range(5):
        QtWidgets.QApplication.processEvents()


def fully_visible(widget):
    """isVisible 本身不能发现按钮已被某层滚动区裁掉。"""
    assert widget.isVisible()
    rect = widget.rect()
    node = widget
    while node.parentWidget():
        rect.translate(node.pos())
        node = node.parentWidget()
        assert node.rect().contains(rect)


@pytest.mark.parametrize("size", [(700, 820), (700, 720), (700, 680), (700, 526), (667, 424)])
def test_update_visible_without_scrolling(mw, monkeypatch, size):
    mw.resize(*size)
    mw.tabs.setCurrentIndex(2)
    settle()
    outer = mw.centralWidget()
    assert outer.verticalScrollBar().value() == 0
    fully_visible(mw.btn_check)
    calls = []
    monkeypatch.setattr(mw, "check_update", lambda manual=False: calls.append(manual))
    QTest.mouseClick(mw.btn_check, Qt.LeftButton)
    assert calls == [True]


def test_default_window_shows_every_setting_without_scrolling(mw):
    """1.1.7：默认窗口大小下设置页一屏放下，不用滚动就能看到最后一项（没有保存按钮，改了就生效）。"""
    assert mw.hotkey_mode.currentData() == "off" and mw.hotkey_status.isHidden()
    mw.resize(700, 820)
    mw.status.setText("<b>状态：</b>客户端<br><b>海克斯识别：</b>待机<br><b>数据：</b>全体 · 16.22 版本")
    mw.tabs.setCurrentIndex(2)
    settle()
    form = mw.tabs.widget(2).findChild(QtWidgets.QScrollArea)
    assert form.verticalScrollBar().maximum() == 0
    assert not form.horizontalScrollBar().maximum()
    assert not mw.centralWidget().horizontalScrollBar().maximum()
    assert not mw.centralWidget().verticalScrollBar().maximum()
    assert mw.set_update_mirror.mapTo(mw, QPoint(0, mw.set_update_mirror.height())).y() < mw.about_label.mapTo(mw, QPoint()).y()
    for widget in (mw.set_assist_mode, mw.set_update_mirror, mw.set_lang, mw.corner_hint, mw.set_badge,
                   mw.badge_preview, mw.set_usage, mw.btn_check, mw.hotkey_mode, mw.set_bg):
        fully_visible(widget)
    mw.hotkey_mode.setCurrentIndex(mw.hotkey_mode.findData("custom"))
    settle()
    fully_visible(mw.hotkey_box)
    fully_visible(mw.hotkey_status)
    assert form.horizontalScrollBar().maximum() == form.verticalScrollBar().maximum() == 0
    mw.set_update_mirror.setCurrentIndex(mw.set_update_mirror.findData("custom"))
    mw.set_update_mirror_custom.setText("http://bad.example/")
    mw.set_update_mirror_custom.editingFinished.emit()
    settle()
    fully_visible(mw.mirror_error)
    fully_visible(mw.set_update_mirror_custom)
    assert mw.set_update_mirror_custom.width() >= 120
    assert form.horizontalScrollBar().maximum() == form.verticalScrollBar().maximum() == 0


def test_dismiss_welcome_persists(mw):
    from lolhex.config import Settings
    mw.engine.settings.seen_welcome = False
    mw.refresh()
    steps = [label.text() for label in mw.welcome.findChildren(QtWidgets.QLabel)]
    assert any("屏幕角落" in text and "浮窗按钮" in text and "按 P" in text for text in steps)
    assert not any("Alt" in text for text in steps)
    mw.dismiss_welcome.click()
    mw.refresh()
    assert mw.welcome.isHidden() and Settings.load().seen_welcome


def test_local_diagnostics_controls_and_redaction(mw, tmp_path, monkeypatch):
    from zipfile import ZipFile
    from PySide6.QtGui import QDesktopServices

    mw.resize(700, 820)
    mw.tabs.setCurrentIndex(2)
    mw.engine.settings.update_mirror = "https://private.example/"
    mw.engine._set(phase="client", lcu_status="permission_denied")
    mw.refresh()
    settle()
    assert mw.tabs.widget(2).findChild(QtWidgets.QScrollArea).verticalScrollBar().maximum() == 0
    fully_visible(mw.btn_diagnostics)
    fully_visible(mw.btn_check)
    assert "权限不足" in mw.status.toolTip() and mw.status.text().count("●") == 5
    header = "2026-12-12 10:20:30,000 INFO lolhex.engine: "
    private = "姓名#1234 token=private https://private.example/"
    (tmp_path / "aramhex.log").write_text(header + "运行资源：已运行=2小时 " + private + "\n" +
                                          header + private + "\n", encoding="utf8")
    export = tmp_path / "诊断.zip"
    opened, copied = [], []
    from types import SimpleNamespace
    monkeypatch.setattr(QtWidgets.QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (str(export), ""))
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    actions = mw.btn_diagnostics.menu().actions()
    for action in actions:
        action.trigger()
    assert len(copied) == 1 and "自定义加速" in copied[0] and "private" not in copied[0]
    assert opened and export.exists()
    with ZipFile(export) as archive:
        assert archive.namelist() == ["诊断摘要.txt", "运行日志.txt"]
        events = archive.read("运行日志.txt").decode()
        assert "已运行=2小时" in events and "private" not in events and "姓名" not in events


def test_scrolling_form_does_not_move_footer(mw):
    mw.resize(667, 424)
    mw.tabs.setCurrentIndex(2)
    settle()
    position = mw.btn_check.mapTo(mw, QPoint())
    form = mw.tabs.widget(2).findChild(QtWidgets.QScrollArea)
    bar = form.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    settle()
    bar.setValue(mw.set_usage.mapTo(form.widget(), QPoint()).y())
    settle()
    fully_visible(mw.set_usage)
    fully_visible(mw.btn_check)
    assert mw.btn_check.mapTo(mw, QPoint()) == position
    bar.setValue(0)
    settle()
    fully_visible(mw.set_lang)


@pytest.mark.parametrize("page", [0, 1, 2, 0, 2, 1])
def test_common_hero_controls_stay_visible(mw, page):
    mw.resize(700, 720)
    mw.tabs.setCurrentIndex(page)
    settle()
    fully_visible(mw.search)
    fully_visible(mw.band_box)


def test_korean_option_removed(mw):
    """1.1.4 起不支持韩服：设置里没有韩语，也没有下载韩服识别数据的按钮。"""
    codes = [mw.set_lang.itemData(i) for i in range(mw.set_lang.count())]
    assert codes == ["zh_CN", "en_US", "ja_JP"] and not hasattr(mw, "btn_langpack")


def test_other_pages_keep_long_content_scrollable(mw):
    """出装页很长时在自己的滚动区里滚，不撑高整个窗口，切到设置页「检查更新」照样看得到。"""
    mw.resize(700, 526)
    mw.tabs.setCurrentIndex(0)
    mw.tab_hero.setText("<br>".join(["出装与加点"] * 100))
    settle()
    page = mw.tabs.widget(0)
    assert page.verticalScrollBar().maximum() > 0
    assert mw.centralWidget().verticalScrollBar().maximum() == 0
    mw.tabs.setCurrentIndex(2)
    settle()
    fully_visible(mw.btn_check)


@pytest.mark.parametrize("size", [(700, 720), (700, 526), (667, 424)])
def test_update_visible_with_real_hero_selected(mw, size):
    """选了英雄（格温，用内置的真实出装资料）后，设置页的「检查更新」不能被出装页撑到窗口外。"""
    mw.resize(*size)
    mw.engine.set_hero("887")
    mw.refresh()
    assert mw.tab_hero.text()  # 出装页确实有内容
    mw.tabs.setCurrentIndex(2)
    settle()
    assert mw.centralWidget().verticalScrollBar().value() == 0
    fully_visible(mw.btn_check)


def test_long_data_status_does_not_push_update_off_the_right_edge(mw):
    from lolhex.ui.data_status import data_status_html
    mw.resize(667, 424)
    mw.tabs.setCurrentIndex(2)
    mw.about_data.setText("统计数据：" + data_status_html({
        "dataset": True, "dataset_patch": "16.21", "patch": "16.22",
        "dataset_matches": 1090000, "dataset_snapshot": "2026-10-22T12:00:00+08:00",
        "event_fallback": True, "event_label": "活动模式", "error": "离线",
    }))
    settle()
    assert mw.centralWidget().horizontalScrollBar().maximum() == 0
    fully_visible(mw.btn_check)


def test_local_options_persist_and_clear_data(mw):
    from lolhex.config import Settings
    from lolhex.liveclient import LiveSnapshot

    e = mw.engine
    e._set(phase="ingame", hero_id="17")
    sample = LiveSnapshot("Teemo", 42, 301, 4, False, (3070,), "ARAM")
    e._publish_live(e._poll_context("ingame"), sample)
    assert e.snapshot()["owned_items"] == (3070,)
    assert mw.set_assist_mode.currentData() == "smart"
    mw.set_assist_mode.setCurrentIndex(mw.set_assist_mode.findData("manual"))
    assert Settings.load().overlay_assist_mode == "manual"
    assert not Settings.load().shop_auto_show and not Settings.load().death_auto_show
    for key in ("client_data_enabled", "match_data_enabled"):
        box = mw.local_options[key]
        assert box.isChecked()
        box.click()
        assert not getattr(Settings.load(), key)
    assert not mw.local_options["item_set_auto_import"].isEnabled()
    assert not e.snapshot()["owned_items"] and not e.snapshot()["live_connected"]


def test_onboarding_offer_and_search(mw, monkeypatch):
    monkeypatch.setattr(mw.engine, "_prefetch_hero", lambda hid: None)
    assert mw.welcome.isHidden()
    mw.engine.settings.seen_welcome = False
    mw.refresh()
    assert mw.welcome.isVisible() and mw.status.wordWrap()
    mw.search.setText("没有这位英雄xyz")
    mw._search_pick()
    assert mw.search_feedback.isVisible()
    mw.example.click()
    settle()
    assert mw.engine.snapshot()["hero_id"] == "17" and mw.welcome.isHidden()
    assert mw.build_widget.scroll is None
    mw.tabs.setCurrentIndex(1)
    mw._render_offer({"advice": "可选", "slots": [
        {"index": i, "name": "测试", "verdict": "ok"} for i in range(4)]}, True)
    settle()
    for i, card in enumerate(mw.offer_frames):
        assert mw.offer_grid.itemAtPosition(*divmod(i, 2)).widget() == card
        fully_visible(card)
    mw._render_offer(None, True)
    settle()
    assert mw.offer_frames[3].isHidden() and mw._offer_columns == 3
    assert [mw.offer_grid.itemAtPosition(0, i).widget() for i in range(3)] == mw.offer_frames[:3]
