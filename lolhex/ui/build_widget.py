"""主窗口和游戏详情共用的流派标签、装备网格和提示。"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QTabBar, QVBoxLayout, QWidget)

from .. import archmage
from ..data.playstyles import ItemEntry, SpecialPlay, item_metadata
from ..item_rules import SPELLBLADE, augment_bonus_items, base_item, conflicting_owned, early_items, stat_warnings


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
    layout_changed = Signal()

    def __init__(self, engine, compact=False, *, embedded=False):
        super().__init__()
        self.engine = engine
        self.compact = compact
        self._key = self._styles = self._tabs_key = None
        self._icons = []
        self._pixmaps = {}
        self._owned = ()
        self._version = -1
        self._icon_version = None
        self._suggestion = None
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed if compact else QSizePolicy.Minimum)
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
        if compact:
            self.tabs.setStyleSheet(self.tabs.styleSheet().replace("6px 9px", "5px 5px") + """
                QTabBar QToolButton {background:#1b2738;color:#c1d3ed;border:1px solid #354760;border-radius:3px}
                QTabBar QToolButton:hover {background:#304762}
                QTabBar QToolButton:disabled {background:#17212f;color:#64758c}
            """)
        self.tabs.currentChanged.connect(self._activate)
        bar = QHBoxLayout()
        bar.addWidget(self.tabs, 1)
        if compact:
            # 仅使用详情窗口内的子控件，不弹出会抢走游戏前台的菜单。
            self.all_styles = QPushButton("全部 / 特殊")
            self.all_styles.setCheckable(True)
            self.all_styles.setFocusPolicy(Qt.NoFocus)
            self.all_styles.setFixedWidth(98)
            self.all_styles.setStyleSheet("QPushButton{background:#223247;color:#ffdc87;border-radius:5px;padding:4px}"
                                         "QPushButton:checked{background:#395371}")
            self.all_styles.toggled.connect(self._show_styles)
            bar.addWidget(self.all_styles)
        else:
            self.tabs.setStyleSheet("QTabBar::tab{background:#f0f4fa;color:#354865;padding:6px 9px;"
                                    "border-radius:6px;margin-right:4px}QTabBar::tab:hover{background:#e1ebfb}"
                                    "QTabBar::tab:selected{background:#dceaff;color:#174da1;font-weight:600}")
        outer.addLayout(bar)
        if compact:
            self.style_picker = QWidget()
            self.style_picker.hide()
            self.style_grid = QGridLayout(self.style_picker)
            self.style_grid.setContentsMargins(0, 0, 0, 0)
            self.style_grid.setSpacing(4)
            self.style_buttons = []
            outer.addWidget(self.style_picker)
        self.summary = _label("")
        self.summary.setStyleSheet("color:" + ("#e7c35a" if compact else "#9a6b00") + ";font-size:12px")
        self.summary.hide()
        outer.addWidget(self.summary)
        self.stat_notice = _label("")
        self.stat_notice.setStyleSheet("color:" + ("#ffd58a" if compact else "#895100") + ";font-size:12px")
        self.stat_notice.hide()
        outer.addWidget(self.stat_notice)
        self.suggestion = QPushButton()
        self.suggestion.setFocusPolicy(Qt.NoFocus)
        self.suggestion.clicked.connect(self._accept)
        self.suggestion.hide()
        self.ignore = QPushButton("忽略")
        self.ignore.setFocusPolicy(Qt.NoFocus)
        self.ignore.clicked.connect(self._ignore)
        self.ignore.hide()
        self._ignored = None
        self.suggestion_row = QWidget()
        self.suggestion_row.hide()
        suggestion_row = QHBoxLayout(self.suggestion_row)
        suggestion_row.setContentsMargins(0, 0, 0, 0)
        suggestion_row.addWidget(self.suggestion, 1)
        suggestion_row.addWidget(self.ignore)
        outer.addWidget(self.suggestion_row)
        self.content = self.scroll = None
        if compact and not embedded:
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.scroll.setFocusPolicy(Qt.NoFocus)
            self.scroll.setStyleSheet("QScrollArea{background:transparent;border:none}"
                                      "QScrollArea>QWidget>QWidget{background:transparent}")
            self.scroll.verticalScrollBar().setStyleSheet("""
                QScrollBar:vertical {background:#19232e;width:7px;border-radius:3px}
                QScrollBar::handle:vertical {background:#526880;min-height:24px;border-radius:3px}
                QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0}
                QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent}
            """)
            self._max_scroll_height = 305
            self.scroll.setMinimumHeight(100)
            self.scroll.setMaximumHeight(self._max_scroll_height)
            outer.addWidget(self.scroll)
        self.hide()

    def _show_styles(self, opened):
        self.all_styles.setText("收起流派" if opened else "全部 / 特殊")
        self.style_picker.setVisible(opened)
        self._sync_size()
        self.layout_changed.emit()

    def _populate_styles(self, titles, regular_count):
        for button in self.style_buttons:
            self.style_grid.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.style_buttons.clear()
        for i, title in enumerate(titles):
            button = QPushButton()
            button.setFocusPolicy(Qt.NoFocus)
            button.setCheckable(True)
            button.setAccessibleName(title)
            button.setToolTip(title)
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            button.setFixedHeight(26)
            color = "#ffdc87" if i >= regular_count else "#dce7f6"
            button.setStyleSheet("QPushButton{background:#233247;border:1px solid #3b4d65;border-radius:12px;"
                                 f"color:{color};padding:0}}" "QPushButton:checked{border-color:#72c7d8;background:#204b62}")
            # 按钮将 & 解释成助记键，按原始名称量宽后仅转义一次。
            short = button.fontMetrics().elidedText(title, Qt.ElideRight, 144)
            button.setText(short.replace("&", "&&"))
            button.clicked.connect(lambda _, index=i: self._pick_style(index))
            self.style_grid.addWidget(button, i // 2, i % 2)
            self.style_buttons.append(button)

    def _pick_style(self, index):
        self.all_styles.setChecked(False)
        self.tabs.setCurrentIndex(index)
        self.style_buttons[index].setChecked(True)

    def _sync_size(self):
        self.layout().activate()
        if not self.scroll and self.content:
            # 主窗口由攻略页统一滚动，不能把多行装备压进剩余的可视高度。
            self.content.layout().activate()
            height = max(self.layout().minimumSize().height(), self.heightForWidth(self.width()))
            if self.minimumHeight() != height:
                self.setMinimumHeight(height)
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.scroll and event.oldSize().width() != event.size().width():
            self._sync_size()

    def _ignore(self):
        self._ignored = (self._styles.hero_id, self._suggested_key)
        self.suggestion.hide()
        self.ignore.hide()
        self.suggestion_row.hide()
        self._sync_size()
        self.layout_changed.emit()

    def suggestion_ignored(self, hero_id, suggested_style):
        if self._ignored != (hero_id, suggested_style):
            self._ignored = None
        return self._ignored is not None

    def _accept(self):
        if self._suggestion is not None:
            self.tabs.setCurrentIndex(self._suggestion)

    def _activate(self, index):
        if index < 0 or not self._styles:
            return
        key = self.tabs.tabData(index)
        if self.engine.set_playstyle(key, self._styles.hero_id):
            self.render(self._styles, key, self._owned, self._suggested_key, self._tabs_key[1], self._connected,
                        self._ability_levels, self._ability_haste, self._picked_augments,
                        self._suggested_reason, self._suggested_detail, self._augment_names,
                        self._crit_chance, self._own_stats, self._fractional_crit_seen)
            self.style_changed.emit(key)

    def render(self, styles, active_style_key=None, owned_items=(), suggested_style=None, show_win=True,
               live_connected=False, ability_levels=None, ability_haste=None, picked_augments=(),
               suggested_reason=None, suggested_detail="", augment_names=None, crit_chance=None, own_stats=True,
               fractional_crit_seen=False):
        self._suggested_key, self._connected = suggested_style, live_connected
        self._suggested_reason, self._suggested_detail = suggested_reason, suggested_detail
        self._augment_names = augment_names
        self._own_stats = live_connected and own_stats
        self._ability_levels = ability_levels if self._own_stats else None
        self._ability_haste = ability_haste if self._own_stats else None
        self._crit_chance = crit_chance if self._own_stats else None
        self._fractional_crit_seen = self._own_stats and fractional_crit_seen
        self._picked_augments = tuple(str(aid) for aid in picked_augments or ())
        if not styles or not styles.builds:
            self.hide()
            return
        self.setVisible(True)
        if self.compact and self._styles and styles.hero_id != self._styles.hero_id:
            self.all_styles.setChecked(False)
        self._styles = styles
        build = styles.select(active_style_key)
        owned = tuple(sorted(owned_items or ()))
        details = []
        if self.compact and not isinstance(build, SpecialPlay):
            if build.pick_rate is not None:
                details.append(f"热度 {build.pick_rate:.1%}")
            if build.low_sample:
                details.append("样本少")
        self.summary.setText(" · ".join(details))
        self.summary.setVisible(bool(details))
        choices = styles.builds + styles.specials
        tabs_key = (styles, show_win)
        if self._tabs_key != tabs_key:
            self._tabs_key = tabs_key
            self.tabs.blockSignals(True)
            while self.tabs.count():
                self.tabs.removeTab(0)
            titles = []
            for row in choices:
                if isinstance(row, SpecialPlay):
                    title = ("特殊·" if self.compact else "特殊 · ") + row.name
                else:
                    title = row.name
                    if show_win and row.win_rate is not None:
                        title += f" {row.win_rate:.0%}" if self.compact else f" 胜 {row.win_rate:.1%}"
                    if not self.compact and row.pick_rate is not None:
                        title += f" 热 {row.pick_rate:.1%}"
                    if not self.compact and row.low_sample:
                        title += " 样本少"
                titles.append(title)
                i = self.tabs.addTab(title.replace("&", "&&"))
                self.tabs.setTabData(i, row.key)
            self.tabs.blockSignals(False)
            if self.compact:
                self._populate_styles(titles, len(styles.builds))
                visible = bool(styles.specials) or len(choices) > 3
                self.all_styles.setVisible(visible)
                if not visible:
                    self.all_styles.setChecked(False)
        index = choices.index(build)
        if self.compact:
            for i, button in enumerate(self.style_buttons):
                button.setChecked(i == index)
        if self.tabs.currentIndex() != index:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(index)
            self.tabs.blockSignals(False)
        self._suggestion = next((i for i, b in enumerate(choices)
                                 if b.key == suggested_style and i != index and not isinstance(build, SpecialPlay)), None)
        if self.suggestion_ignored(styles.hero_id, suggested_style):
            self._suggestion = None
        self.suggestion_row.setVisible(self._suggestion is not None)
        self.suggestion.setVisible(self._suggestion is not None)
        self.ignore.setVisible(self._suggestion is not None)
        if self._suggestion is not None:
            reason = {"augment_special": f"已选「{suggested_detail}」",
                      "augment_flow": f"已选「{suggested_detail}」更契合"}.get(suggested_reason, "已购装备更契合")
            title = reason + " · 切到" + choices[self._suggestion].name
            self.suggestion.setToolTip(title)
            short = self.suggestion.fontMetrics().elidedText(title, Qt.ElideRight, 235 if self.compact else 430)
            self.suggestion.setText(short.replace("&", "&&"))
        icons = self.engine.icons
        metadata = item_metadata(self.engine.store) if self._own_stats or self._picked_augments else {}
        notice = "\n".join(stat_warnings(self._crit_chance, self._ability_haste, owned, metadata,
                                         self._picked_augments, self._fractional_crit_seen))
        notice_changed = notice != self.stat_notice.text()
        if notice_changed:
            self.stat_notice.setText(notice)
            self.stat_notice.setVisible(bool(notice))
        early = early_items(build, owned) if live_connected else ()
        bonus = (augment_bonus_items(self._picked_augments, owned, build, metadata,
                                     augment_names) if self._picked_augments else ())
        early = tuple(i for i in early if all(base_item(i) != base_item(b.id) for b in bonus))
        if self._key != (styles, build.key, early, bonus):
            self._key = styles, build.key, early, bonus
            self._icons.clear()
            self._fill(styles, build, early, bonus)
            self._version = -1
        if self._loop_plan:
            # 急速随装备与增益变化，只刷新文本，不重建装备行或重置滚动位置。
            status = self._loop_plan.live_status(
                self._ability_levels, self._ability_haste,
                has_purist_mage=archmage.PURIST_MAGE_ID in self._picked_augments)
            if self._loop_live.text() != status:
                self._loop_live.setText(status)
                self._loop_live.setVisible(bool(status))
                self.content.layout().activate()
                if self.scroll:
                    self.fit_height(self._max_scroll_height)
        version = getattr(icons, "version", 0)
        if self._icon_version != version:
            self._pixmaps.clear()
            self._icon_version = version
        refresh = self._version != version
        if refresh or self._owned != owned or getattr(self, "_show_conflicts", False) != self._own_stats:
            self._owned = owned
            self._show_conflicts = self._own_stats
            have_ids = {base_item(i) for i in owned}
            for label, entry, kind in self._icons:
                if refresh:
                    self._paint_icon(icons, label, entry, kind)
                have = kind == "item" and base_item(entry.id) in have_ids
                conflict = (conflicting_owned(entry.id, owned, metadata)
                            if self._own_stats and kind == "item" and not have else None)
                if getattr(label, "_owned", None) == have and getattr(label, "_conflict", None) == conflict:
                    continue
                label._owned = have
                label._conflict = conflict
                if conflict:
                    spellblade = base_item(entry.id) in SPELLBLADE
                    label.mark.setText("不叠加" if spellblade else "互斥")
                    label.mark.setAlignment(Qt.AlignBottom | Qt.AlignHCenter)
                    label.mark.setStyleSheet("background:rgba(34,38,45,185);color:#ffe2ce;"
                                             "font:bold 10px;border:none;padding-bottom:2px")
                elif have:
                    label.mark.setText("✓")
                    label.mark.setAlignment(Qt.AlignCenter)
                    label.mark.setStyleSheet("background:rgba(8,27,32,125);color:#82ffad;font:bold 21px;border:none")
                label.mark.setVisible(have or bool(conflict))
                tip = tooltip(entry) + ("<br>✓ 已拥有" if have else "")
                if conflict:
                    suffix = "咒刃被动不叠加" if spellblade else "互斥（无法同时购买）"
                    tip += f"<br>与已购「{escape(conflict)}」{suffix}"
                label.setToolTip(f'<table width="240"><tr><td>{tip}</td></tr></table>' if self.compact else tip)
            self._version = version  # 绘制途中如有后台下载完成，下一帧仍会补图。

        if not self.scroll or notice_changed:
            self._sync_size()
        if notice_changed and self.compact:
            self.layout_changed.emit()

    def _paint_icon(self, icons, label, entry, kind):
        path = None
        if icons:
            path = (icons.external(kind, entry.id, entry.icon_path) if hasattr(icons, "external")
                    else icons.local(kind, str(entry.id), None))
        key = path, label.width()
        pix = self._pixmaps.get(key)
        if pix is None and path:
            raw = QPixmap(path)
            if not raw.isNull():
                pix = raw.scaled(label.width()-4, label.height()-4, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                if len(self._pixmaps) >= 256:
                    self._pixmaps.pop(next(iter(self._pixmaps)))
                self._pixmaps[key] = pix
        if pix is None:
            label.setText(entry.name[:2])
        else:
            label.setPixmap(pix)

    def fit_height(self, available):
        if self.scroll and self.scroll.widget() is not None:
            target = min(available, max(110, self.scroll.widget().sizeHint().height() + 4))
            if self.scroll.minimumHeight() != target:
                self.scroll.setFixedHeight(target)

    def _fill(self, styles, build, early, bonus):
        self._loop_plan = self._loop_live = None
        content = QWidget()
        content.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(6)
        if self.compact:
            icon_style = ("QLabel{background:#212c3a;color:#c9d6ea;border:1px solid #415269;border-radius:4px}"
                          "QToolTip{background:#111d2d;color:#eff6ff;border:1px solid #536788;padding:6px}")
        else:
            icon_style = "QLabel{background:#eef3fb;color:#304669;border:1px solid #cbd7e7;border-radius:4px}"

        def row(name, entries, kind="item", arrows=False, note=None):
            if not entries:
                return
            container = QWidget()
            container.setObjectName("buildRow")
            container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            line = QHBoxLayout(container)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(3 if self.compact else 6)
            title = QLabel(name)
            title.setFixedWidth(56 if self.compact else 78)
            line.addWidget(title)
            size = 32 if self.compact else 39
            container.setMinimumHeight(size)
            for i, entry in enumerate(entries[:6]):
                if i and arrows:
                    line.addWidget(QLabel("→"))
                label = QLabel()
                label.setAlignment(Qt.AlignCenter)
                label.setFixedSize(size, size)
                label.setStyleSheet(icon_style)
                label.setAccessibleName(entry.name)
                label.mark = QLabel("✓", label)
                label.mark.setGeometry(0, 0, size, size)
                label.mark.setAttribute(Qt.WA_TransparentForMouseEvents)
                self._icons.append((label, entry, kind))
                line.addWidget(label)
            if note:
                line.addWidget(_label(note), 1)
            else:
                line.addStretch(1)
            layout.addWidget(container)

        for b in bonus:
            entry = next((e for e in build.items if e.id == b.id), None) or ItemEntry(b.id, b.name, price=b.price)
            row("海克斯装", (entry,), note=f"已选「{b.augment_name}」建议补 {b.name}")
        if early:
            for iid in early:
                meta = item_metadata(self.engine.store).get(str(iid), {})
                item = next((e for e in build.items if e.id == iid), None)
                entry = item or ItemEntry(iid, meta.get("name", str(iid)), price=meta.get("total"))
                row("早买小件" if iid == 3070 else "尽早叠层", (entry,), note="回家先买 " + entry.name)
        row("召唤师", styles.summoners, "spell")
        if isinstance(build, SpecialPlay):
            layout.addWidget(_label(build.summary))
            if build.archmage_loop:
                layout.addWidget(_label("大法师循环  " + " ⇄ ".join(build.archmage_loop)))
                self._loop_plan = archmage.plan(styles.hero_id, build.archmage_loop,
                                                getattr(self.engine.store, "spell_cooldowns", {}))
                if self._loop_plan:
                    guide = _label(self._loop_plan.recommendation)
                    guide.setStyleSheet("color:#98e5fa" if self.compact else "color:#185486")
                    layout.addWidget(guide)
                    if self._loop_plan.warning:
                        warning = _label(self._loop_plan.warning)
                        warning.setStyleSheet("color:#ffcd88" if self.compact else "color:#934209")
                        layout.addWidget(warning)
                    self._loop_live = _label("")
                    self._loop_live.setStyleSheet("color:#e1eafe" if self.compact else "color:#223b5b")
                    self._loop_live.hide()
                    layout.addWidget(self._loop_live)
            if build.required_augments:
                required = _label("必备海克斯  " + "、".join(build.required_augments))
                required.setStyleSheet(("color:#ffdc87;background:#372f22" if self.compact else
                                         "color:#825100;background:#fff3d5") + ";padding:5px;border-radius:4px")
                layout.addWidget(required)
            if build.priority_augments:
                layout.addWidget(_label("优先选择  " + "、".join(build.priority_augments)))
            row("推荐装备", build.items)
        else:
            skills = [k for k in build.skill_order.upper() if k in "QWE"]
            if skills:
                skill = _label("加点    " + "  ·  ".join(a + " " + b for a, b in zip("主副升", skills)))
                skill.setObjectName("buildRow")
                skill.setMinimumHeight(skill.fontMetrics().height() + 2)
                layout.addWidget(skill)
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
        caption.setStyleSheet("color:" + ("#aabbd3" if self.compact else "#526681") + ";font-size:11px")
        layout.addWidget(caption)
        layout.addStretch(1)
        layout.activate()
        content.setMinimumHeight(layout.minimumSize().height())
        if self.scroll:
            self.scroll.setWidget(content)
            self.fit_height(self._max_scroll_height)
        else:
            if self.content:
                self.layout().removeWidget(self.content)
                self.content.hide()
                self.content.deleteLater()
            self.layout().addWidget(content)
            content.show()
        self.content = content
