"""仅保存本机玩家的对局摘要，不存接口响应、玩家身份或其他选手的数据。"""
import json
import logging
import threading
import time

from .config import atomic_write_text

LIMIT = 200
RESULTS = ("Win", "Lose", "unknown")


def _valid(row):
    if not isinstance(row, dict) or set(row) != {"time", "hero_id", "style", "augments", "items", "duration", "result"}:
        return False
    return (type(row["time"]) is int and 0 < row["time"] < 10**11
            and type(row["duration"]) is int and 0 <= row["duration"] < 10**9
            and isinstance(row["hero_id"], str) and row["hero_id"].isascii() and row["hero_id"].isdigit()
            and isinstance(row["style"], str) and len(row["style"]) <= 80
            and isinstance(row["augments"], list) and all(isinstance(i, str) and i.isdecimal() for i in row["augments"])
            and isinstance(row["items"], list) and all(type(i) is int and i > 0 for i in row["items"])
            and row["result"] in RESULTS)


def summary(rows):
    wins = sum(row["result"] == "Win" for row in rows)
    losses = sum(row["result"] == "Lose" for row in rows)
    known = wins + losses
    ratio = f"{wins / known:.1%}" if known else "—"
    return f"最近 {len(rows)} 局 · {wins} 胜 {losses} 负 · 未知 {len(rows) - known} · 胜率 {ratio}"


class History:
    def __init__(self, home):
        self.path = home / "history.json"
        self._lock = threading.RLock()
        self.revision = 0
        self.error = False

    def read(self):
        with self._lock:
            try:
                if self.path.is_symlink():
                    return []
                rows = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError, RecursionError):
                return []
            return [r for r in rows[:LIMIT] if _valid(r)] if isinstance(rows, list) else []

    def _save(self, rows):
        try:
            atomic_write_text(self.path, json.dumps(rows[:LIMIT], ensure_ascii=False))
            self.error = False
        except OSError:
            logging.getLogger(__name__).warning("本机对局记录保存失败，请检查目录权限")
            self.error = True
        self.revision += 1
        return not self.error

    def clear(self):
        with self._lock:
            return self._save([])

    def append(self, hero_id, style, augments, items, duration, result):
        row = dict(time=int(time.time()), hero_id=hero_id, style=style, augments=list(augments),
                   items=list(items), duration=int(duration), result=result)
        if not _valid(row):
            return False
        with self._lock:
            return self._save([row] + self.read())
