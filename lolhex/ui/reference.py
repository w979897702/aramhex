"""按需渲染本地梯度、海克斯说明和个人复盘，不请求额外接口。"""
from collections import ChainMap
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget, QTextBrowser)

from .. import history, recommend
from ..data.playstyles import item_metadata
from ..engine import rank_grade

ROLES = {"tank": "坦克", "fighter": "战士", "mage": "法师", "marksman": "射手",
         "assassin": "刺客", "support": "辅助"}
RARITIES = {"silver": "白银", "gold": "黄金", "prismatic": "棱彩"}


def _table():
    table = QTableWidget()
    table.verticalHeader().hide()
    table.horizontalHeader().setHighlightSections(False)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.setStyleSheet("QTableWidget{background:white;alternate-background-color:#f5f8fc;"
                        "border:1px solid #e0e7ef;selection-background-color:#dceaff;selection-color:#15418b}"
                        "QHeaderView::section{background:#eef3fa;color:#435572;border:none;padding:6px}")
    table.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
    return table


class _RankCell(QTableWidgetItem):
    def __lt__(self, other):
        return self.data(Qt.UserRole + 1) < other.data(Qt.UserRole + 1)


def _fill(table, headers, rows, ranks=None):
    table.setUpdatesEnabled(False)
    try:
        table.setSortingEnabled(False)
        table.clearContents()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        header = table.horizontalHeader()
        numeric = {"样本": "games", "胜率": "win", "全英雄胜率": "win", "排名 / 梯度": "rank"}
        for c, name in enumerate(headers):
            header.setSectionResizeMode(c, QHeaderView.Stretch if name in ("英雄", "定位", "海克斯", "流派")
                                        else QHeaderView.ResizeToContents)
        table.setRowCount(len(rows))
        for r, (key, *values) in enumerate(rows):
            for c, value in enumerate(values):
                if ranks is not None and headers[c] in numeric:
                    cell = _RankCell(value)
                    field = numeric[headers[c]]
                    number = ranks.get(key, {}).get(field)
                    cell.setData(Qt.UserRole + 1, number if number is not None else (10**6 if field == "rank" else -1))
                else:
                    cell = QTableWidgetItem(value)
                cell.setData(Qt.UserRole, key)
                cell.setToolTip(value)
                table.setItem(r, c, cell)
        if ranks is not None:
            table.setSortingEnabled(True)
        if rows:
            table.selectRow(0)
        table.scrollToTop()
    finally:
        table.setUpdatesEnabled(True)


def _note():
    label = QLabel()
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def _rate(row):
    return f"{row['win']:.1%}" if row.get("win") is not None else "—"


def hero_rows(store, query, role):
    ranks = store.ranks.get("heroes") or {}
    rows = []
    for hid, hero in store.heroes.items():
        roles = hero.get("roles") or []
        if role and role not in roles:
            continue
        if query and not any(query in term.casefold() for term in store.hero_terms(hid)):
            continue
        info = ranks.get(hid, {})
        rank = info.get("rank")
        grade = rank_grade(rank, len(ranks)) if rank and rank <= len(ranks) else None
        rows.append((hid, f"{rank} · {grade}" if grade else "—", hero.get("name", hid),
                     " / ".join(ROLES[r] for r in roles if r in ROLES), _rate(info), str(info.get("games", "—"))))
    return sorted(rows, key=lambda row: ranks.get(row[0], {}).get("rank") or 10**6)


def augment_rows(store, query, rarity):
    ranks = store.ranks.get("augments") or {}
    rows = []
    for aid, meta in store.augments.items():
        tier = meta.get("rarity")
        if rarity and rarity != tier:
            continue
        name = recommend.augment_name(store, aid)
        if query and query not in (name + " " + (meta.get("desc") or "")).casefold():
            continue
        info = ranks.get(aid, {})
        rows.append((aid, name, RARITIES.get(tier, "—"), _rate(info), str(info.get("games", "—"))))
    return sorted(rows, key=lambda row: -(ranks.get(row[0], {}).get("games") or 0))


def suitable_heroes(store, aid):
    if not getattr(store, "dataset", None):
        return ""
    heroes, combos = store.dataset.table(store.effective_band())
    ranking = []
    for hid, choices in combos.items():
        pair = choices.get(aid)
        base = heroes.get(hid, {}).get("win_rate")
        if not pair or base is None or pair.get("low_sample") or pair["games"] < 1000:
            continue
        delta = pair["win_rate"] - base
        if delta > 0:
            ranking.append((delta, store.heroes.get(hid, {}).get("name") or hid))
    return "、".join(name for _, name in sorted(ranking, reverse=True)[:5])


