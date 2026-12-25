"""局内只读接口。请求和解析都在后台进行，不保留原始对局或玩家标识。"""
from __future__ import annotations

import json
import logging
import math
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from http.client import HTTPException, HTTPSConnection
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class LiveSnapshot:
    hero_name: str
    game_time: float
    gold: float | None
    level: int
    is_dead: bool
    items: tuple[int, ...]
    game_mode: str
    enemies: tuple[tuple[str, tuple[int, ...]], ...] = ()
    result: str = "unknown"
    ability_levels: Mapping[str, int] | None = None
    ability_haste: float | None = None
    crit_chance: float | None = None
    enemy_scores: tuple[tuple[int, int] | None, ...] = ()
    game_ended: bool = False


def _end_state(events):
    rows = events.get("Events") if isinstance(events, dict) else None
    for event in reversed(rows if isinstance(rows, list) else ()):
        if isinstance(event, dict) and event.get("EventName") == "GameEnd":
            result = event.get("Result")
            return (result if result in ("Win", "Lose") else "unknown"), True
    return "unknown", False


def _enemies(players, mine):
    """击杀、阵亡与英雄逐行对齐，缺失行保留空位，不读取对手身份。"""
    team = mine.get("team")
    if team not in ("ORDER", "CHAOS"):
        return (), ()
    other = "CHAOS" if team == "ORDER" else "ORDER"
    result = []
    scores = []
    for row in players:
        if not isinstance(row, dict) or row.get("team") != other:
            continue
        name = row.get("rawChampionName") or row.get("championName")
        if not isinstance(name, str) or not name or len(name) > 120:
            continue
        items = row.get("items")
        ids = tuple(item["itemID"] for item in (items[:32] if isinstance(items, list) else ())
                    if isinstance(item, dict) and type(item.get("itemID")) is int and 0 < item["itemID"] < 10**7)
        result.append((name, ids))
        score = row.get("scores")
        pair = (score.get("kills"), score.get("deaths")) if isinstance(score, dict) else None
        scores.append(pair if pair and all(type(n) is int and 0 <= n < 10000 for n in pair) else None)
        if len(result) == 5:
            break
    return tuple(result), tuple(scores)


@cache
def _loopback_context():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _local_connection(port):
    """只访问回环接口，独立 TLS 上下文，不使用代理、不跟随跳转。"""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("本机端口无效")
    return HTTPSConnection("127.0.0.1", port, timeout=.8, context=_loopback_context())


class LocalSession:
    """单线程复用回环连接，切换端口、异常或停用时立即丢弃。"""
    conn = None
    port = None

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def get(self, port, path, headers=None):
        if self.conn is not None and self.port == port:
            try:
                return self._get(path, headers)
            except (OSError, HTTPException):
                # 空闲连接可能已被对端关闭。只对复用连接上的只读请求重连一次。
                pass
        else:
            self.close()
        self.conn = _local_connection(port)
        self.port = port
        return self._get(path, headers)

    def _get(self, path, headers):
        try:
            self.conn.request("GET", path, headers=headers or {})
            response = self.conn.getresponse()
            if response.status != 200:
                raise ValueError("本机接口未就绪")
            body = response.read(2_097_153)
            if len(body) > 2_097_152:
                raise ValueError("本机响应过大")
            return json.loads(body)
        except Exception:
            self.close()
            raise


def _local_get(port, path, headers=None):
    session = LocalSession()
    try:
        return session.get(port, path, headers)
    finally:
        session.close()


def _finite(value):
    return type(value) in (float, int) and 0 <= value < 10**9 and math.isfinite(value)


def _abilities(active):
    """只取本人四个槽位。缺失的等级保持未知，不和未学习的 0 级混用。"""
    abilities = active.get("abilities")
    levels = {}
    if isinstance(abilities, dict):
        for key in "QWER":
            spell = abilities.get(key)
            value = spell.get("abilityLevel") if isinstance(spell, dict) else None
            if type(value) is int and value >= 0:
                levels[key] = value
    stats = active.get("championStats")
    haste = stats.get("abilityHaste") if isinstance(stats, dict) else None
    # 保留接口原值，待本局观测、背包和已选海克斯提供暴击率单位的佐证。
    crit = stats.get("critChance") if isinstance(stats, dict) else None
    return (MappingProxyType(levels) if levels else None, haste if _finite(haste) else None,
            crit if _finite(crit) else None)


def parse_live(data) -> LiveSnapshot | None:
    if not isinstance(data, dict):
        return None
    active, players, game = (data.get(k) for k in ("activePlayer", "allPlayers", "gameData"))
    if not isinstance(active, dict) or not isinstance(game, dict) or not isinstance(players, list):
        return None
    mine = None
    for field in ("riotId", "summonerName", "riotIdGameName"):
        name = active.get(field)
        if not isinstance(name, str) or not name:
            continue
        matches = [p for p in players if isinstance(p, dict) and p.get(field) == name]
        if len(matches) == 1:
            mine = matches[0]
            break
        if matches:
            return None
    if not mine:
        return None
    champ = mine.get("rawChampionName") or mine.get("championName")
    gold, level, at = active.get("currentGold"), active.get("level", mine.get("level")), game.get("gameTime")
    items, dead = mine.get("items"), mine.get("isDead")
    if (not isinstance(champ, str) or not champ or (gold is not None and not _finite(gold)) or not _finite(at)
            or type(level) is not int or not 0 <= level <= 100 or type(dead) is not bool
            or not isinstance(items, list) or len(items) > 32):
        return None
    slots = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return None
        iid, slot = item.get("itemID"), item.get("slot", index)
        if type(iid) is not int or type(slot) is not int or not 0 <= slot < 32 or not 0 < iid < 10**7:
            return None
        slots.append((slot, iid))
    enemies, scores = _enemies(players, mine)
    result, ended = _end_state(data.get("events"))
    return LiveSnapshot(champ[:120], float(at), float(gold) if gold is not None else None, level, dead,
                        tuple(i for _, i in sorted(slots)), str(game.get("gameMode") or "")[:32],
                        enemies, result, *_abilities(active), enemy_scores=scores, game_ended=ended)


class LiveClientPoller:
    """只在目标阶段取样。上下文在请求前捕获，结果由引擎再次校验。"""
    interval = .4

    def __init__(self, context, publish, stop):
        self.context, self.publish, self.stop = context, publish, stop
        self.delay = self.interval
        self.session = LocalSession()

    def close(self):
        self.session.close()

    def read(self):
        return parse_live(self.session.get(2999, "/liveclientdata/allgamedata"))

    def step(self):
        if self.stop.is_set():
            self.close()
            return self.interval
        epoch = self.context()
        if epoch is None:
            self.close()
            self.delay = self.interval
            return .3
        try:
            result = self.read()
        except Exception:
            # 异常对象可能含有请求信息，不传给日志系统。
            result = None
        if result is None:
            self.close()
        if not self.stop.is_set():
            self.publish(epoch, result)
        self.delay = self.interval if result is not None else min(3., self.delay * 2)
        return self.delay

    def run(self):
        while not self.stop.is_set():
            try:
                delay = self.step()
            except Exception:
                # 发布阶段的异常同样不能带出响应、请求头或玩家信息。
                logging.getLogger(__name__).debug("本机数据发布失败，稍后重试")
                delay = 3.
            self.stop.wait(delay)
        self.close()
