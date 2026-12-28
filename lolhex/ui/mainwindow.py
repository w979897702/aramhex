"""主界面与系统托盘。

- 主窗口：数据状态、当前英雄（识别结果/候选/搜索手动选）、英雄评级与出装加点、当前三选一推荐、设置。
- 关闭主窗口只是隐藏到托盘；退出要在托盘菜单里点「退出」。
- 托盘：双击打开主界面；右键菜单。
"""

from __future__ import annotations

import logging
import os
import random
import threading
import webbrowser
from html import escape
from importlib import resources
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressBar, QScrollArea,
                               QPushButton, QSizePolicy, QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget)

from .. import DATA_HOMEPAGE, HOMEPAGE, __version__, cloud, cloudsettings, i18n, logupload, official, patch, recommend, update
from .. import diagnostics, update_signatures
from ..config import (OVERLAY_BGS, UPDATE_MIRROR_AUTO, UPDATE_MIRROR_PRESETS, is_portable,
                      normalize_update_mirror, resolve_update_mirrors)
from ..vision import window as win
from ..data.public import BANDS
from . import autostart, theme
from .badgepos import POSITIONS as BADGE_POSITIONS, BadgePosPreview
from .build_widget import BuildWidget
from . import match_notes
from .reference import HistoryPage, ReferencePage
from .data_status import data_status_html
from .herosearch import hero_completer

RARITY_CN = {"silver": "白银", "gold": "黄金", "prismatic": "棱彩"}
# 云控强制设置时提示用的名字
SETTING_NAMES = {"idle_ocr_guard": "空闲时减少识别开销", "overlay_on_demand": "对局中按需显示浮窗按钮", "overlay_pinned": "对局中一直显示浮窗按钮", "show_winrate": "显示胜率数字", "overlay": "显示游戏内浮窗", "overlay_corner": "浮窗位置",
                 "badge_position": "三选一标签", "speed": "识别频率",
                 "check_data_updates": "自动获取最新海克斯数据", "game_lang": "游戏语言", "data_band": "参考分数段"}
VERDICT_CN = {"best": ("首选", "#2e9d5b"), "ok": ("可选", "#3b7dd8"), "reroll": ("可考虑刷新", "#d0533f"),
              "unknown": ("未知", "#888"), "nodata": ("无数据", "#888")}
PHASE_CN = {None: "未检测到英雄联盟", "client": "客户端（选英雄界面会自动识别英雄）", "ingame": "对局中"}
VISION_CN = {"idle": "待机", "paused": "游戏不在前台，暂停", "scanning": "扫描中"}
SAVED_TEXT = "<span style='color:#2e9d5b'>已保存</span>"
DATA_SYNC_FAILED = "统计数据这次没连上，稍后会自动再试。"


def app_icon() -> QIcon:
    data = resources.files("lolhex.ui").joinpath("icon.png").read_bytes()
    pm = QPixmap()
    pm.loadFromData(data)
    return QIcon(pm)


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _set_checked_quietly(widget, on: bool) -> None:
    """改勾选状态但不触发 toggled（两处「开机自动启动」互相同步时用）。"""
    old = widget.blockSignals(True)
    widget.setChecked(on)
    widget.blockSignals(old)


def _progress_bar() -> QProgressBar:
    bar = QProgressBar()
    bar.setTextVisible(True)
    bar.setMaximumHeight(18)
    bar.hide()
    return bar


def show_progress(bar: QProgressBar, label: str, done: int | None = None, total: int | None = None) -> None:
    """进度条上写"<在做什么> 已下载 / 总共 MB"；不知道总量时只写文字。"""
    if total:
        bar.setRange(0, 1000)
        bar.setValue(int(1000 * min(done or 0, total) / total))
        bar.setFormat(f"{label} {(done or 0) / 1e6:.1f} / {total / 1e6:.1f} MB")
    else:
        bar.setRange(0, 1)
        bar.setValue(0)
        bar.setFormat(label)
    bar.show()


def _card(name: str = "card") -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    return f


def _page() -> QWidget:
    """透明底的容器页：底色由外面的窗口或标签页决定。"""
    w = QWidget()
    w.setObjectName("page")
    return w


def _card_layout(card: QFrame) -> QVBoxLayout:
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 9, 14, 9)
    lay.setSpacing(8)
    return lay


def hard_exit_later(seconds: float = 5.0, reason: str = "退出超时，强制结束以便更新") -> None:
    """更新要替换文件：正常退出卡住（后台线程、网络请求没结束）时，几秒后强制结束本进程。
    1.0.9 之前出现过：旧助手没退出，文件被占用，更新被还原。"""
    import threading

    def go():
        logging.getLogger(__name__).warning(reason)
        logging.shutdown()
        os._exit(0)
    t = threading.Timer(seconds, go)
    t.daemon = True
    t.start()


QUIT_TIMEOUT_S = 3.0


def quit_app(engine) -> None:
    """托盘「退出」和浮窗「退出」：停后台线程、结束事件循环；几秒内没退干净就强制结束进程。
    1.0.91 出现过：点了退出，后台线程都停了，界面事件循环却没结束，进程一直留着、文件删不掉。"""
    logging.getLogger(__name__).info("退出")
    app = QApplication.instance()
    if app is not None:
        app.setProperty("quitting", True)  # 主窗口的关闭不再改成缩到托盘
    engine.stop()
    hard_exit_later(QUIT_TIMEOUT_S, "退出超时，强制结束")
    QApplication.exit(0)


class UpdateWorker(QThread):
    """后台线程：mode=check 查有没有新版本（手动检查时并行同步统计数据，结果发 data_done）；
    mode=download 先试增量更新（只下变了的文件，官网优先），不行再从 GitHub 下完整安装包；
    下载失败时手动更新发 manual，静默下载只发 silent_failed。
    strict=True（手动检查）时连不上会发 failed，没有新版本发 uptodate。"""
    found = Signal(dict)
    uptodate = Signal()
    progress = Signal(int, int)
    ready = Signal(str)
    patched = Signal(object)
    phase = Signal(str)  # 当前在做什么（检查更新文件 / 比对本机文件 / 下载更新 / 下载安装包）
    failed = Signal(str)
    data_done = Signal(str)
    manual = Signal(str, dict)
    silent_failed = Signal(str)
    repair_needed = Signal()
    cloud = Signal(dict)

    def __init__(self, mode: str, info: dict | None = None, parent=None, strict: bool = False, data_sync=None,
                 silent: bool = False, mirror: str = ""):
        super().__init__(parent)
        self.mode, self.info, self.strict, self.data_sync = mode, info, strict, data_sync
        self.silent, self.mirror = silent, mirror
        # 版本线程可先于统计下载结束，优先用主窗口的信号接收迟到的同步结果。
        self.data_callback = getattr(parent, "manual_data_result", self.data_done).emit

    def _check_data(self):
        try:
            msg = self.data_sync()
        except Exception:
            logging.getLogger(__name__).warning("手动同步统计数据失败")
            msg = DATA_SYNC_FAILED
        try:
            self.data_callback(msg)
        except RuntimeError:
            pass  # 版本检查已结束并释放线程，数据状态仍由主界面刷新

    def _cannot_download(self, reason: str, *, release_only=False):
        if self.silent:
            self.silent_failed.emit(reason)
        else:
            # 验签失败后只允许访问发布页，不能把同一镜像再次作为手动下载入口。
            self.manual.emit(reason, {"release_only": True} if release_only else update.pan_links())

    def run(self):
        try:
            if self.mode == "check":
                self.cloud.emit(cloud.refresh())
                if self.data_sync:
                    threading.Thread(target=self._check_data, daemon=True, name="手动数据检查").start()
                info = update.check(__version__, strict=self.strict, mirror=self.mirror)
                if info:
                    self.found.emit(info)
                else:
                    self.uptodate.emit()
            else:
                log = logging.getLogger(__name__)
                try:
                    if not update.is_newer(self.info["version"], __version__):
                        self._cannot_download("当前版本已更新，已取消过期下载。")
                        return
                    prepared = patch.prepare(self.info["version"], self.progress.emit, phase=self.phase.emit,
                                             mirror=self.mirror)
                    self.patched.emit(prepared)
                    return
                except patch.PathTooLong as e:
                    # 完整安装包在这么深的目录里也装不了：直接说原因，不白下载安装包
                    log.info("安装目录太深：%s", e)
                    self._cannot_download(str(e))
                    return
                except patch.NotWritable as e:
                    log.info("软件所在的文件夹不能写入：%s", e)
                    self._cannot_download("软件所在的文件夹不能写入（比如装在 Program Files），这次需要手动下载安装。")
                    return
                except update_signatures.SignatureError as e:
                    log.warning("增量更新签名校验失败：%s", e)
                    self._cannot_download(f"增量更新签名校验失败，已停止更新。{e}", release_only=True)
                    return
                except patch.NeedFullInstall as e:
                    if isinstance(e, patch.IncompleteRollback):
                        self.repair_needed.emit()
                    log.info("要整包更新：%s", e)
                    reason = str(e) if isinstance(e, patch.IncompleteRollback) else "这次更新需要重新下载安装包。"
                except Exception as e:
                    log.warning("增量更新失败：%s", e)
                    self._cannot_download("更新文件下载失败。")
                    return
                if not self.info.get("url") or is_portable():
                    self._cannot_download(reason)
                    return
                self.phase.emit("从 GitHub 下载安装包…")
                try:
                    self.ready.emit(str(update.download(self.info, self.progress.emit, mirror=self.mirror,
                                                        slow_bps=50000 if self.silent else update.SLOW_BPS)))
                except update_signatures.SignatureError as e:
                    log.warning("安装包签名校验失败：%s", e)
                    self._cannot_download(f"安装包签名校验失败，已停止更新。{e}", release_only=True)
                except update.SlowDownload as e:
                    log.info("GitHub %s", e)
                    self._cannot_download("从 GitHub 下载太慢。")
                except Exception as e:
                    log.warning("从 GitHub 下载安装包失败：%s", e)
                    self._cannot_download("从 GitHub 下载安装包失败。")
        except Exception as e:  # 更新失败不能影响助手本身
            (self.silent_failed if self.silent else self.failed).emit(str(e))


BAND_CHOICES = [("", "全体")] + [(c, BANDS[c]) for c in BANDS]


def about_html() -> str:
    links = [f"<a href='{cloud.site()}'>官网</a>"] if official.available() else []
    links += [f"<a href='{HOMEPAGE}'>GitHub</a>", f"<a href='{DATA_HOMEPAGE}'>统计数据</a>"]
    for c in cloud.community():  # 云控：QQ 群、B 站、赞助……
        label = escape(c["name"] + (" " + c["text"] if c.get("text") else ""))
        links.append(f"<a href='{escape(c['url'])}'>{label}</a>" if c.get("url") else label)
    return (f"<b>AramHex 海克斯大乱斗助手</b> {__version__}{'（便携版）' if is_portable() else ''}<br>" + " · ".join(links))