class ReferencePage(QWidget):
    hero_clicked = Signal(str)

    def __init__(self, store):
        super().__init__()
        self.store = store
        self._revision = None
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems(["英雄梯度", "海克斯图鉴"])
        self.filter = QComboBox()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        bar.addWidget(self.kind)
        bar.addWidget(self.filter)
        bar.addWidget(self.search, 1)
        layout.addLayout(bar)
        self.caption = _note()
        layout.addWidget(self.caption)
        self.table = _table()
        layout.addWidget(self.table, 1)
        self.detail = QTextBrowser()
        self.detail.setMaximumHeight(122)
        self.detail.setStyleSheet("background:#f2f6fc;color:#354865;border:none;padding:4px;border-radius:5px")
        layout.addWidget(self.detail)
        self.table.cellClicked.connect(self._open)
        self.table.currentCellChanged.connect(self._detail)
        self.kind.currentIndexChanged.connect(self._mode)
        self.search.textChanged.connect(self._populate)
        self.filter.currentIndexChanged.connect(self._populate)
        self._mode(0)

    def _open(self, row, col):
        if not self.kind.currentIndex():
            self.hero_clicked.emit(self.table.item(row, col).data(Qt.UserRole))

    def show_builds(self, engine, hid):
        styles = (engine.hero_panel(hid) or {}).get("playstyles")
        lines = [self.store.heroes[hid]["name"] + " · 出装参考"]
        if styles:
            for row in styles.builds + styles.specials:
                lines.append(row.name + "　" + " → ".join(item.name for item in row.items))
        else:
            lines.append("暂未加载出装资料，请稍后再试")
        self.detail.setPlainText("\n".join(lines))
        self.detail.show()

    def _mode(self, index):
        self.table.horizontalHeader().setSortIndicator(3 if index else 0,
                                                        Qt.DescendingOrder if index else Qt.AscendingOrder)
        self.filter.blockSignals(True)
        self.filter.clear()
        self.filter.addItem("全部稀有度" if index else "全部定位", "")
        for key, label in (RARITIES if index else ROLES).items():
            self.filter.addItem(label, key)
        self.filter.blockSignals(False)
        self.search.setPlaceholderText("搜索海克斯名称或效果" if index else "搜索英雄名称、称号或拼音")
        self.search.clear()
        self._revision = None
        if self.isVisible():
            self.refresh()

    def refresh(self):
        rev = (id(self.store.ranks), id(self.store.static))
        if self._revision != rev:
            self._revision = rev
            self._populate()

    def _populate(self):
        index = self.kind.currentIndex()
        args = self.store, self.search.text().strip().casefold(), self.filter.currentData()
        rows = augment_rows(*args) if index else hero_rows(*args)
        note = "局末持有统计，仅供参考" if index else "点击英雄查看出装与加点"
        source = self.store.label() if hasattr(self.store, "label") else "本地统计"
        self.caption.setText(f"{len(rows)} 条 · {source} · {note}")
        headers = ["海克斯", "稀有度", "全英雄胜率", "样本"] if index else ["排名 / 梯度", "英雄", "定位", "胜率", "样本"]
        self.table.blockSignals(True)
        _fill(self.table, headers, rows, self.store.ranks.get("augments" if index else "heroes") or {})
        self.table.blockSignals(False)
        self._detail(0 if rows else -1)

    def _detail(self, row, *_):
        if row < 0 or not self.kind.currentIndex():
            self.detail.hide()
            return
        aid = self.table.item(row, 0).data(Qt.UserRole)
        desc = self.store.augments[aid].get("desc") or "暂无效果说明"
        suitable = suitable_heroes(self.store, aid) or "暂无足量样本"
        self.detail.setPlainText(f"{recommend.augment_name(self.store, aid)} · {desc}\n适配参考（高于英雄基准）　{suitable}")
        self.detail.show()


class HistoryPage(QWidget):
    def __init__(self, engine):
        super().__init__()
        self.history = engine.history
        self.store = engine.store
        self._revision = -1
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.summary = _note()
        bar.addWidget(self.summary, 1)
        self.clear_button = QPushButton("清空记录")
        self.clear_button.clicked.connect(self._clear)
        bar.addWidget(self.clear_button)
        layout.addLayout(bar)
        self.table = _table()
        layout.addWidget(self.table, 1)
        self.detail = _note()
        layout.addWidget(self.detail)
        self.table.currentCellChanged.connect(self._detail)
        layout.addWidget(QLabel("仅保存在本机 · 最多 200 局 · 未知结果不计入胜率"))

    def _clear(self):
        if QMessageBox.question(self, "清空记录", "确定清空全部本机对局记录？清空后无法恢复。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.history.clear()
        self.refresh()

    def refresh(self):
        if self._revision == self.history.revision:
            return
        self._revision = self.history.revision
        self.rows = self.history.read()
        self.summary.setText("保存失败，请检查目录权限" if self.history.error else history.summary(self.rows))
        self.clear_button.setEnabled(bool(self.rows))
        values = []
        for i, row in enumerate(self.rows):
            result = {"Win": "胜利", "Lose": "失败", "unknown": "未知"}[row["result"]]
            name = self.store.heroes.get(row["hero_id"], {}).get("name") or row["hero_id"]
            minutes, seconds = divmod(row["duration"], 60)
            when = datetime.fromtimestamp(row["time"]).strftime("%m-%d %H:%M")
            values.append((i, when, name, result, row["style"] or "—", f"{minutes}:{seconds:02d}"))
        _fill(self.table, ["时间", "英雄", "结果", "流派", "时长"], values)
        self._detail(0 if values else -1)

    def _detail(self, row, *_):
        if row < 0 or row >= len(self.rows):
            self.detail.setText("暂无对局。开启局内读取后，完成一局即可在这里查看。")
            return
        match = self.rows[row]
        picks = "、".join(recommend.augment_name(self.store, i) for i in match["augments"])
        names = ChainMap(item_metadata(self.store), self.store.items)
        items = "、".join(names.get(str(i), {}).get("name") or str(i) for i in match["items"])
        self.detail.setText("已选海克斯　" + (picks or "未记录") + "\n局末装备　" + (items or "无"))
