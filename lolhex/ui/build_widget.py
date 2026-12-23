"""主窗口和游戏详情共用的流派标签、装备网格和提示。"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QTabBar, QVBoxLayout, QWidget)

from ..data.playstyles import ItemEntry, SpecialPlay, item_metadata
from ..item_rules import early_items, base_item


def tooltip(entry):
    price = f" · {entry.price} 金币" if entry.price else ""
    return "<b>" + escape(entry.name + price) + "</b>" + (
        "<br>" + escape(entry.desc).replace("\n", "<br>") if entry.desc else "")


def _label(text):
    lab = QLabel()
    lab.setTextFormat(Qt.PlainText)
    lab.setText(text)
    lab.setWordWrap(True)
    lab.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return lab


class BuildWidget(QWidget):
    style_changed = Signal(str)

    def __init__(self, engine, compact=False):
        super().__init__()
        self.engine = engine
        self.compact = compact
        self._key = self._styles = self._tabs_key = None
        self._icons = []
        self._owned = frozenset()
        self._version = -1
        self._suggestion = None
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(5)
        self.tabs = QTabBar()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setElideMode(Qt.ElideNone)
        self.tabs.setFocusPolicy(Qt.NoFocus)
        self.tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.tabs.setStyleSheet("""
            QTabBar::tab {background:#232d3c;color:#d5dfed;padding:6px 9px;
                           border-radius:5px;margin-right:4px;font-size:12px}
            QTabBar::tab:hover {background:#35465b}
            QTabBar::tab:selected {background:#204b62;color:#aff2ff;font-weight:600}
        """)
        self.tabs.currentChanged.connect(self._activate)
        outer.addWidget(self.tabs)
        self.suggestion = QPushButton()
        self.suggestion.setFocusPolicy(Qt.NoFocus)
        self.suggestion.clicked.connect(self._accept)
        self.suggestion.hide()
        outer.addWidget(self.suggestion)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        self.scroll.setStyleSheet("QScrollArea{background:transparent;border:none}"
                                  "QScrollArea>QWidget>QWidget{background:transparent}")
        if compact:
            self.scroll.verticalScrollBar().setStyleSheet("""
                QScrollBar:vertical {background:#19232e;width:7px;border-radius:3px}
                QScrollBar::handle:vertical {background:#526880;min-height:24px;border-radius:3px}
                QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0}
                QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent}
            """)
        self.scroll.setMinimumHeight(100 if compact else 300)
        self._max_scroll_height = 305 if compact else 430
        self.scroll.setMaximumHeight(self._max_scroll_height)
        outer.addWidget(self.scroll)
        self.hide()

    def _accept(self):
        if self._suggestion is not None:
            self.tabs.setCurrentIndex(self._suggestion)

    def _activate(self, index):
        if index < 0 or not self._styles:
            return
        key = self.tabs.tabData(index)
        if self.engine.set_playstyle(key, self._styles.hero_id):
            self.render(self._styles, key, self._owned, self._suggested_key, self._tabs_key[1], self._connected)
            self.style_changed.emit(key)

    def render(self, styles, active_style_key=None, owned_items=(), suggested_style=None, show_win=True,
               live_connected=False):
        self._suggested_key, self._connected = suggested_style, live_connected
        if not styles or not styles.builds:
            self.hide()
            return
        self.setVisible(True)
        self._styles = styles
        build = styles.select(active_style_key)
        choices = styles.builds + styles.specials
        tabs_key = (styles, show_win)
        if self._tabs_key != tabs_key:
            self._tabs_key = tabs_key
            self.tabs.blockSignals(True)
            while self.tabs.count():
                self.tabs.removeTab(0)
            for row in choices:
                if isinstance(row, SpecialPlay):
                    title = "特殊 · " + row.name
                else:
                    title = row.name
                    if show_win and row.win_rate is not None:
                        title += f" 胜 {row.win_rate:.1%}"
                    if row.pick_rate is not None:
                        title += f" 热 {row.pick_rate:.1%}"
                    if row.low_sample:
                        title += " 样本少"
                i = self.tabs.addTab(title.replace("&", "&&"))
                self.tabs.setTabData(i, row.key)
            self.tabs.blockSignals(False)
        index = choices.index(build)
        if self.tabs.currentIndex() != index:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(index)
            self.tabs.blockSignals(False)
        self._suggestion = next((i for i, b in enumerate(choices)
                                 if b.key == suggested_style and i != index), None)
        self.suggestion.setVisible(self._suggestion is not None)
        if self._suggestion is not None:
            self.suggestion.setText("切换到 " + choices[self._suggestion].name)
        icons = self.engine.icons
        owned = frozenset(owned_items)
        early = early_items(build, owned) if live_connected else ()
        if self._key != (styles, build.key, early):
            self._key = styles, build.key, early
            self._icons.clear()
            self._fill(styles, build, early)
            self._version = -1
        version = getattr(icons, "version", 0)
        if self._version != version or self._owned != owned:
            self._owned = owned
            for label, entry, kind in self._icons:
                path = None
                if icons:
                    path = (icons.external(kind, entry.id, entry.icon_path) if hasattr(icons, "external")
                            else icons.local(kind, str(entry.id), None))
                pix = QPixmap(path) if path else QPixmap()
                if pix.isNull():
                    label.setText(entry.name[:2])
                else:
                    label.setPixmap(pix.scaled(label.width()-4, label.height()-4,
                                               Qt.KeepAspectRatio, Qt.SmoothTransformation))
                have = kind == "item" and any(base_item(i) == base_item(entry.id) for i in owned)
                label.mark.setVisible(have)
                label.setToolTip(tooltip(entry) + ("<br>✓ 已拥有" if have else ""))
            self._version = version  # 绘制途中如有后台下载完成，下一帧仍会补图。

    def fit_height(self, available):
        if self.scroll.widget() is not None:
            target = min(available, max(110, self.scroll.widget().sizeHint().height() + 4))
            if self.scroll.minimumHeight() != target:
                self.scroll.setFixedHeight(target)

    def _fill(self, styles, build, early):
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(6)

        def row(name, entries, kind="item", arrows=False, note=None):
            if not entries:
                return
            line = QHBoxLayout()
            line.setSpacing(3 if self.compact else 6)
            title = QLabel(name)
            title.setFixedWidth(56 if self.compact else 78)
            line.addWidget(title)
            size = 32 if self.compact else 39
            for i, entry in enumerate(entries[:6]):
                if i and arrows:
                    line.addWidget(QLabel("→"))
                label = QLabel()
                label.setAlignment(Qt.AlignCenter)
                label.setFixedSize(size, size)
                label.setStyleSheet("background:#212c3a;color:#c9d6ea;border:1px solid #415269;border-radius:4px")
                label.setToolTip(tooltip(entry))
                label.setAccessibleName(entry.name)
                label.mark = QLabel("✓", label)
                label.mark.setGeometry(0, 0, size, size)
                label.mark.setAlignment(Qt.AlignCenter)
                label.mark.setStyleSheet("background:rgba(8,27,32,125);color:#82ffad;font:bold 21px;border:none")
                label.mark.setAttribute(Qt.WA_TransparentForMouseEvents)
                self._icons.append((label, entry, kind))
                line.addWidget(label)
            if note:
                line.addWidget(_label(note), 1)
            else:
                line.addStretch(1)
            layout.addLayout(line)

        if early:
            for iid in early:
                meta = item_metadata().get(str(iid), {})
                item = next((e for e in build.items if e.id == iid), None)
                entry = item or ItemEntry(iid, meta.get("name", str(iid)), price=meta.get("total"))
                row("早买小件" if iid == 3070 else "尽早叠层", (entry,), note="回家先买 " + entry.name)
        row("召唤师", styles.summoners, "spell")
        if isinstance(build, SpecialPlay):
            layout.addWidget(_label(build.summary))
            if build.required_augments:
                required = _label("必备海克斯  " + "、".join(build.required_augments))
                required.setStyleSheet("color:#ffdc87;background:#372f22;padding:5px;border-radius:4px")
                layout.addWidget(required)
            if build.priority_augments:
                layout.addWidget(_label("优先选择  " + "、".join(build.priority_augments)))
            row("推荐装备", build.items)
        else:
            skills = [k for k in build.skill_order.upper() if k in "QWE"]
            if skills:
                layout.addWidget(_label("加点    " + "  ·  ".join(a + " " + b for a, b in zip("主副升", skills))))
            row("出门装", build.starter)
            row("核心三件", build.core, arrows=True)
            # 站点常给五件成装和一双鞋。保持鞋子独立展示，不再猜测第六件成装。
            complete = len(build.items) >= 6
            if build.source == "fallback":
                row("常出参考", build.items)
            else:
                row("六件参考" if complete else "推荐装备", build.items)
            row("鞋子", build.boots)
        source = "本地统计" if styles.source == "fallback" else styles.source
        caption = _label(" · ".join(filter(None, (source, styles.version, styles.data_date))))
        caption.setStyleSheet("color:#8fa4bd;font-size:11px")
        layout.addWidget(caption)
        layout.addStretch(1)
        self.scroll.setWidget(content)
        if self.compact:
            self.fit_height(self._max_scroll_height)
        self.scroll.verticalScrollBar().setValue(0)
