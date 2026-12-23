"""单局状态仅在引擎锁内推进，只向界面发布不可变摘要。"""
from collections import Counter
from dataclasses import dataclass, replace
from uuid import uuid4

from .item_rules import base_item, legendary_items, suggest


@dataclass(frozen=True, slots=True)
class MatchSnapshot:
    session_id: str
    owned_items: tuple[int, ...] = ()
    gold: float = 0.
    is_dead: bool = False
    game_time: float = 0.
    level: int = 0
    game_mode: str = ""
    purchased_after_first_offer: bool = False
    death_event_seq: int = 0
    suggested_style: str | None = None
    first_legendary: int | None = None
    live_connected: bool = False
    lcu_connected: bool = False

    def __deepcopy__(self, memo):
        return self


class MatchSession:
    def __init__(self):
        self.session_id = uuid4().hex
        self.snapshot = MatchSnapshot(self.session_id)
        self._first_closed = False
        self._first_legendary = None
        self._baseline = None
        self._pending = Counter()
        self._suggestion = None
        self._last_dead = None

    def first_offer_closed(self):
        if not self._first_closed:
            self._first_closed = True
            if self.snapshot.live_connected:
                self._baseline = Counter(self.snapshot.owned_items)

    def set_lcu(self, connected):
        self.snapshot = replace(self.snapshot, lcu_connected=connected)
        return self.snapshot

    def update(self, session_id, sample, metadata, styles=None, active=None):
        if session_id != self.session_id:
            return self.snapshot
        prev = self.snapshot
        if sample is None:
            self._pending = Counter()
            self._suggestion = None
            self._baseline = None
            self._last_dead = None
            self.snapshot = MatchSnapshot(self.session_id, death_event_seq=prev.death_event_seq,
                                          purchased_after_first_offer=prev.purchased_after_first_offer)
            return self.snapshot
        purchased = prev.purchased_after_first_offer
        if self._first_closed and not purchased:
            inventory = Counter(sample.items)
            if self._baseline is None:
                # 首卡结束时尚未连上，第一帧只能建立基线。
                self._baseline = inventory
            added = inventory - self._baseline
            purchased = bool(self._pending & added)
            self._pending = added
        deaths = prev.death_event_seq + int(self._last_dead is False and sample.is_dead)
        self._last_dead = sample.is_dead
        legendary = legendary_items(sample.items, metadata, styles)
        # 换槽、升级或短暂断线不改变首件。卖出或撤销后重新按现有槽位选择。
        first = base_item(self._first_legendary)
        self._first_legendary = next((i for i in sample.items if base_item(i) == first),
                                     legendary[0] if legendary else None)
        candidate = suggest(styles, active, legendary)
        confirmed = candidate if candidate == self._suggestion else None
        self._suggestion = candidate
        self.snapshot = MatchSnapshot(
            self.session_id, owned_items=sample.items, gold=sample.gold, is_dead=sample.is_dead,
            game_time=sample.game_time, level=sample.level, game_mode=sample.game_mode,
            purchased_after_first_offer=purchased, death_event_seq=deaths, suggested_style=confirmed,
            first_legendary=self._first_legendary, live_connected=True)
        return self.snapshot
