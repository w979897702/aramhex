"""单局状态仅在引擎锁内推进，只向界面发布不可变摘要。"""
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from time import monotonic
from uuid import uuid4

from .item_rules import base_item, legendary_items, suggest, suggest_style


@dataclass(frozen=True, slots=True)
class MatchSnapshot:
    session_id: str
    owned_items: tuple[int, ...] = ()
    gold: float | None = None
    is_dead: bool = False
    game_time: float = 0.
    level: int = 0
    game_mode: str = ""
    purchased_after_first_offer: bool = False
    death_event_seq: int = 0
    suggested_style: str | None = None
    first_legendary: int | None = None
    enemies: tuple[tuple[str, tuple[int, ...]], ...] = ()
    picked_augments: tuple[str, ...] = ()
    live_connected: bool = False
    lcu_connected: bool = False
    ability_levels: Mapping[str, int] | None = None
    ability_haste: float | None = None
    legendary: tuple[int, ...] = ()
    confirmed_equip: str | None = None
    suggested_reason: str | None = None
    suggested_detail: str = ""
    crit_chance: float | None = None
    enemy_scores: tuple[tuple[int, int] | None, ...] = ()
    fractional_crit_seen: bool = False

    def with_suggestion(self, styles, active, names=None):
        hint = suggest_style(styles, active, self.legendary, self.picked_augments, names)
        # 重算已选海克斯不能算作第二帧背包，也不能越过待确认的大件建议。
        if hint and hint.reason_kind == "equip" and hint.style_key != self.confirmed_equip:
            hint = None
        return replace(self, suggested_style=hint.style_key if hint else None,
                       suggested_reason=hint.reason_kind if hint else None,
                       suggested_detail=hint.detail if hint else "")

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
        self._styles = self._active = None
        self._last_dead = None
        self._last_live = 0.
        self._seen_levels = set()
        self.hot_scan_until = 0.

    def _set_picks(self, picks):
        self.snapshot = replace(self.snapshot, picked_augments=picks).with_suggestion(self._styles, self._active)
        return self.snapshot

    def confirm_augment(self, aid):
        aid = str(aid)
        current = self.snapshot.picked_augments
        if aid.isascii() and aid.isdecimal() and len(aid) <= 9 and int(aid) and aid not in current:
            return self._set_picks(current + (aid,))
        return self.snapshot

    def remove_augment(self, aid):
        kept = tuple(i for i in self.snapshot.picked_augments if i != str(aid))
        return self._set_picks(kept)

    def clear_augments(self):
        return self._set_picks(())

    def first_offer_closed(self):
        # 每轮关卡都结束预热，只有首轮才建立买装基线。
        self.hot_scan_until = 0.
        if not self._first_closed:
            self._first_closed = True
            if self.snapshot.live_connected:
                self._baseline = Counter(self.snapshot.owned_items)

    def set_lcu(self, connected):
        self.snapshot = replace(self.snapshot, lcu_connected=connected)
        return self.snapshot

    def hero_changed(self):
        """更正英雄不代表另开一局。丢弃旧流派建议，下一批装备样本重新确认。"""
        self._suggestion = None
        self._styles = self._active = None
        self.snapshot = replace(self.snapshot, suggested_style=None, suggested_reason=None,
                                suggested_detail="", legendary=(), confirmed_equip=None)
        return self.snapshot

    def update(self, session_id, sample, metadata, styles=None, active=None, *, disabled=False):
        if session_id != self.session_id:
            return self.snapshot
        prev = self.snapshot
        self._styles, self._active = styles, active
        if sample is None:
            if disabled:
                self.hot_scan_until = 0.
            self._pending = Counter()
            self._suggestion = None
            if not disabled and prev.live_connected and monotonic() - self._last_live <= 2:
                # 单次断流仍保留背包和阵亡状态。连续断流、长时间未刷新或关闭开关则立即清理。
                self.snapshot = replace(prev, live_connected=False, confirmed_equip=None,
                                        ability_levels=None, ability_haste=None, crit_chance=None,
                                        enemy_scores=()).with_suggestion(styles, active)
                return self.snapshot
            self._baseline = None
            self._last_dead = None
            self.snapshot = MatchSnapshot(self.session_id, game_mode=prev.game_mode, picked_augments=prev.picked_augments,
                                          fractional_crit_seen=prev.fractional_crit_seen,
                                          death_event_seq=prev.death_event_seq,
                                          purchased_after_first_offer=prev.purchased_after_first_offer
                                          ).with_suggestion(styles, active)
            return self.snapshot
        now = monotonic()
        # 初次接入、断流后首帧仅建立基线，避免把已在该等级或已经存活误当作事件。
        if prev.live_connected and now - self._last_live <= 2:
            level_up = (sample.level in (3, 7, 11, 15) and prev.level < sample.level
                        and sample.level not in self._seen_levels)
            if level_up or (prev.is_dead and not sample.is_dead):
                self.hot_scan_until = now + 12.
        self._seen_levels.add(sample.level)
        self._last_live = now
        purchased = prev.purchased_after_first_offer
        if self._first_closed and not purchased:
            inventory = Counter(sample.items)
            if self._baseline is None:
                # 首卡结束时尚未连上，第一帧只能建立基线。
                self._baseline = inventory
            added = inventory - self._baseline
            stable = self._pending & added
            if stable:
                build = styles.select(active) if styles else None
                core = {base_item(i.id) for i in getattr(build, "core", ())}
                starter = {base_item(i.id) for i in getattr(build, "starter", ())} - {1001, 2003}
                bought = {base_item(i) for i in stable}
                ready = bool(starter & bought and starter <= {base_item(i) for i in inventory})
                purchased = sample.gold is None or sample.gold < 300 or bool(core & bought) or ready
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
        # 暴击率接近 1 时单位不明，不让该帧自己成为小数口径的证据。
        fractional = sample.crit_chance is not None and 0 < sample.crit_chance < .999
        self.snapshot = MatchSnapshot(
            self.session_id, owned_items=sample.items, gold=sample.gold, is_dead=sample.is_dead,
            game_time=sample.game_time, level=sample.level, game_mode=sample.game_mode or prev.game_mode,
            ability_levels=sample.ability_levels, ability_haste=sample.ability_haste,
            crit_chance=sample.crit_chance, enemy_scores=sample.enemy_scores,
            fractional_crit_seen=prev.fractional_crit_seen or fractional,
            enemies=sample.enemies, picked_augments=prev.picked_augments,
            purchased_after_first_offer=purchased, death_event_seq=deaths,
            legendary=legendary, confirmed_equip=confirmed, first_legendary=self._first_legendary,
            live_connected=True).with_suggestion(styles, active)
        return self.snapshot
