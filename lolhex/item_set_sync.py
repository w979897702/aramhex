"""商店配装同步。与 Engine 共用状态锁，所有本机写操作由单独的串行队列执行。"""
import time

from . import lcu
from .item_sets import block_fingerprints


class ItemSetSync:
    # ---------- 商店配装 ----------

    def _reset_item_sets(self):
        self._item_set_ticket = object()
        self._item_set_retries = {}
        self._item_set_suppressed = False
        self._item_set_last = None
        self._item_set_candidate = None
        self.state.update(item_set_status=None, item_set_ok=None)
        self._clear_import_coverage()

    def _clear_import_coverage(self):
        self._imported_playstyles = None
        self._imported_blocks = {}
        self.state.update(imported_hero_id=None,
                          imported_style_keys=frozenset(), imported_set_count=0, imported_styles={})

    def _auto_item_set_hero(self):
        """持锁核对选人身份，普通大厅、手选其他英雄或本人英雄未定时不写入。"""
        cs = self.state.get("champ_select")
        hid = self.state.get("hero_id")
        if (not self._stop.is_set() and self.settings.client_data_enabled and self.settings.item_set_auto_import
                and not self._item_set_suppressed and self.state["phase"] == "client" and self._mode_allowed()
                and not self._launch_until and not (cs and "session_id" in cs and not self._lcu)
                and cs and hid and cs.get("mine") == hid and hid in self.store.heroes):
            return hid
        return None

    def _item_set_tick(self):
        """复用观察线程的节拍，等待真实流派，离线时约一秒后允许使用本地统计。"""
        with self._lock:
            hid = self._auto_item_set_hero()
            if not hid or (self._item_set_pending and not self._item_set_pending.done()):
                return
            now = time.monotonic()
            failures, due = self._item_set_retries.get(hid, (0, 0))
            if failures >= 3 or now < due:
                return
            if not self._item_set_candidate or self._item_set_candidate[0] != hid:
                self._item_set_candidate = (hid, now)
            styles = self._current_playstyles(peek=bool(self.state.get("preview_hero_id")))
            if (not styles or styles.source == "fallback") and now - self._item_set_candidate[1] < .8:
                return
            # 流派是不可变数据类，直接按内容比较，后台换成真实数据时会再同步一次。
            if self._item_set_last == (hid, styles):
                return
            self._item_set_pending = self._item_set_pool.submit(self._import_item_sets, hid, self._item_set_ticket, True)
            return self._item_set_pending

    def _import_item_sets(self, hid, ticket, automatic=False):
        def can_write():
            with self._lock:
                if self._stop.is_set() or not self.settings.client_data_enabled:
                    return False
                if ticket is not self._item_set_ticket or self.state.get("hero_id") != hid:
                    return False
                if not automatic:
                    return True
                # 只放行选人最后一刻已经提交的本人任务，加载期不创建新任务。
                return self._auto_item_set_hero() == hid or (
                    self._launch_hero == hid and self._launch_until > time.monotonic()
                    and self.settings.item_set_auto_import and not self._item_set_suppressed and self._mode_allowed())

        if not can_write():
            return False, "选人读取已关闭或当前选人已变化"
        hero = self.store.heroes.get(hid)
        if not hero:
            return False, "请先选择英雄"
        with self._lock:
            styles = self._current_playstyles(peek=bool(self.state.get("preview_hero_id"))) if self.state["hero_id"] == hid else None
        if not styles:
            styles = (self.hero_panel(hid) or {}).get("playstyles")
        if not styles or styles.hero_id != hid:
            return False, "暂时没有该英雄的流派配装"
        with self._lock:
            if not can_write() or (automatic and self._item_set_last == (hid, styles)):
                return False, "已跳过重复或过期的配装"
            # 读取期间可能关掉开关或切换英雄，被撤销的任务不能占用去重记录。
            self._item_set_last = None
        ok, message = lcu.sync_item_sets(hid, hero["name"], styles, can_write=can_write)
        with self._lock:
            if can_write() and self.state["hero_id"] == hid:
                if ok:
                    if self.state["phase"] == "client" and (
                            self._launch_hero == hid or (self.state.get("champ_select") or {}).get("mine") == hid):
                        from .item_sets import imported_styles
                        names = imported_styles(hid, hero["name"], styles)
                        self._imported_playstyles = styles
                        self._imported_blocks = block_fingerprints(hid, styles)
                        self.state.update(imported_hero_id=hid, imported_style_keys=frozenset(names),
                                          imported_set_count=len(names), imported_styles=names)
                    self._item_set_last = (hid, styles)
                    self._item_set_retries.pop(hid, None)
                else:
                    # 每轮每个英雄最多自动重试两次，不重放未确认的写入或并发冲突。
                    count = self._item_set_retries.get(hid, (0, 0))[0] + 1
                    if message == lcu.UNCONFIRMED:
                        # 无法确认商店最终内容时，旧的成功记录也不能再用于抑制出装提示。
                        self._clear_import_coverage()
                    if message in (lcu.UNCONFIRMED, lcu.CONFLICT):
                        count = 3
                    self._item_set_retries[hid] = (count, time.monotonic() + 2.)
                self.state.update(item_set_status=(hid, message), item_set_ok=ok)
        return ok, message

    def _submit_item_set_action(self, action, on_done):
        def run():
            try:
                result = action()
            except Exception:
                result = False, "商店配装操作失败，请稍后重试"
            if on_done:
                on_done(*result)
            return result
        return self._item_set_pool.submit(run)

    def import_item_sets_async(self, hero_id, on_done=None):
        ticket = self._item_set_ticket

        def run():
            hid = str(hero_id)
            try:
                ok, message = self._import_item_sets(hid, ticket)
            except Exception:
                ok, message = False, "商店配装操作失败，请稍后重试"
            with self._lock:
                if ticket is self._item_set_ticket and self.state.get("hero_id") == hid:
                    self.state.update(item_set_status=(hid, message), item_set_ok=ok)
            return ok, message
        return self._submit_item_set_action(run, on_done)

    def clear_item_sets_async(self, on_done=None):
        # 清除是用户显式操作，不受读取开关限制。先撤销当前轮次的后台写入资格。
        with self._lock:
            self._reset_item_sets()
            # 挂起期间主动清除的方案，重连时也不能重新判为已覆盖。
            saved = getattr(self, "_suspended", None)
            if saved:
                saved.imported_playstyles, saved.imported_blocks = None, {}
                for key in tuple(saved.selection):
                    if key.startswith(("imported_", "item_set_")):
                        del saved.selection[key]
            self._item_set_suppressed = bool(self.state.get("champ_select") or self._lcu_session or self._launch_hero)
        return self._submit_item_set_action(lcu.remove_item_sets, on_done)