class MainWindow(QMainWindow):
    manual_data_result = Signal(str)
    item_sets_done = Signal(str, bool, str)

    def __init__(self, engine, overlay):
        super().__init__()
        self.engine = engine
        self.manual_data_result.connect(self._manual_data_result)
        self.overlay = overlay
        self._names: dict[str, str] = {}
        self._cand_ids: list = []
        self._panel_hero = None
        self._hint_shown = False
        self._compact = False
        self.setObjectName("main")  # 样式表（theme.py）只认它里面的控件，不影响浮窗
        self.setWindowTitle(f"海克斯大乱斗助手 v{__version__}")
        self.setWindowIcon(app_icon())
        self.resize(700, 820)
        self.setMinimumSize(360, 260)

        root = _page()
        lay = QVBoxLayout(root)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # 顶部状态
        head = QHBoxLayout()
        logo = self._logo = QLabel()
        logo.setPixmap(app_icon().pixmap(40, 40))
        title = QLabel("<b style='font-size:17px'>海克斯大乱斗助手</b> "
                       f"<span style='font-size:13px;color:#555'>{__version__}</span>")
        head.addWidget(logo)
        head.addWidget(title, 1)
        self.btn_comm = QPushButton()  # 云控里标了 primary 的社区入口（比如 QQ 群），没有就不显示
        self.btn_comm.clicked.connect(self._open_primary)
        self.btn_comm.hide()
        head.addWidget(self.btn_comm)
        self.btn_dash = QPushButton("帮助")
        self.btn_dash.clicked.connect(lambda: webbrowser.open(cloud.help_page()))
        head.addWidget(self.btn_dash)
        self._show_primary()
        lay.addLayout(head)
        self.repair_notice = QLabel("上次更新未完整还原，已保留备份。请用完整安装包修复，便携版请解压到新目录。")
        self.repair_notice.setWordWrap(True)
        self.repair_notice.setStyleSheet("color:#a43822;background:#fff1e7;padding:6px")
        self.repair_notice.setVisible(patch.needs_repair())
        lay.addWidget(self.repair_notice)

        # 有新版本时才显示
        self.update_bar = _card("notice")
        ubv = _card_layout(self.update_bar)
        ub = QHBoxLayout()
        ubv.addLayout(ub)
        self.update_text = QLabel()
        self.update_text.setWordWrap(True)
        self.btn_update = theme.mark(QPushButton("立即更新"), primary=True)
        self.btn_update.clicked.connect(self._start_update)
        ub.addWidget(self.update_text, 1)
        ub.addWidget(self.btn_update)
        self.update_progress = _progress_bar()  # 更新时显示：在做什么、下了多少
        ubv.addWidget(self.update_progress)
        self.update_bar.hide()
        lay.addWidget(self.update_bar)
        self._update_info = None
        self._staged_update: dict | None = None
        self._silent_failed_version: str | None = None
        QApplication.instance().aboutToQuit.connect(self._discard_staged_update)
        self._worker = None
        # 助手常驻托盘，可能好几天不重启：平时也定时查更新
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self.check_update)
        self._update_timer.start(self._check_interval_ms())
        # 提示和弹窗都不在对局中出现（会抢游戏的焦点）：对局中先攒着，回到游戏外再出
        self._deferred_cloud: dict | None = None
        self._popup_open = False  # 有提醒类弹窗开着（不叠第二个）
        self._deferred_toast: str | None = None
        self._shown_note = None
        self._asked_offers: set = set()
        self._notify_timer = QTimer(self)
        self._notify_timer.timeout.connect(self._notify_tick)
        self._notify_timer.start(3000)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setTextFormat(Qt.RichText)
        self.status.linkActivated.connect(self._show_health)
        sc = _card()
        scl = _card_layout(sc)
        scl.addWidget(self.status)
        self.data_progress = _progress_bar()  # 下载统计数据时显示
        scl.addWidget(self.data_progress)
        lay.addWidget(sc)

        # 英雄
        hc = _card()
        hl = _card_layout(hc)
        self.hero_label = QLabel()
        self.hero_label.setTextFormat(Qt.RichText)
        self.hero_label.setWordWrap(True)
        hl.addWidget(self.hero_label)
        self.cs_label = QLabel()  # 选人界面：待选栏按胜率排序的汇总
        self.cs_label.setTextFormat(Qt.RichText)
        self.cs_label.setWordWrap(True)
        self.cs_label.linkActivated.connect(self._preview_link)
        self.cs_label.hide()
        hl.addWidget(self.cs_label)
        self.cands = QHBoxLayout()
        hl.addLayout(self.cands)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索英雄")
        self.search.returnPressed.connect(self._search_pick)
        btn_clear = self.restore_hero = QPushButton("恢复自动")
        self.search_feedback = QLabel("未找到英雄")
        self.search_feedback.setStyleSheet("color:#ae5416")
        self.search_feedback.hide()
        self.search.textChanged.connect(self.search_feedback.hide)
        btn_clear.clicked.connect(lambda: self.engine.set_hero(None))
        row.addWidget(self.search, 1)
        row.addWidget(self.search_feedback)
        row.addWidget(btn_clear)
        # 分段和搜索放一行：设置页要在默认窗口里一屏放下
        row.addSpacing(8)
        row.addWidget(QLabel("分段"))
        self.band_box = QComboBox()
        for code, label in BAND_CHOICES:
            self.band_box.addItem(label, code)
        self.band_box.setCurrentIndex(max(0, self.band_box.findData(engine.settings.data_band or "")))
        self.band_box.currentIndexChanged.connect(lambda i: self.engine.set_band(self.band_box.itemData(i) or None))
        row.addWidget(self.band_box)
        hl.addLayout(row)
        lay.addWidget(hc)

        # 标签页
        self.tabs = QTabWidget()
        self.tab_hero = QLabel()
        self.tab_hero.setTextFormat(Qt.RichText)
        self.tab_hero.setWordWrap(True)
        self.tab_hero.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.tab_hero.setTextInteractionFlags(Qt.TextSelectableByMouse)
        w1 = _page()
        l1 = QVBoxLayout(w1)
        l1.setContentsMargins(14, 12, 14, 12)
        self.welcome = _card("footer")
        guide = _card_layout(self.welcome)
        guide.addWidget(QLabel("<b>第一次使用</b>"))
        for step in ("① 游戏画面设为无边框或窗口模式，方便识别海克斯。",
                     "② 选人时查看流派，助手会将配装导入游戏商店。",
                     "③ 鼠标移到屏幕角落，点击浮窗按钮展开或收起详情。按 P 在商店选同名方案购买。"):
            line = QLabel(step)
            line.setWordWrap(True)
            guide.addWidget(line)
        self.example = QPushButton("预览示例 · 提莫")
        self.example.clicked.connect(lambda: self._preview_link("preview:17"))
        actions = QHBoxLayout()
        actions.addWidget(self.example)
        actions.addStretch()
        self.dismiss_welcome = QPushButton("知道了")
        self.dismiss_welcome.clicked.connect(self._dismiss_welcome)
        actions.addWidget(self.dismiss_welcome)
        guide.addLayout(actions)
        l1.addWidget(self.welcome)
        self._item_sets_busy = False
        self._item_sets_seen = None
        self.item_sets_done.connect(self._item_sets_finished)
        self.btn_import_item_sets = QPushButton("导入商店配装")
        self.btn_import_item_sets.setEnabled(False)
        self.btn_import_item_sets.setToolTip("导入当前英雄的全部流派和特殊玩法，最多 6 套。仅替换助手配装。")
        self.btn_import_item_sets.clicked.connect(self._import_item_sets)
        self.item_set_status = theme.mark(QLabel(), muted=True)
        self.item_set_status.setWordWrap(True)
        self.item_set_status.setTextFormat(Qt.PlainText)
        item_row = QHBoxLayout()
        item_row.addWidget(self.btn_import_item_sets)
        item_row.addWidget(self.item_set_status, 1)
        l1.addLayout(item_row)
        self.build_widget = BuildWidget(engine)
        l1.addWidget(self.build_widget, 0, Qt.AlignTop)
        self.match_notes = QLabel()
        self.match_notes.setWordWrap(True)
        self.match_notes.setTextFormat(Qt.RichText)
        self.match_notes.linkActivated.connect(self._match_link)
        self.match_notes.hide()
        l1.addWidget(self.match_notes)
        self.counter_guide = QPushButton("针对装速查")
        self.counter_guide.setCheckable(True)
        self.counter_help = QLabel("对方回复多可看重伤（鬼书、荆棘之甲），偏法术可看魔抗，偏物理可看护甲。"
                                   "高血量可看百分比伤害，高抗性可看对应穿透。定位与装备仅供参考。")
        self.counter_help.setWordWrap(True)
        self.counter_help.hide()
        self.counter_guide.toggled.connect(self.counter_help.setVisible)
        l1.addWidget(self.counter_guide, 0, Qt.AlignLeft)
        l1.addWidget(self.counter_help)
        l1.addWidget(self.tab_hero)
        l1.addStretch(1)
        # 出装、加点很长：放进滚动区，不然标签页按最高的一页定高度，选了英雄后设置页的「检查更新」被挤出窗口
        w1_scroll = QScrollArea()
        w1_scroll.setWidget(w1)
        w1_scroll.setWidgetResizable(True)
        w1_scroll.setFrameShape(QFrame.NoFrame)
        w1_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.tabs.addTab(w1_scroll, "出装与加点")

        w2 = _page()
        l2 = QVBoxLayout(w2)
        l2.setContentsMargins(14, 12, 14, 12)
        l2.setSpacing(10)
        self.offer_advice = QLabel("未在选海克斯")
        self.offer_advice.setWordWrap(True)
        self.augment_record = QLabel()
        self.augment_record.setWordWrap(True)
        self.augment_record.setTextFormat(Qt.RichText)
        self.augment_record.linkActivated.connect(self._match_link)
        self.augment_record.hide()
        l2.addWidget(self.augment_record)
        l2.addWidget(self.offer_advice)
        grid = self.offer_grid = QGridLayout()
        self._offer_columns = 3
        self.offer_cards, self.offer_frames = [], []
        for i in range(4):  # 第 4 格只在四选一时显示
            lab = QLabel()
            lab.setTextFormat(Qt.RichText)
            lab.setWordWrap(True)
            lab.setAlignment(Qt.AlignTop)
            lab.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            fr = _card()
            _card_layout(fr).addWidget(lab)
            grid.addWidget(fr, i // 3, i % 3)
            fr.setVisible(i < 3)
            self.offer_cards.append(lab)
            self.offer_frames.append(fr)
        l2.addLayout(grid)
        btns = QHBoxLayout()
        b1 = QPushButton("重新识别")
        b1.clicked.connect(self.engine.rescan)
        b2 = QPushButton("重新校准卡片位置")
        b2.clicked.connect(self._recalibrate)
        btns.addWidget(b1)
        btns.addWidget(b2)
        btns.addStretch(1)
        l2.addLayout(btns)
        l2.addStretch(1)
        offers = QScrollArea()
        offers.setFrameShape(QFrame.NoFrame)
        offers.setWidgetResizable(True)
        offers.setWidget(w2)
        offers.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.tabs.addTab(offers, "海克斯选择")

        self.tabs.addTab(self._settings_tab(), "设置")
        self.reference = ReferencePage(engine.store)
        self.history_page = HistoryPage(engine)
        self.tabs.addTab(self.reference, "梯度与图鉴")
        self.tabs.addTab(self.history_page, "我的对局")
        self.reference.hero_clicked.connect(self._open_build)
        self.tabs.currentChanged.connect(self._refresh_page)
        self.band_box.currentIndexChanged.connect(self._refresh_page)
        lay.addWidget(self.tabs, 1)
        # 小屏或高缩放时保留完整内容，允许滚动，不让底部操作落到屏幕外。
        root.setMinimumWidth(640)
        viewport = QScrollArea()
        viewport.setWidgetResizable(True)
        viewport.setFrameShape(QScrollArea.NoFrame)
        viewport.setWidget(root)
        self.setCentralWidget(viewport)
        for combo in self.findChildren(QComboBox):
            combo.installEventFilter(self)
        self._root_layout, self._card_layouts = lay, [scl, hl, ubv]

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    # ---------- 设置 ----------

    def _dismiss_welcome(self):
        self.engine.settings.seen_welcome = True
        self.welcome.hide()
        self._write_settings()

    def _settings_tab(self) -> QWidget:
        """设置页：一屏放下，不用滚动；改了马上生效，没有「保存」按钮。"""
        s = self.engine.settings
        w = _page()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(14, 6, 14, 6)
        outer.setSpacing(4)
        g = QGridLayout()
        g.setVerticalSpacing(3)
        g.setHorizontalSpacing(10)
        g.setColumnStretch(1, 1)
        outer.addLayout(g)

        def label(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            return lab

        # 外服：游戏客户端的语言
        self.set_lang = QComboBox()
        for code, name in i18n.LANGS:
            self.set_lang.addItem(name, code)
        self.set_lang.setCurrentIndex(max(0, self.set_lang.findData(i18n.normalize_lang(s.game_lang))))
        self.set_lang.setToolTip("国服选简体中文；外服按游戏客户端的语言选")
        self.set_corner = QComboBox()
        self.set_corner.addItems(["右上角", "左上角"])
        self.set_corner.setCurrentIndex(0 if s.overlay_corner == "top-right" else 1)
        self.set_corner.setToolTip("对局中收起详情后按钮隐藏，鼠标移到原位置附近再出现，点击可展开。\n"
                                   "选英雄、三选一推荐标签和未识别英雄的提示照常显示。")
        self.set_bg = QComboBox()
        for code, title in OVERLAY_BGS:
            self.set_bg.addItem("背景 · " + title, code)
        self.set_bg.setCurrentIndex(max(0, self.set_bg.findData(s.overlay_bg)))
        self.set_bg.currentIndexChanged.connect(lambda: self._bg_picked(self.set_bg.currentData()))
        panel = getattr(self.overlay, "panel", None)
        if hasattr(panel, "bg_picked"):
            panel.bg_picked.connect(self._bg_picked)
        # 鼠标入口在没有设置组合键时始终可用。
        self.corner_hint = QLabel(self.CORNER_HINT)
        self.corner_hint.setWordWrap(True)
        theme.mark(self.corner_hint, muted=True)
        # 1.3.1：对局中一直显示浮窗按钮（GitHub issue #12）。云控 features.overlay_pin_option=false 时不显示、不生效
        self.set_pinned = QCheckBox("对局中一直显示浮窗按钮")
        self.set_pinned.setChecked(s.overlay_pinned is True)
        self.set_pinned.setToolTip("默认收起详情后按钮隐藏，鼠标移过去浮现。\n"
                                   "打开后按钮一直留在游戏画面上；部分电脑可能因此锁帧、掉帧。")
        self.set_pinned.toggled.connect(self._pinned_edited)
        self.set_hotkey = QKeySequenceEdit(QKeySequence(s.overlay_hotkey))
        self.set_hotkey.setMaximumSequenceLength(1)
        self.set_hotkey.setClearButtonEnabled(True)
        edit = self.set_hotkey.findChild(QLineEdit)
        if edit is not None:  # Qt 默认的占位字是英文「Press shortcut」
            edit.setPlaceholderText("点这里按下快捷键")
        self.set_hotkey.setToolTip("点击后按下组合键，包含 Ctrl 或 Alt，可再加 Shift；支持字母、数字、F1～F11。\n"
                                   "默认不绑定：点击浮窗或把鼠标移到按钮位置也能看详情；海克斯推荐自动出现，选完自动收起。\n"
                                   "只在游戏或选英雄在前台时启用。建议避开 F 键和游戏、聊天、录屏软件已用的键位。")
        hotkey_row = QHBoxLayout()
        hotkey_row.addWidget(self.set_hotkey, 1)
        clear_hotkey = QPushButton("清空")
        clear_hotkey.setToolTip("清空自定义组合键，仍可点击浮窗查看详情。")
        clear_hotkey.clicked.connect(self.set_hotkey.clear)
        hotkey_row.addWidget(clear_hotkey)
        hotkey_service = getattr(self.overlay, "hotkey", None)
        self.hotkey_status = QLabel(hotkey_service.status if hotkey_service else "游戏或选英雄在前台时启用。")
        self.hotkey_status.setWordWrap(True)
        theme.mark(self.hotkey_status, muted=True)
        if hotkey_service:
            hotkey_service.status_changed.connect(self.hotkey_status.setText)
        # 仅在自定义模式展示录入框与注册状态。
        self.hotkey_box = QWidget()
        hotkey_lay = QVBoxLayout(self.hotkey_box)
        hotkey_lay.setContentsMargins(0, 0, 0, 0)
        hotkey_lay.addLayout(hotkey_row)
        # 三选一标签放卡片上方还是下方，右边的示意图跟着选项变
        self.set_badge = QComboBox()
        for code, name in BADGE_POSITIONS:
            self.set_badge.addItem(name, code)
        self.set_badge.setCurrentIndex(max(0, self.set_badge.findData(s.badge_position)))
        self.badge_preview = BadgePosPreview(s.badge_position)
        self.set_badge.currentIndexChanged.connect(
            lambda i: self.badge_preview.set_position(self.set_badge.itemData(i)))
        self.set_auto = QCheckBox("开机自动启动")
        self.set_auto.setChecked(autostart.is_enabled())
        self.set_data = QCheckBox("自动获取最新海克斯数据（建议开启）")
        self.set_data.setChecked(s.check_data_updates)
        self.set_usage = QCheckBox("帮助改善软件（匿名）")
        self.set_usage.setChecked(s.send_usage)
        self.set_usage.setToolTip("开着时：联网时带一个随机编号（和账号、硬件无关），用来统计有多少人在用；\n"
                                  "排查问题时开发者可能请这台电脑上传运行日志，上传前去掉游戏账号名和电脑用户名。\n"
                                  "关掉就都不发。")

        w.setObjectName("preferences")
        for index, title in ((1, "浮窗显示"), (7, "本机联动"), (12, "数据更新")):
            section = label(title)
            section.setObjectName("section")
            g.addWidget(section, index, 0)
        g.addWidget(label("游戏语言"), 0, 0)
        g.addWidget(self.set_lang, 0, 1)
        g.addWidget(self.set_auto, 0, 2)
        appearance = QHBoxLayout()
        appearance.addWidget(self.set_corner, 1)
        appearance.addWidget(self.set_bg, 1)
        g.addLayout(appearance, 1, 1)
        self.reset_position = QPushButton("重置位置")
        self.reset_position.clicked.connect(self._reset_position)
        g.addWidget(self.reset_position, 1, 2)
        g.addWidget(self.set_pinned, 2, 1)
        g.addWidget(self.corner_hint, 3, 1)
        self.hotkey_mode = QComboBox()
        for title, mode in (("关闭", "off"), ("自定义组合键", "custom")):
            self.hotkey_mode.addItem(title, mode)
        self.hotkey_mode.setCurrentIndex(max(0, self.hotkey_mode.findData(s.overlay_hotkey_mode)))
        self.hotkey_mode.currentIndexChanged.connect(self._mode_changed)
        g.addWidget(label("详情快捷键"), 4, 0)
        g.addWidget(self.hotkey_mode, 4, 1)
        self.hotkey_label = label("组合键")
        g.addWidget(self.hotkey_label, 5, 0)
        hotkey_details = QVBoxLayout()
        hotkey_details.setSpacing(2)
        hotkey_details.addWidget(self.hotkey_box)
        hotkey_details.addWidget(self.hotkey_status)
        g.addLayout(hotkey_details, 5, 1)
        self._show_hotkey_row()
        # 示意图和本机读取选项并排，腾出独立的更新区域。
        g.addWidget(label("三选一标签"), 6, 0)
        g.addWidget(self.set_badge, 6, 1)
        g.addWidget(self.badge_preview, 2, 2, 7, 1, Qt.AlignCenter)
        g.addWidget(self.set_data, 12, 1)
        g.addWidget(self.set_usage, 12, 2)

        self.local_options = {}
        for key, title in (
                ("match_data_enabled", "读取局内装备、金币和阵亡状态（本机 2999）"),
                ("client_data_enabled", "读取选人英雄和备选池（本机 LCU）"),
                ("item_set_auto_import", "选人时自动导入商店配装（分流派）")):
            option = QCheckBox(title)
            option.setChecked(getattr(s, key))
            option.toggled.connect(lambda value, field=key: self._set_local_option(field, value))
            self.local_options[key] = option
        g.addWidget(self.local_options["match_data_enabled"], 7, 1)
        g.addWidget(self.local_options["client_data_enabled"], 8, 1)
        self.local_options["item_set_auto_import"].setEnabled(s.client_data_enabled)
        self.btn_clear_item_sets = QPushButton("清除助手配装")
        self.btn_clear_item_sets.setToolTip("只清除 AramHex 配装，本轮选人不再自动导入。关闭读取后仍可手动清除。")
        self.btn_clear_item_sets.clicked.connect(self._clear_item_sets)
        imports = QHBoxLayout()
        imports.addWidget(self.local_options["item_set_auto_import"], 1)
        imports.addWidget(self.btn_clear_item_sets)
        g.addLayout(imports, 10, 1, 1, 2)
        self.set_assist_mode = QComboBox()
        for title, mode in (("智能协同（推荐）", "smart"), ("始终辅助", "always"), ("仅手动", "manual")):
            self.set_assist_mode.addItem(title, mode)
        self.set_assist_mode.setCurrentIndex(self.set_assist_mode.findData(s.overlay_assist_mode))
        self.set_assist_mode.setToolTip("智能协同：配装已导入时简短提示，未覆盖时自动展开。\n"
                                        "始终辅助：选卡后、开商店和阵亡时展开。仅手动：点击浮窗或使用快捷键。")
        if s.overlay_assist_mode == "smart" and not (s.shop_auto_show and s.death_auto_show):
            legacy = "开商店" if not s.shop_auto_show else "阵亡"
            self.set_assist_mode.setItemText(0, f"智能协同（{legacy}不自动展开）")
        self.set_assist_mode.currentIndexChanged.connect(self._assist_changed)
        self.set_assist_mode.activated.connect(self._assist_changed)
        g.addWidget(label("局内浮窗模式"), 11, 0)
        g.addWidget(self.set_assist_mode, 11, 1, 1, 2)

        self.set_auto_update = QCheckBox("后台自动下载新版本（回大厅提示重启）")
        self.set_auto_update.setChecked(s.auto_update)
        self.set_auto_update.toggled.connect(self._update_settings_edited)
        g.addWidget(self.set_auto_update, 14, 1, 1, 2)
        self.set_update_mirror = QComboBox()
        self.set_update_mirror.addItem("自动（国内加速，推荐）", UPDATE_MIRROR_AUTO)
        for number, (host, url) in enumerate(UPDATE_MIRROR_PRESETS, 1):
            self.set_update_mirror.addItem(f"线路 {number}（{host}）", url)
        self.set_update_mirror.addItem("直连 GitHub（海外/代理）", "")
        self.set_update_mirror.addItem("自定义加速地址…", "custom")
        self.set_update_mirror.setToolTip("自动模式使用第三方加速线路，下载失败后直连 GitHub。\n"
                                          "程序更新清单和校验和优先直连 GitHub。第三方加速线路提供的清单和校验和须通过签名验证，缺签或签名错误会自动拒绝。\n"
                                          "如不信任这些线路，请选择直连 GitHub。")
        selected = self.set_update_mirror.findData(s.update_mirror)
        custom = selected < 0
        self.set_update_mirror.setCurrentIndex(self.set_update_mirror.findData("custom") if custom else selected)
        self.set_update_mirror_custom = QLineEdit(s.update_mirror if custom else "")
        self.set_update_mirror_custom.setPlaceholderText("https://example.com/")
        self.set_update_mirror_custom.setToolTip("仅填写可信 HTTPS 加速前缀。地址无效时保留原设置。")
        self.set_update_mirror_custom.setVisible(custom)
        self.set_update_mirror.currentIndexChanged.connect(self._update_settings_edited)
        self.set_update_mirror_custom.editingFinished.connect(self._update_settings_edited)
        mirror_row = QHBoxLayout()
        mirror_row.addWidget(self.set_update_mirror)
        mirror_row.addWidget(self.set_update_mirror_custom, 1)
        self.mirror_error = QLabel("请输入有效 HTTPS 地址")
        self.mirror_error.setStyleSheet("color:#b42318")
        self.mirror_error.hide()
        g.addWidget(label("更新加速"), 15, 0)
        g.addLayout(mirror_row, 15, 1, 1, 2)
        g.addWidget(self.mirror_error, 16, 1, 1, 2, Qt.AlignRight)

        # 改了就生效、马上写进设置文件
        for combo in (self.set_lang, self.set_corner, self.set_badge):
            combo.currentIndexChanged.connect(self._settings_edited)
        for box in (self.set_data, self.set_usage):
            box.toggled.connect(self._settings_edited)
        self.set_auto.toggled.connect(self._autostart_edited)
        self.set_hotkey.keySequenceChanged.connect(self._hotkey_edited)

        outer.addStretch(1)
        # 版本和检查更新固定在页底，设置项较多时只滚动上面的表单。
        card = _card("footer")
        about_row = QHBoxLayout(card)
        about_row.setContentsMargins(14, 6, 14, 6)
        cv = QVBoxLayout()
        cv.setSpacing(5)
        about_row.addLayout(cv, 1)
        about = QLabel(about_html())
        about.setTextFormat(Qt.RichText)
        about.setWordWrap(True)
        about.setOpenExternalLinks(True)
        self.about_label = about
        cv.addWidget(about)
        self.about_note = theme.mark(QLabel("非官方工具，与腾讯、Riot Games 无关。"), muted=True)
        cv.addWidget(self.about_note)
        self.about_data = QLabel()
        theme.mark(self.about_data, muted=True)
        self.about_data.setWordWrap(True)
        cv.addWidget(self.about_data)
        self.btn_check = QPushButton("检查更新")
        self.btn_check.setMinimumWidth(120)
        self.btn_check.setMinimumHeight(32)
        self.btn_check.clicked.connect(lambda: self.check_update(manual=True))
        # 没有「保存」按钮：改完在检查更新下面短暂显示绿色「已保存」，平时空着。
        # 本机诊断、检查更新和保存反馈共用右侧窄栏。
        self.save_hint = QLabel()
        self.save_hint.setAlignment(Qt.AlignCenter)
        self.save_hint.setMinimumHeight(self.save_hint.fontMetrics().height())  # 空着也占一行：出现、消失时按钮不跳
        self._saved_timer = QTimer(self)
        self._saved_timer.setSingleShot(True)
        self._saved_timer.timeout.connect(self.save_hint.clear)
        side = QVBoxLayout()
        side.setSpacing(2)
        side.addStretch(1)
        self.btn_diagnostics = QPushButton("本机诊断")
        menu = QMenu(self.btn_diagnostics)
        menu.addAction("查看健康状态", self._show_health)
        menu.addAction("复制诊断摘要", self._copy_diagnostics)
        menu.addAction("导出脱敏诊断包…", self._export_diagnostics)
        menu.addAction("打开日志目录", self._open_logs)
        self.btn_diagnostics.setMenu(menu)
        side.addWidget(self.btn_diagnostics)
        side.addWidget(self.btn_check)
        side.addWidget(self.save_hint)
        side.addStretch(1)
        about_row.addLayout(side)
        # 设置项越来越多：放进可滚动区域，窗口矮的时候不会被压扁
        scroll = QScrollArea()
        scroll.setWidget(w)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        # 表单的建议高度不能撑大整页，否则外层滚动区仍会把页底按钮推到屏幕外。
        scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        tab = _page()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setContentsMargins(1, 1, 1, 10)
        tab_layout.setSpacing(4)
        tab_layout.addWidget(scroll, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(14, 0, 14, 0)
        foot.addWidget(card)
        tab_layout.addLayout(foot)
        return tab

    def _retire_when_done(self, attr: str, worker) -> None:
        """更新线程跑完就删掉：父对象是主窗口，不删的话每查一次留一个 QThread（助手常驻托盘好几天）。"""
        def done():
            if getattr(self, attr) is worker:
                setattr(self, attr, None)
            worker.deleteLater()
        worker.finished.connect(done)

    # ---------- 云控 ----------

    def _show_primary(self):
        p = cloud.primary_link()
        if p:
            self.btn_comm.setText(p["name"])
            self.btn_comm.setToolTip(p.get("text") or "")
        self.btn_comm.setVisible(bool(p))

    def _open_primary(self):
        p = cloud.primary_link()
        if p:
            webbrowser.open(p["url"])

    def _in_game(self) -> bool:
        return self.engine.snapshot().get("phase") == "ingame"

    def _busy(self) -> bool:
        """对局中或正在选英雄：这时不弹窗（会抢游戏或客户端的焦点）。"""
        snap = self.engine.snapshot()
        return snap.get("phase") == "ingame" or bool(snap.get("champ_select") or snap.get("launching"))

    def _modal_open(self) -> bool:
        """有弹窗开着（提醒类，或设置已保存、检查更新这类别的对话框）：不再叠一个。"""
        return self._popup_open or QApplication.activeModalWidget() is not None

    def _toast(self, text: str) -> None:
        tray = getattr(self, "tray", None)
        if tray:
            tray.showMessage("海克斯大乱斗助手", text, app_icon(), 6000)

    def _notify_tick(self):
        """游戏外才出：攒下的公告/新版本提示、数据已更新的提示、关了自动更新时的「是否更新」。
        弹窗还要避开选英雄；已经有弹窗开着时不再叠一个（计时器在弹窗打开期间也会跑）。"""
        snap = self.engine.snapshot()
        if snap.get("phase") == "ingame" or self._modal_open():
            return
        busy = bool(snap.get("champ_select") or snap.get("launching"))
        staged = getattr(self, "_staged_update", None)
        if staged and not staged["prompted"] and not busy:
            self._prompt_staged_update(checked=True)
            return
        if self._deferred_cloud is not None and not busy:
            cfg, self._deferred_cloud = self._deferred_cloud, None
            # 云控配置已生效，延迟的仅是弹窗，不重复读取快照和应用设置。
            self._popup_open = True
            try:
                self._cloud_popups(cfg)
            finally:
                self._popup_open = False
        dd = snap.get("data") or {}
        if self._deferred_toast and self._deferred_toast.startswith(DATA_SYNC_FAILED):
            self._clear_stale_data_failure(dd)
        if self._deferred_toast:
            text, self._deferred_toast = self._deferred_toast, None
            self._toast(text)
        note = dd.get("data_note")
        if note and note.get("id") != self._shown_note:
            self._shown_note = note["id"]
            logging.getLogger(__name__).info("右下角提示：%s", note["text"])
            self._toast(note["text"])
        offer = dd.get("data_offer")
        if offer and offer.get("id") not in self._asked_offers and not busy and not self._modal_open():
            self._asked_offers.add(offer["id"])  # 每份新数据只问一次；点了「稍后」下次启动再问
            self._popup_open = True
            try:
                ask = QMessageBox.question(self, "统计数据", f"检测到新数据（{offer['text']}），现在更新吗？")
            finally:
                self._popup_open = False
            if ask == QMessageBox.Yes:
                st = self.engine.store
                threading.Thread(target=lambda: st.sync_data(force=True, manual=True), daemon=True).start()

    @staticmethod
    def _check_interval_ms() -> int:
        """定时检查的间隔：云控 update.check_minutes，每台电脑随机错开 ±10%，免得同一时刻一起请求。"""
        return int(cloud.check_minutes() * 60_000 * random.uniform(0.9, 1.1))

    def _upload_logs(self, cfg: dict) -> None:
        try:
            logupload.maybe_upload(self.engine.settings, cfg)
        except Exception:
            logging.getLogger(__name__).exception("上传日志出错")

    def _apply_cloud_settings(self, cfg: dict) -> None:
        """云控设置（cloudsettings.py）：改了值的马上生效，设置页跟着变；强制的原因每条规则提示一次。"""
        s = self.engine.settings
        res = cloudsettings.apply(s, cfg, __version__)
        changed = set(res["changed"])
        if changed:
            s.save()
            if "data_band" in changed:
                self.engine.set_band(s.data_band or None, by_user=False)
            if "game_lang" in changed:
                self.engine.set_game_lang(s.game_lang)
            if "check_data_updates" in changed and hasattr(self.engine.store, "check_updates"):
                self.engine.store.check_updates = s.check_data_updates
                self.engine.sync_playstyles()
            if "overlay_bg" in changed and hasattr(self, "overlay"):
                self.overlay.apply_bg()
            if changed & {"overlay", "overlay_corner"} and hasattr(self, "overlay"):
                self.overlay.set_visible(s.overlay)
                self.overlay.panel.corner = s.overlay_corner
            self._sync_settings_form()
        seen = s.extra.get("seen_force") if isinstance(s.extra.get("seen_force"), list) else []
        for rid, reason in res["reasons"]:
            if rid not in seen:
                seen.append(rid)
                s.extra["seen_force"] = seen[-20:]
                s.save()
                if self._busy():  # 1.1.8：对局中、选英雄时先攒着，回到游戏外再提示（1.1.7 会在对局里弹）
                    logging.getLogger(__name__).info("对局中或选英雄中，云控设置提示推迟到打完")
                    self._deferred_toast = reason
                else:
                    self._toast(reason)

    def _sync_settings_form(self) -> None:
        """设置页的控件按当前设置重新显示（云控改了值以后），不触发各自的处理函数。"""
        s = self.engine.settings
        if not hasattr(self, "set_data"):
            return
        pairs = [(self.set_data, lambda w: w.setChecked(s.check_data_updates)),
                 (self.set_bg, lambda w: w.setCurrentIndex(max(0, w.findData(s.overlay_bg)))),
                 (self.set_corner, lambda w: w.setCurrentIndex(0 if s.overlay_corner == "top-right" else 1)),
                 (self.set_badge, lambda w: w.setCurrentIndex(max(0, w.findData(s.badge_position)))),
                 (self.set_lang, lambda w: w.setCurrentIndex(max(0, w.findData(s.game_lang)))),
                 (self.set_pinned, lambda w: w.setChecked(s.overlay_pinned is True)),
                 (self.band_box, lambda w: w.setCurrentIndex(max(0, w.findData(s.data_band or ""))))]
        for w, fn in pairs:
            old = w.blockSignals(True)
            try:
                fn(w)
            finally:
                w.blockSignals(old)
        self.badge_preview.set_position(s.badge_position)
        self._show_hotkey_row()

    CORNER_HINT = "按钮游戏内隐藏，鼠标移过去浮现"
    PINNED_HINT = "按钮一直显示；如果游戏锁帧、掉帧，请取消勾选"
    PINNED_WARN = ("打开后，对局里浮窗按钮会一直留在游戏画面上。\n\n"
                   "部分电脑上，游戏上面一直盖着窗口可能导致锁帧（帧率被限制在显示器刷新率）或掉帧。"
                   "如果打开后游戏变卡，请回来取消勾选。\n\n要打开吗？")

    def _pin_allowed(self) -> bool:
        return cloud.feature("overlay_pin_option")

    def _pinned_edited(self, on: bool) -> None:
        """勾上前先提示可能锁帧，点「取消」不改；改了马上生效、写进设置文件。"""
        s = self.engine.settings
        if on and not s.overlay_pinned:
            ask = QMessageBox.question(self, "对局中一直显示浮窗按钮", self.PINNED_WARN,
                                       QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if ask != QMessageBox.Yes:
                old = self.set_pinned.blockSignals(True)
                self.set_pinned.setChecked(False)
                self.set_pinned.blockSignals(old)
                return
        if on == s.overlay_pinned:
            return
        s.set_by_user("overlay_pinned", on)
        logging.getLogger(__name__).info("设置：对局中一直显示浮窗按钮 %s", "开" if on else "关")
        self._show_hotkey_row()
        self._write_settings()

    def _assist_changed(self):
        settings = self.engine.settings
        mode = self.set_assist_mode.currentData()
        if mode == settings.overlay_assist_mode and settings.shop_auto_show == settings.death_auto_show:
            return
        self.set_assist_mode.setItemText(0, "智能协同（推荐）")
        settings.set_by_user("overlay_assist_mode", mode)
        settings.shop_auto_show = settings.death_auto_show = mode != "manual"
        self.engine.local_settings_changed()
        self._write_settings()

    def _set_local_option(self, key, value):
        settings = self.engine.settings
        settings.set_by_user(key, value)
        self.local_options["item_set_auto_import"].setEnabled(settings.client_data_enabled)
        self.engine.local_settings_changed()
        self._refresh_item_sets(self.engine.snapshot())
        self._write_settings()

    def _refresh_item_sets(self, snap):
        hid = (snap.get("champ_select") or {}).get("mine") or snap.get("actual_hero_id", snap.get("hero_id"))
        enabled = self.engine.settings.client_data_enabled
        self.btn_import_item_sets.setEnabled(bool(hid and enabled and not self._item_sets_busy))
        self.btn_clear_item_sets.setEnabled(not self._item_sets_busy)
        status = snap.get("item_set_status")
        key = (hid, enabled, status, snap.get("item_set_ok"), snap.get("preview_hero_id"), snap.get("phase"))
        if key != self._item_sets_seen and not self._item_sets_busy:
            self._item_sets_seen = key
            text = "请先开启选人读取" if not enabled else "请先选择英雄"
            if enabled and hid:
                text = status[1] if status and status[0] == hid else "选人阶段导入，本局生效"
                if snap.get("phase") == "ingame":
                    text = "已进入游戏，重新导入下局生效"
                if snap.get("preview_hero_id"):
                    text = "本人英雄 · " + text
            ok = snap.get("item_set_ok") if status and status[0] == hid and enabled else None
            self.item_set_status.setStyleSheet("color:" + (theme.GOOD if ok else theme.BAD if ok is False else theme.MUTED))
            self.item_set_status.setText(text)

    def _import_item_sets(self):
        snap = self.engine.snapshot()
        hid = (snap.get("champ_select") or {}).get("mine") or snap.get("actual_hero_id", snap.get("hero_id"))
        if hid and self.engine.settings.client_data_enabled and not self._item_sets_busy:
            self._item_sets_busy = True
            self._item_sets_before = snap.get("item_set_status")
            self._refresh_item_sets(snap)
            self.item_set_status.setText("正在导入商店配装…")
            self.engine.import_item_sets_async(hid, on_done=lambda ok, msg: self.item_sets_done.emit(hid, ok, msg))

    def _clear_item_sets(self):
        if not self._item_sets_busy:
            self._item_sets_busy = True
            self._refresh_item_sets(self.engine.snapshot())
            self.engine.clear_item_sets_async(on_done=lambda ok, msg: self.item_sets_done.emit("", ok, msg))

    def _item_sets_finished(self, hid, ok, message):
        self._item_sets_busy = False
        snap = self.engine.snapshot()
        self._item_sets_seen = None
        self._refresh_item_sets(snap)
        if not hid:
            self.save_hint.setText("清除完成" if ok else "清除失败")
            self.save_hint.setToolTip(message)
            self._saved_timer.start(4000)
        elif (snap.get("actual_hero_id", snap.get("hero_id")) == hid
              and snap.get("item_set_status") is self._item_sets_before):
            self.item_set_status.setStyleSheet("color:" + (theme.GOOD if ok else theme.BAD))
            self.item_set_status.setText(message)

    def _reset_position(self):
        self.engine.settings.set_by_user("overlay_position", [])
        self._write_settings()

    def _mode_changed(self):
        self.engine.settings.set_by_user("overlay_hotkey_mode", self.hotkey_mode.currentData())
        self._show_hotkey_row()
        self._write_settings()

    def _show_hotkey_row(self) -> None:
        on = self.engine.settings.overlay_hotkey_mode == "custom"
        self.hotkey_label.setVisible(on)
        self.hotkey_box.setVisible(on)
        self.hotkey_status.setVisible(on)
        self.set_bg.setVisible(cloud.feature("overlay_bg"))
        self.corner_hint.setVisible(not on)
        # 1.3.1「对局中一直显示浮窗按钮」：云控关掉时不显示（也不生效，见 Engine.on_demand）；勾着时说明改成锁帧提醒
        allowed = self._pin_allowed()
        self.set_pinned.setVisible(allowed)
        pinned = allowed and self.engine.settings.overlay_pinned is True
        self.corner_hint.setText(self.PINNED_HINT if pinned else self.CORNER_HINT)

    def _apply_cloud(self, cfg: dict):
        if hasattr(self.engine, "cloud_changed"):
            self.engine.cloud_changed()
        if hasattr(self, "hotkey_box"):
            self._show_hotkey_row()  # 同步常驻按钮设置与提示。
        try:
            self._apply_cloud_settings(cfg)
        except Exception:
            logging.getLogger(__name__).exception("云控设置出错")
        if hasattr(self, "overlay"):
            self.overlay.apply_bg()  # 云控 features.overlay_bg 开关变了：详情的背景、按钮跟着变
        try:
            logupload.apply_verbose(self.engine.settings, cfg)
        except Exception:
            logging.getLogger(__name__).exception("远程详细日志出错")
        try:
            threading.Thread(target=self._upload_logs, args=(cfg,), daemon=True).start()
        except Exception:
            logging.getLogger(__name__).exception("上传日志出错")
        if hasattr(self, "_update_timer"):
            self._update_timer.setInterval(self._check_interval_ms())
        if hasattr(self, "about_label"):
            self.about_label.setText(about_html())
        if hasattr(self, "btn_comm"):
            self._show_primary()
        busy = self._busy()
        if busy or self._modal_open():  # 公告、版本太旧都是弹窗：打完这局、选完英雄再弹；已有弹窗时也等一等
            if self._deferred_cloud is None:
                why = ("对局中" if self._in_game() else "选英雄中") if busy else "已有弹窗开着"
                logging.getLogger(__name__).info("%s，云控公告/版本检查推迟", why)
            self._deferred_cloud = cfg
            return
        self._popup_open = True
        try:
            self._cloud_popups(cfg)
        finally:
            self._popup_open = False

    def _cloud_popups(self, cfg: dict):
        s = self.engine.settings
        notice = cfg.get("notice") or {}
        if notice.get("id") and notice.get("text") and notice["id"] != s.seen_notice:
            s.seen_notice = notice["id"]
            s.save()
            box = QMessageBox(QMessageBox.Information, "公告", notice["text"], parent=self)
            b_open = box.addButton("查看", QMessageBox.AcceptRole) if notice.get("url") else None
            box.addButton("知道了", QMessageBox.RejectRole)
            box.exec()
            if b_open is not None and box.clickedButton() is b_open:
                webbrowser.open(notice["url"])
        minv = cfg.get("min_version") or ""
        if minv and update.is_newer(minv, __version__) and not getattr(self, "_min_warned", False):
            self._min_warned = True
            box = QMessageBox(QMessageBox.Warning, "需要更新", f"当前版本 {__version__} 太旧，请更新到最新版本。", parent=self)
            b_up = box.addButton("立即更新", QMessageBox.AcceptRole)
            box.addButton("稍后", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is b_up:
                self._update_info = self._update_info or getattr(self, "_held_update", None)
                if self._update_info:
                    self._start_update()
                else:
                    self._offer_manual("", update.pan_links())

    def _hotkey_edited(self, seq) -> None:
        """录完一个组合键（或点了清空）马上生效。不能用的键（单按、被占用）不改原来的设置，下面一行说明原因。"""
        from .hotkey import parse_shortcut
        s = self.engine.settings
        text = seq.toString(QKeySequence.PortableText)
        try:
            parse_shortcut(text)
        except ValueError as exc:
            self.hotkey_status.setText(f"<span style='color:#d9534f'>{escape(str(exc))}</span>")
            return
        hotkey_service = getattr(self.overlay, "hotkey", None)
        error = hotkey_service.validate(text) if hotkey_service else ""
        if error:
            self.hotkey_status.setText(f"<span style='color:#d9534f'>{escape(error)}</span>")
            return
        if text == s.overlay_hotkey:
            return
        s.set_by_user("overlay_hotkey", text)
        self._write_settings()

    def _bg_picked(self, code: str) -> None:
        """详情里点了「背景」按钮：记成玩家选的（以后云控改默认值不碰），马上生效并写进设置文件。"""
        self.engine.settings.set_by_user("overlay_bg", code)
        previous = self.set_bg.blockSignals(True)
        self.set_bg.setCurrentIndex(max(0, self.set_bg.findData(code)))
        self.set_bg.blockSignals(previous)
        self.overlay.apply_bg()
        self._write_settings()

    def _autostart_edited(self, on: bool) -> None:
        try:
            autostart.set_enabled(on)
        except OSError as e:
            self.sync_autostart()
            QMessageBox.warning(self, "开机自启", f"设置失败：{e}")
        else:
            self._flash_saved()
        tray = getattr(self, "tray", None)
        if tray is not None:  # 托盘菜单的勾跟着变
            tray.sync_autostart()

    def sync_autostart(self) -> None:
        """设置页「开机自动启动」按注册表的实际状态重新显示（托盘改了、写失败时）。"""
        if hasattr(self, "set_auto"):
            _set_checked_quietly(self.set_auto, autostart.is_enabled())

    def _update_settings_edited(self):
        s = self.engine.settings
        s.auto_update = self.set_auto_update.isChecked()
        if self.sender() not in (self.set_update_mirror, self.set_update_mirror_custom):
            self._write_settings()
            return
        value = self.set_update_mirror.currentData()
        custom = value == "custom"
        self.set_update_mirror_custom.setVisible(custom)
        self.mirror_error.hide()
        if custom:
            if self.sender() == self.set_update_mirror:
                self.save_hint.clear()
                self.set_update_mirror_custom.setFocus()
                return
            value = normalize_update_mirror(self.set_update_mirror_custom.text())
            if not value or value == UPDATE_MIRROR_AUTO:
                self.save_hint.clear()
                self.mirror_error.show()
                return
            self.set_update_mirror_custom.setText(value)
        s.update_mirror = value
        if hasattr(self.engine.store, "set_update_mirror"):
            self.engine.store.set_update_mirror(value)
        s.mark_user("update_mirror")
        self._write_settings()

    def _settings_edited(self, *_):
        """设置页任意一项改了：马上生效并写进设置文件（没有「保存」按钮）。"""
        s = self.engine.settings
        before = {k: getattr(s, k) for k in cloudsettings.SPEC}
        s.check_data_updates = self.set_data.isChecked()
        usage_changed = s.send_usage != self.set_usage.isChecked()
        s.send_usage = self.set_usage.isChecked()
        cloud.set_install_id(s.install_id if s.send_usage else None)
        try:
            logupload.apply_verbose(s, cloud.get())  # 关了「帮助改善软件」，远程详细日志马上停
        except Exception:
            logging.getLogger(__name__).exception("远程详细日志出错")
        if hasattr(self.engine.store, "check_updates"):
            self.engine.store.check_updates = s.check_data_updates  # 马上生效，不用重开
            self.engine.sync_playstyles()
        corner = "top-right" if self.set_corner.currentIndex() == 0 else "top-left"
        if s.overlay_corner != corner:
            s.overlay_position = []
        s.overlay_corner = corner
        s.badge_position = self.set_badge.currentData() or "top"
        lang = self.set_lang.currentData() or "zh_CN"
        if lang != s.game_lang:
            self.engine.set_game_lang(lang)
        mine = [k for k, v in before.items() if getattr(s, k) != v]
        s.mark_user(*mine)  # 玩家自己改的：以后云控改默认值不碰
        held = [k for k in mine if k in s.forced]
        for k in held:  # 云控正在强制的项：记下玩家要的值，云控撤掉后用它
            s.forced[k] = getattr(s, k)
        if held or usage_changed:
            # 改回强制值，并让语言、数据更新等跟着生效；开关使用统计会换掉匿名编号，
            # 按编号挑的规则（ids、percent 分组）要马上重算，关了统计就马上撤掉（1.1.9）
            try:
                self._apply_cloud_settings(cloud.get())
            except Exception:
                logging.getLogger(__name__).exception("云控设置出错")
        if held:
            QMessageBox.information(self, "设置", "这几项现在按官方临时设置，撤掉后会改回你选的："
                                    + "、".join(SETTING_NAMES.get(k, k) for k in held))
        self.overlay.panel.corner = s.overlay_corner
        self._write_settings()

    def _write_settings(self) -> None:
        """写设置文件；写不进去只提醒一次，免得每改一项弹一次。"""
        if self.engine.settings.save():
            self._save_warned = False
            self._flash_saved()
        elif not getattr(self, "_save_warned", False):
            self._save_warned = True
            QMessageBox.warning(self, "设置", "设置文件写不进去，改动关掉助手后会丢失。")

    def _flash_saved(self) -> None:
        """设置页没有「保存」按钮：改完在页底短暂显示「已保存」，玩家知道改动已经写进去了。"""
        hint = getattr(self, "save_hint", None)
        if hint is None:
            return
        hint.setToolTip("")
        hint.setText(SAVED_TEXT)
        self._saved_timer.start(2000)

    def _recalibrate(self):
        self.engine.reset_calibration()
        QMessageBox.information(self, "重新校准", "已清除卡片位置，下次出现海克斯三选一时会重新校准。")

    # ---------- 更新 ----------

    def check_update(self, manual: bool = False):
        """启动、再次打开助手时各查一次，平时按云控 update.check_minutes 查（默认 3 小时）；
        可按设置后台下载。正在查或正在下载时跳过。
        manual=True 是设置页「检查更新」按钮：结果（最新 / 有新版本 / 失败）都弹窗告诉用户。"""
        if self._worker and self._worker.isRunning():
            if manual:
                QMessageBox.information(self, "检查更新", "正在检查或下载更新，请稍候。")
            return
        if manual:
            self._data_msg = "统计数据正在后台检查。"
        mirror = getattr(self.engine.settings, "update_mirror", "")
        self._worker = UpdateWorker("check", parent=self, strict=manual, data_sync=self._sync_data_now if manual else None,
                                    **({"mirror": mirror} if mirror else {}))
        self._worker.found.connect(lambda info: self._update_found(info, manual))
        self._worker.cloud.connect(self._apply_cloud)
        if manual:
            self.btn_check.setEnabled(False)
            self.btn_check.setText("检查中…")
            self._worker.data_done.connect(lambda m: setattr(self, "_data_msg", m))
            self._worker.uptodate.connect(lambda: QMessageBox.information(
                self, "检查更新", f"软件已是最新版本（{__version__}）。" + self._data_line()))
            self._worker.failed.connect(self._check_failed)
            self._worker.finished.connect(lambda: (self.btn_check.setEnabled(True),
                                                   self.btn_check.setText("检查更新")))
        self._retire_when_done("_worker", self._worker)
        self._worker.start()

    def _manual_data_result(self, message):
        self._data_msg = message
        if message.startswith(DATA_SYNC_FAILED):
            self._data_at_failure = getattr(self.engine.store, "data_updated_at", None)
            if self._busy():
                self._deferred_toast = message
            else:
                self._toast(message)

    def _clear_stale_data_failure(self, data):
        """旧快照也可能没有错误，只有切到更新的数据后才撤回失败提示。"""
        updated = data.get("data_updated_at")
        if data.get("sync_error") or not updated or updated <= (getattr(self, "_data_at_failure", None) or 0):
            return
        if getattr(self, "_data_msg", "").startswith(DATA_SYNC_FAILED):
            self._data_msg = ""
        if self._deferred_toast and self._deferred_toast.startswith(DATA_SYNC_FAILED):
            self._deferred_toast = None

    def _sync_data_now(self) -> str:
        """「检查更新」按钮：马上查统计数据（不管自动更新开关）和官方资料，返回结果。"""
        st = self.engine.store
        changed = st.sync_data(force=True, manual=True)
        ds = st.dataset
        tail = f"（{ds.patch} 版本，截至 {str(ds.snapshot_at)[5:10]}）" if ds else ""
        if st.sync_error:
            msg = DATA_SYNC_FAILED
        elif changed:
            msg = f"统计数据已更新{tail}。"
        else:
            msg = f"统计数据已是最新{tail}。"
        # 官方资料（英雄、海克斯、装备、召唤师技能）平时按云控间隔查（可能 30 天一次），按钮上也马上查一次。
        # 只在换上新一版时多说一句；没变化、连不上都不提，免得多一行看不懂的话
        if hasattr(st, "sync_official"):
            try:
                if st.sync_official(force=True):
                    rev = st.official.status().get("official_revision")
                    msg += f"\n官方资料已更新（第 {rev} 版）。"
            except Exception:
                logging.getLogger(__name__).exception("检查官方资料出错")
        return msg

    def _data_line(self) -> str:
        msg = getattr(self, "_data_msg", "")
        return f"\n{msg}" if msg else ""

    def _check_failed(self, msg: str):
        logging.getLogger(__name__).warning("检查更新失败：%s", msg)
        own_build = not official.updatable()  # 源码运行不自动更新
        box = QMessageBox(QMessageBox.Information if own_build else QMessageBox.Warning, "检查更新",
                          ("源码运行时不会自动更新。" if own_build else "检查更新失败，请稍后再试。")
                          + self._data_line(), parent=self)
        b_site = box.addButton("官网下载" if official.available() else "下载页", QMessageBox.ActionRole)
        box.addButton("关闭", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is b_site:
            webbrowser.open(update.download_page())

    def _update_found(self, info: dict, manual: bool = False):
        known = (self._update_info or {}).get("version")
        minv = cloud.get().get("min_version") or ""
        if not manual and not (minv and update.is_newer(minv, __version__)) \
                and not cloud.offer_update(info["version"], getattr(self.engine.settings, "install_id", None)):
            # 分批推送还没轮到这台电脑（或暂停了）：先不提示；手动「检查更新」和「最低版本」照常
            self._held_update = info
            logging.getLogger(__name__).info("有新版本 %s，分批推送还没轮到本机，先不提示", info["version"])
            return
        staged = getattr(self, "_staged_update", None)
        if staged and update.is_newer(staged["version"], info["version"]):
            return  # 镜像缓存落后，不能把就绪的新版换成旧版
        if staged and staged["version"] != info["version"]:
            self._discard_staged_update()
            staged = None
        # 打包后的程序都能先试增量更新；源码运行时只有带安装包地址的才能直接装
        direct = patch.install_root() is not None or (bool(info.get("url")) and not is_portable())
        if not staged:
            self._update_info = info
            notes = f"<br><span style='color:#777'>{escape(info['notes'][:200])}</span>" if info.get("notes") else ""
            self.update_text.setText(f"<b>有新版本 {info['version']}</b>（当前 {__version__}）{notes}")
            self.btn_update.setText("立即更新" if direct else "去下载")
            self.update_bar.show()
        tray = getattr(self, "tray", None)
        if manual:
            ask = QMessageBox.question(self, "检查更新", f"有新版本 {info['version']}（当前 {__version__}）。"
                                       + (f"\n\n{info['notes']}" if info.get("notes") else "")
                                       + (f"\n\n{self._data_msg}" if getattr(self, "_data_msg", "") else "")
                                       + "\n\n现在更新吗？")
            if ask == QMessageBox.Yes:
                if self._worker:
                    self._worker.wait(3000)  # 检查线程发完信号就结束，等它收尾再开始下载
                self._start_update()
        elif staged:
            return
        elif direct and getattr(self.engine.settings, "auto_update", False):
            if getattr(self, "_silent_failed_version", None) != info["version"]:
                # found 是检查线程的最后一个信号，等它退出再复用线程槽位。
                worker = getattr(self, "_worker", None)
                if worker and worker.mode == "check":
                    worker.wait(3000)
                self._start_update(silent=True)
        elif tray and known != info["version"]:  # 同一个版本只弹一次通知；对局中先攒着
            text = f"有新版本 {info['version']}，打开主界面点「立即更新」。"
            if self._in_game():
                logging.getLogger(__name__).info("对局中，新版本提示推迟到打完")
                self._deferred_toast = text
            else:
                self._toast(text)

    def _start_update(self, silent: bool = False):
        if getattr(self, "_staged_update", None):
            if not silent:
                self._apply_staged_update()
            return
        if not self._update_info or (self._worker and self._worker.isRunning()):
            return
        # 源码运行、又没有安装包地址：只能打开下载页
        if patch.install_root() is None and (is_portable() or not self._update_info.get("url")):
            if not silent:
                webbrowser.open(update.download_page())
            return
        if not silent and self._busy():
            # 选英雄时也不更新：重启那几十秒正好错过选英雄界面，这局就认不出英雄（10-29 日志：1.1.2→1.1.3 更新后 48 局）
            QMessageBox.information(self, "更新", "正在选英雄或对局中，打完这局再更新。")
            return
        self.btn_update.setEnabled(False)
        self.btn_update.setText("后台下载中…" if silent else "更新中…")
        self._update_stage = "准备更新…"
        show_progress(self.update_progress, self._update_stage)
        self._worker = UpdateWorker("download", info=self._update_info, parent=self, silent=silent,
                                    mirror=getattr(self.engine.settings, "update_mirror", ""))
        self._worker.phase.connect(self._update_phase)
        self._worker.repair_needed.connect(self.repair_notice.show)
        self._worker.progress.connect(
            lambda done, total: show_progress(self.update_progress, self._update_stage.rstrip("…"), done, total))
        if silent:
            self._worker.ready.connect(self._on_staged_installer)
            self._worker.patched.connect(self._on_staged_patch)
            self._worker.silent_failed.connect(self._silent_update_failed)
        else:
            self._worker.ready.connect(self._install)
            self._worker.patched.connect(self._apply_patch)
            self._worker.manual.connect(self._offer_manual)
            self._worker.failed.connect(self._update_failed)
        self._retire_when_done("_worker", self._worker)
        self._worker.start()

    def _silent_update_failed(self, reason: str):
        self._silent_failed_version = self._update_info["version"]
        logging.getLogger(__name__).warning("后台下载 v%s 失败：%s", self._silent_failed_version, reason)
        self.update_progress.hide()
        self.btn_update.setEnabled(True)
        self.btn_update.setText("重试更新")

    def _sync_tray_update(self):
        tray = getattr(self, "tray", None)
        if hasattr(tray, "sync_update"):
            tray.sync_update()

    def _discard_staged_update(self):
        staged, self._staged_update = self._staged_update, None
        self._sync_tray_update()
        if staged and staged["kind"] == "patch":
            patch.discard_prepared(staged["payload"])

    def _on_staged_patch(self, prepared: patch.PreparedPatch):
        self._stage_update("patch", prepared.version, prepared)

    def _on_staged_installer(self, path: str):
        self._stage_update("installer", self._update_info["version"], path)

    def _stage_update(self, kind: str, version: str, payload: patch.PreparedPatch | str):
        self._discard_staged_update()
        self._staged_update = dict(kind=kind, version=version, payload=payload, prompted=False)
        self.update_progress.hide()
        self.update_text.setText(f"新版本 v{version} 已下载完成，打完本局可一键重启更新")
        self.btn_update.setEnabled(True)
        self.btn_update.setText("立即重启更新")
        self.update_bar.show()
        if not self._busy() and not self._modal_open():
            self._prompt_staged_update()

    def _prompt_staged_update(self, *, checked=False):
        staged = self._staged_update
        if not staged or staged["prompted"] or (not checked and self._busy()) or self._modal_open():
            return
        staged["prompted"] = True
        self._popup_open = True
        try:
            box = QMessageBox(QMessageBox.Question, "更新",
                              f"新版本 v{staged['version']} 已在后台下载完成，是否立即重启并应用更新？", parent=self)
            restart = box.addButton("立即重启更新", QMessageBox.AcceptRole)
            later = box.addButton("稍后", QMessageBox.RejectRole)
            box.setDefaultButton(later)
            box.exec()
        finally:
            self._popup_open = False
        if box.clickedButton() is restart and self._staged_update is staged:
            if self._busy():
                staged["prompted"] = False  # 提示期间又进入选人，下次回大厅再问
            else:
                self._apply_staged_update()
        self._sync_tray_update()

    def _apply_staged_update(self):
        if self._busy():
            QMessageBox.information(self, "更新", "正在选英雄或对局中，打完这局再重启。")
            return
        # 已交给更新程序的暂存目录要留到助手退出后，由补丁脚本接手清理。
        staged, self._staged_update = self._staged_update, None
        self._sync_tray_update()
        if staged["kind"] == "patch":
            self._apply_patch(staged["payload"])
        else:
            self._install(staged["payload"])

    def _update_phase(self, text: str):
        self._update_stage = text
        show_progress(self.update_progress, text)

    def _apply_patch(self, prepared: patch.PreparedPatch):
        if self._busy():
            return self._on_staged_patch(prepared)
        show_progress(self.update_progress, "下载完成，正在重启助手…", 1, 1)
        try:
            patch.launch_apply(prepared.root, prepared.changed, prepared.stale, prepared.version,
                               relaunch=str(prepared.root / patch.EXE), prepared=prepared)
        except (OSError, patch.NeedFullInstall) as e:
            patch.discard_prepared(prepared)
            return self._update_failed(str(e))
        self.tray.quit()  # 退出让出文件；替换完自动重新打开
        hard_exit_later()

    def _offer_manual(self, reason: str, links: dict | None = None):
        """仅展示真实可用的下载入口。"""
        self.update_progress.hide()
        self.btn_update.setEnabled(True)
        self.btn_update.setText("重试更新")
        links = links or {}
        release_only = links.get("release_only", False)
        pan = None if release_only else links.get("portable" if is_portable() else "setup")
        instructions = ("请下载便携版，解压到新目录；退出旧助手后，将旧目录的 userdata 文件夹复制到新目录以保留设置。"
                        if is_portable() else "请下载新版本，直接覆盖安装，设置会保留。")
        box = QMessageBox(QMessageBox.Information, "更新", f"{reason}\n{instructions}", parent=self)
        info = self._update_info or {}
        version = info.get("version")
        filename = f"AramHex-Setup-{version}.exe"
        url = f"{update.RELEASES_PAGE}/download/v{version}/{filename}"
        direct = None
        if (not release_only and not is_portable() and info.get("url") == url and update.FILE_RE.fullmatch(filename)
                and info.get("sha256")):
            mirrors = resolve_update_mirrors(self.engine.settings.update_mirror)
            direct = (mirrors[0] if mirrors else "") + url
        page = update.RELEASES_PAGE
        b_pan = box.addButton("网盘下载", QMessageBox.AcceptRole) if pan else None
        b_direct = box.addButton("直链下载", QMessageBox.ActionRole) if direct else None
        b_site = box.addButton("GitHub 发布页", QMessageBox.ActionRole)
        b_copy = box.addButton("复制链接", QMessageBox.ActionRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(b_pan or b_direct or b_site)
        box.exec()
        clicked = box.clickedButton()
        if b_pan and clicked is b_pan:
            webbrowser.open(pan)
        elif b_direct and clicked is b_direct:
            webbrowser.open(direct)
        elif clicked is b_site:
            webbrowser.open(page)
        elif clicked is b_copy:
            QApplication.clipboard().setText(direct or pan or page)

    def _install(self, path: str):
        show_progress(self.update_progress, "下载完成，正在启动安装程序…", 1, 1)
        try:
            # 临时文件可能在等待本局结束期间被替换，启动前再校验一次。
            if patch.sha256_file(Path(path)) != self._update_info["sha256"]:
                return self._update_failed("安装包校验失败，请重新下载。")
            if self._busy():
                return self._on_staged_installer(path)
            update.launch_installer(path)
        except OSError as e:
            return self._update_failed(str(e))
        self.tray.quit()  # 退出让安装程序替换文件；装完会自动重新打开
        hard_exit_later()

    def _update_failed(self, msg: str):
        logging.getLogger(__name__).warning("更新失败：%s", msg)
        self.update_text.setText("更新失败，请重试或手动下载。")
        self._offer_manual("更新失败。")

    def _ensure_completer(self):
        heroes = self.engine.store.heroes
        if self._names or not heroes:
            return
        comp, self._names = hero_completer(self.engine.store, self)
        comp.activated.connect(lambda text: (self.engine.search_hero(self._names.get(text, text)), self.search.clear()))
        comp.popup().setObjectName("heroPopup")
        self.search.setCompleter(comp)

    def _match_link(self, href):
        if match_notes.handle_link(self.engine, href):
            self.refresh()

    def _refresh_page(self):
        page = self.tabs.currentWidget()
        if page in (self.reference, self.history_page):
            page.refresh()

    def _open_build(self, hid):
        # 对局中翻阅其他英雄时留在资料页，避免把查资料误当作手动纠偏。
        snap = self.engine.snapshot()
        if snap["phase"] == "ingame" and hid != snap["hero_id"]:
            self.reference.show_builds(self.engine, hid)
            return
        if snap["phase"] != "ingame":
            self._preview_link("preview:" + hid)
        self.tabs.setCurrentIndex(0)
        self.tabs.widget(0).verticalScrollBar().setValue(0)

    def _preview_link(self, href):
        hid = href.partition(":")[2]
        if href.startswith("preview:") and self.engine.snapshot()["phase"] != "ingame":
            self.search.clear()
            self.engine.search_hero(hid)
            self.refresh()

    def _search_pick(self):
        t = self.search.text().strip()
        if t:
            if not self.engine.search_hero(self._names.get(t, t)):
                self.search_feedback.show()
                return
            self.search.clear()
            self.refresh()

    def _set_candidates(self, cands):
        ids = [c.get("id") for c in cands]
        if ids == self._cand_ids:
            return
        self._cand_ids = ids
        while self.cands.count():
            it = self.cands.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if cands:
            self.cands.addWidget(QLabel("候选："))
        for c in cands[:6]:
            b = QPushButton(c.get("name") or c.get("id"))
            b.clicked.connect(lambda _=False, hid=c.get("id"): self.engine.set_hero(hid))
            self.cands.addWidget(b)
        self.cands.addStretch(1)

    # ---------- 刷新 ----------

    def _show_health(self):
        rows = diagnostics.health_status(self.engine.snapshot(), self.engine.settings)
        QMessageBox.information(self, "本机健康状态", "\n".join(f"{name}  {desc}" for name, desc, _ in rows))

    def _copy_diagnostics(self):
        QApplication.clipboard().setText(diagnostics.diagnostic_summary(self.engine.snapshot(), self.engine.settings))
        self.save_hint.setText("已复制诊断摘要")
        self._saved_timer.start(2200)

    def _export_diagnostics(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存本机脱敏诊断包", "AramHex-诊断.zip", "压缩包 (*.zip)")
        if not path:
            return
        try:
            diagnostics.export_diagnostics(path, self.engine.home, self.engine.snapshot(), self.engine.settings)
        except OSError:
            QMessageBox.warning(self, "导出失败", "请检查目标位置的写入权限和剩余空间。")
            return
        self.save_hint.setText("已保存到本机")
        self._saved_timer.start(2200)

    def _open_logs(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.engine.home))):
            QMessageBox.warning(self, "打开失败", "无法打开本机日志目录。")

    def refresh(self):
        if not self.isVisible():
            return
        self._refresh_page()
        snap = self.engine.snapshot()
        self._ensure_completer()
        dd = snap.get("data", {})
        v = snap.get("vision", {})
        health = diagnostics.health_status(snap, self.engine.settings)
        lights, warnings = [], []
        for name, desc, ok in health:
            color = "#16734f" if ok else "#b04c0a" if ok is False else "#667085"
            if ok is False:
                warnings.append(f"{name} · {desc}")
            decoration = "underline" if ok is False else "none"
            lights.append(f"<a href='health' style='color:{color};text-decoration:{decoration}'>● {name}</a>")
        phase = PHASE_CN.get(snap.get("phase"), snap.get("phase"))
        vision = VISION_CN.get(v.get("status"), v.get("status"))
        self.status.setToolTip("\n".join(f"{name}  {desc}" for name, desc, _ in health))
        line = f"<b>{phase}</b> · {vision}　" + "　".join(lights)
        if warnings:
            line += "<br><span style='color:#ad491c'>" + "　".join(warnings) + "</span>"
        self.status.setText(line)
        self._clear_stale_data_failure(dd)
        if hasattr(self, "about_data"):
            failure = " · 同步失败，稍后重试" if getattr(self, "_data_msg", "").startswith(DATA_SYNC_FAILED) else ""
            self.about_data.setText("统计数据：" + data_status_html(dd) + failure)
        dp = dd.get("data_progress")
        if dp:
            show_progress(self.data_progress, "统计数据更新中", dp.get("done"), dp.get("total"))
        else:
            self.data_progress.hide()

        h, hid = snap.get("hero"), snap.get("hero_id")
        self.welcome.setVisible(not self.engine.settings.seen_welcome and not h and snap.get("phase") != "ingame")
        self.btn_import_item_sets.setVisible(bool(h))
        self.item_set_status.setVisible(bool(h))
        self.restore_hero.setText("预览中 · 返回我的英雄" if snap.get("preview_hero_id") else "恢复自动")
        self._refresh_item_sets(snap)
        show_win = snap.get("settings", {}).get("show_winrate", True)
        d = self.engine.hero_panel(hid) if hid else None
        if h:
            r = (d or {}).get("rank") or {}
            b = self.engine.hero_brief(hid)
            rating = []
            if b.get("grade"):
                rating.append(f"评级 {b['grade']}")
            if b.get("rank"):
                rating.append(f"胜率排名 {b['rank']}/{b.get('total') or '?'}")
            if show_win and r.get("win") is not None:
                rating.append(f"胜率 {_pct(r['win'])}")
            if r.get("pick") is not None:
                rating.append(f"出场率 {_pct(r['pick'])}")
            self.hero_label.setText(
                f"<span style='font-size:18px'><b>{h['name']}</b></span> {h['nick']}<br>"
                f"{' · '.join(rating)}" + (f"<br>{escape(snap['balance'])}" if snap.get("balance") else ""))
        else:
            self.hero_label.setText("<b>未识别到英雄，请手动选择</b>")
        cs = snap.get("champ_select")
        if cs and (cs.get("bench") or cs.get("cards") or cs.get("notes")):
            from .overlay import champ_select_summary
            summary = champ_select_summary(cs, show_win, preview=True)
            self.cs_label.setText(summary.replace("#86caff", "#2558b8").replace("#5fd38d", "#16734f")
                                  .replace("#ff8979", "#b44629"))
            self.cs_label.show()
        else:
            self.cs_label.hide()
        self._set_candidates(snap.get("candidates") or [])

        self.build_widget.render((d or {}).get("playstyles"), snap.get("selected_style"),
                                 snap.get("owned_items", ()), snap.get("suggested_style"), show_win,
                                 snap.get("live_connected", False), snap.get("ability_levels"),
                                 snap.get("ability_haste"), picked_augments=snap.get("picked_augments", ()),
                                 suggested_reason=snap.get("suggested_reason"), suggested_detail=snap.get("suggested_detail"),
                                 augment_names=snap.get("augment_names"), crit_chance=snap.get("crit_chance"),
                                 own_stats=snap.get("own_stats", True),
                                 fractional_crit_seen=snap.get("fractional_crit_seen", False))
        picks = match_notes.augment_links(snap)
        self.augment_record.setText(picks)
        self.augment_record.setVisible(bool(picks))
        notes = [match_notes.counter_text(snap), match_notes.gameplay((d or {}).get("playstyles"))]
        self.match_notes.setText("<br>".join(filter(None, notes)))
        self.match_notes.setVisible(any(notes))
        self.counter_guide.setVisible(bool(hid))
        self.counter_help.setVisible(bool(hid) and self.counter_guide.isChecked())
        key = (hid, d.get("date"), d.get("data_revision"), d.get("official_revision"),
               d.get("official_origin"), self.engine.icons.version, dd.get("band_effective"), show_win) if d else None
        if d and self._panel_hero != key:
            self._panel_hero = key
            self.tab_hero.setText(self._hero_html(d, show_win))
        elif not d:
            self._panel_hero = None
            self.tab_hero.setText("还没有选英雄，请搜索当前英雄查看流派与加点。" if snap.get("phase") == "ingame" else "")
        self._render_offer(snap.get("evaluation"), show_win,
                           (snap.get("offer") or {}).get("pending_columns"))

    def _hero_html(self, d, show_win) -> str:
        out = ["<b>英雄统计</b>"]
        if show_win and (d.get("rank") or {}).get("win") is not None:
            out.append("英雄胜率 " + _pct(d["rank"]["win"]))
        top = [a for a in d.get("augments", []) if a.get("delta") is not None and a.get("sample") != "low"]
        top.sort(key=lambda a: -a["delta"])
        if top:
            out.append("<b>推荐海克斯</b>")
            for a in top[:8]:
                out.append(f"　{a['name']} <span style='color:#777'>{RARITY_CN.get(a.get('rarity'), '')}"
                           f" {a.get('tier') or ''}</span> <b style='color:#2e9d5b'>{a['delta']:+.1f}</b>")
        # 每行一段、留点间距：图标行直接换行会上下贴在一起
        return "".join(f"<p style='margin:0 0 5px 0'>{line}</p>" for line in out)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and isinstance(obj, QComboBox) and not obj.view().isVisible():
            # 过滤器吞掉事件后 Qt 不会自动转发，显式交给最近可滚动的视口。
            event.ignore()
            parent = obj.parentWidget()
            while parent:
                if isinstance(parent, QScrollArea):
                    QApplication.sendEvent(parent.viewport(), event)
                    if event.isAccepted():
                        break
                parent = parent.parentWidget()
            return True
        return super().eventFilter(obj, event)

    def _render_offer(self, ev, show_win, pending=None):
        count = len(ev["slots"]) if ev else 0
        columns = 2 if count == 4 else 3
        if getattr(self, "_offer_columns", columns) != columns:
            for i, frame in enumerate(self.offer_frames):
                self.offer_grid.removeWidget(frame)
                self.offer_grid.addWidget(frame, i // columns, i % columns)
            self._offer_columns = columns
        for i, fr in enumerate(getattr(self, "offer_frames", ())):
            fr.setVisible(i < max(3, count))
        if not ev:
            self.offer_advice.setText("<span style='color:#777'>未在选海克斯</span>")
            for lab in self.offer_cards:
                lab.setText("")
                lab.setToolTip("")
            return
        waiting = any(pending or ())
        pk = recommend.pentakill_text(ev.get("pentakill")) if show_win and not waiting else ""
        advice = "卡片更新中，等待识别确认" if waiting else recommend.advice_text(ev, show_win)
        self.offer_advice.setText(f"<b style='font-size:15px'>{escape(advice)}</b>"
                                  + (f"<br><span style='color:#7a4fd0'>{escape(pk)}</span>" if pk else ""))
        for lab, r in zip(self.offer_cards, ev["slots"]):
            if hasattr(lab, "setToolTip"):
                lab.setToolTip("")
            if pending and r["index"] < len(pending) and pending[r["index"]]:
                lab.setText("<span style='color:#777'>识别中…</span>")
                continue
            v, col = VERDICT_CN.get(r["verdict"], VERDICT_CN["unknown"])
            if r["verdict"] == "best" and r.get("sample_warning"):
                v = "相对较好，仅供参考"
            if not waiting and r.get("conclusion"):
                v = r["conclusion"]
                col = "#187647" if v == "必留·别刷" else "#b44629"
            if not waiting and (promotion := recommend.promoted_label(r)):
                v, col = promotion, "#187647"
            lines = [f"<b style='color:{col}'>{v}</b>", f"<b>{r.get('name') or '未识别'}</b>"]
            meta = [RARITY_CN.get(r.get("rarity"), "")]
            if r.get("tier"):
                meta.append(f"{r['tier']}级")
            lines.append("<span style='color:#777'>" + " ".join(m for m in meta if m) + "</span>")
            if r["verdict"] == "nodata":
                note = recommend.NEW_NOTE if r.get("basis") == "new" else recommend.NODATA_NOTE
                lines.append(f"<span style='color:#777'>{note}</span>")
            if r.get("basis") == "pbe":
                pbe = f"测试服 {r['pbe_games']} 局 · 胜率 {_pct(r['pbe_win'])}，" if show_win and r.get("pbe_games") else ""
                lines.append(f"<span style='color:#777'>{pbe}{recommend.PBE_NOTE}</span>")
            if r.get("score") is not None:
                s = ("单卡 " if r.get("synergy_promoted") else "") + f"{r['score']:+.1f}"
                if show_win and recommend.win_text(r):
                    s += " · " + recommend.win_text(r)
                if r.get("thin") or r.get("sample_warning"):
                    warn = "⚠ 样本太少" if r.get("thin") == "too_few" else "样本偏少"
                    s += f" · <span style='color:#ff7a6b'>{warn}</span>"
                lines.append(s)
            badges = recommend.synergy_badges(r, show_win)
            badges.extend(f"{tag}·{name}" for tag, _, name in r.get("special_matches", ()))
            if badges:
                lines.append("<b style='color:#8a5a00'>" + escape(" · ".join(badges)) + "</b>")
            hint = r.get("item_hint") or {}
            preferred = [row["name"] for row in hint.get("items", ()) if row.get("preferred")]
            if preferred:
                lines.append("流派首件 · " + escape("、".join(preferred)))
            if hint.get("inventory_note"):
                lines.append(escape(hint["inventory_note"]))
            desc = escape(r.get("desc") or "").replace("\n", "<br>")
            context = escape(" · ".join(r.get("context_badges", ())))
            if desc:
                lines.append(desc)
            if context or desc:
                lab.setToolTip((f"<b>{context}</b>" if context else "") + (f"<p>{desc}</p>" if desc else ""))
            lab.setText("<br>".join(lines))

    # ---------- 窗口行为 ----------

    COMPACT_HEIGHT = 560  # 比这矮（小屏、高缩放）就收紧间距，把地方留给标签页里的内容

    def resizeEvent(self, e):
        super().resizeEvent(e)
        compact = self.height() < self.COMPACT_HEIGHT
        if compact == self._compact:
            return
        self._compact = compact
        self._root_layout.setContentsMargins(*((16, 6, 16, 6) if compact else (16, 14, 16, 14)))
        self._root_layout.setSpacing(5 if compact else 10)
        for lay in self._card_layouts:
            lay.setContentsMargins(*((14, 5, 14, 5) if compact else (14, 9, 14, 9)))
            lay.setSpacing(4 if compact else 8)
        size = 26 if compact else 40
        self._logo.setPixmap(app_icon().pixmap(size, size))
        self.about_data.setVisible(not compact)  # 上面状态里有同样的内容
        self.about_note.setVisible(not compact)

    def show_and_raise(self):
        screen = self.screen()
        if screen:
            available = screen.availableGeometry()
            self.resize(min(self.width(), max(360, available.width() - 16)),
                        min(self.height(), max(260, available.height() - 48)))
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()
        self.refresh()

    def closeEvent(self, e):
        if QApplication.instance().property("quitting"):
            e.accept()
            return
        e.ignore()
        self.hide()
        if not self._hint_shown and QSystemTrayIcon.isSystemTrayAvailable():
            self._hint_shown = True
            tray = getattr(self, "tray", None)
            if tray:
                tray.showMessage("海克斯大乱斗助手", "助手仍在后台运行，右下角托盘图标可以重新打开或退出。",
                                 app_icon(), 4000)


class Tray(QSystemTrayIcon):
    def __init__(self, engine, window: MainWindow, overlay):
        super().__init__(app_icon())
        self.engine, self.window, self.overlay = engine, window, overlay
        self.setToolTip(f"海克斯大乱斗助手 v{__version__}")
        m = QMenu()
        m.setObjectName("tray")
        m.addAction("打开主界面", window.show_and_raise)
        m.addAction("重新识别", engine.rescan)
        m.addAction("检查更新", lambda: (window.show_and_raise(), window.check_update(manual=True)))
        self.messageClicked.connect(window.show_and_raise)
        self.act_auto = QAction("开机自动启动", m, checkable=True)
        self.act_auto.setChecked(autostart.is_enabled())
        self.act_auto.toggled.connect(self._toggle_auto)
        m.addAction(self.act_auto)
        m.aboutToShow.connect(self.sync_autostart)  # 设置页、别的程序改过注册表：打开菜单时按实际状态显示
        m.addSeparator()
        m.addAction("退出", self.quit)
        self.setContextMenu(m)
        self._menu = m
        self.act_restart = QAction(m)
        self.act_restart.triggered.connect(lambda: window._start_update())
        self.sync_update()
        m.aboutToShow.connect(self.sync_update)
        self.activated.connect(self._activated)
        self.timer = QTimer()
        self.timer.timeout.connect(self._tooltip)
        self.timer.start(3000)

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.window.show_and_raise()

    def sync_update(self):
        staged = getattr(self.window, "_staged_update", None)
        if staged and staged["prompted"]:
            self.act_restart.setText(f"重启更新到 v{staged['version']}")
            if self.act_restart not in self._menu.actions():
                self._menu.insertAction(self.act_auto, self.act_restart)
        else:
            self._menu.removeAction(self.act_restart)

    def sync_autostart(self) -> None:
        _set_checked_quietly(self.act_auto, autostart.is_enabled())

    def _toggle_auto(self, on: bool):
        try:
            autostart.set_enabled(on)
        except OSError as e:
            self.sync_autostart()  # 没写进去：勾改回实际状态（1.1.9 以前勾变了、实际没写，玩家不知道）
            self.showMessage("开机自动启动", f"设置失败：{e}", app_icon(), 6000)
        self.window.sync_autostart()

    def _tooltip(self):
        s = self.engine.snapshot()
        h = s.get("hero")
        self.setToolTip(f"海克斯大乱斗助手 v{__version__}\n" + PHASE_CN.get(s.get("phase"), "") +
                        (f"\n英雄：{h['name']}" if h else ""))

    def quit(self):
        self.hide()
        quit_app(self.engine)
