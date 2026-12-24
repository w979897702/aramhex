"""海斗一图流公开静态资料。磁盘和网络读取独立于引擎锁，失败保留上一份可用资料。"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import ChainMap
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import requests

from .store import _write
from ..item_rules import BOOTS, ITEM_CONFLICTS, base_item

BASE = "https://haidou.zhishitft.cn/"
log = logging.getLogger(__name__)
TTL = 6 * 3600
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_ICON = re.compile(r"assets/resources/(?:items|summoner-spells)/[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*\.(?:png|webp)")


@dataclass(frozen=True)
class ItemEntry:
    id: int
    name: str
    icon_path: str = ""
    price: int | None = None
    desc: str = ""


@dataclass(frozen=True)
class AugmentPair:
    ids: tuple[str, str]
    games: int
    win_rate: float | None
    minimum: int


@dataclass(frozen=True)
class FlowScore:
    id: str
    flow_delta: float
    games: int
    minimum: int


@dataclass(frozen=True)
class PlaystyleBuild:
    key: str
    name: str
    win_rate: float | None = None
    pick_rate: float | None = None
    games: int = 0
    starter: tuple[ItemEntry, ...] = ()
    core: tuple[ItemEntry, ...] = ()
    items: tuple[ItemEntry, ...] = ()
    boots: tuple[ItemEntry, ...] = ()
    skill_order: str = ""
    source: str = "海斗一图流"
    low_sample: bool = False
    augment_scores: tuple[FlowScore, ...] = ()


@dataclass(frozen=True)
class SpecialPlay:
    id: str
    name: str
    summary: str
    required_augments: tuple[str, ...]
    priority_augments: tuple[str, ...]
    items: tuple[ItemEntry, ...]
    source: str = "海斗一图流"

    required_ids: tuple[str, ...] = ()
    priority_ids: tuple[str, ...] = ()
    archmage_loop: tuple[str, ...] = ()

    @property
    def key(self):
        return "special:" + self.id


@dataclass(frozen=True)
class HeroPlaystyles:
    hero_id: str
    slug: str
    default_key: str
    builds: tuple[PlaystyleBuild, ...]
    specials: tuple[SpecialPlay, ...] = ()
    summoners: tuple[ItemEntry, ...] = ()
    version: str = ""
    data_date: str = ""
    source: str = "海斗一图流"

    combinations: tuple[AugmentPair, ...] = ()
    gameplay_summary: tuple[str, ...] = ()
    blue_win_rate: float | None = None
    red_win_rate: float | None = None

    def select(self, key=None):
        choices = self.builds + self.specials
        selected = next((b for b in choices if b.key == key), None)
        if selected:
            return selected
        popular = [b for b in self.builds if not b.low_sample and (b.pick_rate or b.games)]
        if popular:
            return max(popular, key=lambda b: (b.pick_rate or 0, b.games))
        return next((b for b in self.builds if b.key == self.default_key), self.builds[0])


def _dict(x):
    return x if isinstance(x, dict) else {}


def _rows(x):
    return [v for v in x[:100] if isinstance(v, dict)] if isinstance(x, list) else []


def _text(x, size=80):
    return x.strip()[:size] if isinstance(x, str) else ""


def _number(x):
    if type(x) is int and 0 < x < 10**10:
        return x
    if isinstance(x, str) and re.fullmatch("[0-9]{1,9}", x):
        return int(x)
    return 0


def _rate(x):
    return x if type(x) in (int, float) and 0 <= x <= 1 else None


@lru_cache(maxsize=1)
def _bundled_items():
    try:
        path = Path(__file__).with_name("bundled") / "item_metadata.json"
        return _dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return {}


def item_metadata(store=None):
    """按当前资料快照取装备，缺表或缺行时使用内置资料，不跨版本缓存活动表。"""
    dataset = getattr(store, "dataset", None)
    if hasattr(dataset, "optional_table"):
        active = dataset.optional_table("item_metadata.json")
        if active:
            return ChainMap(active, _bundled_items())
    return _bundled_items()


def _entries(rows, metadata, *, equipment_data=True):
    for row in _rows(rows):
        iid = _number(row.get("id"))
        if not iid:
            continue
        data = _dict(metadata.get(str(iid)))
        if equipment_data and not data:
            data = _dict(item_metadata().get(str(iid)))
        desc = "\n".join("".join(s.get("text", "") for s in _rows(b.get("spans"))
                                    if isinstance(s.get("text"), str))
                         for b in _rows(data.get("descriptionBlocks")))
        icon = _text(row.get("icon") or data.get("icon"), 180)
        yield ItemEntry(iid, _text(row.get("name")) or _text(data.get("name")) or str(iid),
                        icon if _ICON.fullmatch(icon) else "",
                        _number(data.get("priceTotal") or data.get("total")) or None,
                        desc.strip()[:600] or _text(data.get("desc"), 600))


def equipment(rows):
    """按来源顺序挑选六个非鞋装备，鞋子独立列出。"""
    items, boots, blocked = [], [], set()
    for item in rows:
        if base_item(item.id) in blocked:
            continue
        blocked.add(base_item(item.id))
        if item.id in BOOTS or "之靴" in item.name or "胫甲" in item.name:
            boots.append(item)
            continue
        if len(items) < 6:
            items.append(item)
            for group in ITEM_CONFLICTS:
                if base_item(item.id) in group:
                    blocked.update(group)
    return tuple(items), tuple(boots)


def _pairs(raw):
    for row in _rows(_dict(raw.get("augments")).get("combinations")):
        ids = row.get("augmentIds") or row.get("ids")
        if not isinstance(ids, list) or len(ids) != 2:
            continue
        a, b = map(_number, ids)
        if a and b and a != b:
            yield AugmentPair((str(a), str(b)), _number(row.get("sampleCount")), _rate(row.get("winRate")),
                              _number(row.get("selectionMinSamples")) or 100)


def _scores(data):
    minimum = _number(data.get("flowMin")) or 100
    for rarity in ("prismatic", "gold", "silver"):
        for row in _rows(data.get(rarity)):
            aid, delta = _number(row.get("id")), row.get("flowDelta")
            if aid and type(delta) in (int, float) and -1 <= delta <= 1:
                yield FlowScore(str(aid), delta, _number(row.get("sampleCount")), minimum)


def parse_specials(raw, metadata):
    augments = _dict(_dict(raw.get("assets")).get("augments"))

    def ids(names):
        # 与名称逐项对齐，只有缺失编号的条目才按名称兜底。
        return tuple(str(_number(_dict(augments.get(name)).get("id") or augments.get(name)) or "")
                     for name in names)

    assets = _dict(_dict(raw.get("assets")).get("items"))
    seen = set()
    for cat in _rows(raw.get("categories")):
        for m in _rows(cat.get("methods")):
            key = _text(m.get("id"))
            if not key or key in seen:
                continue
            seen.add(key)

            def names(field):
                values = m.get(field)
                return tuple(_text(n) for n in values[:30] if _text(n)) if isinstance(values, list) else ()

            rows = [{"id": assets.get(n), "name": n} for n in names("recommendedItems")]
            required, priority = names("requiredAugments"), names("priorityAugments")
            skills = _dict(m.get("archmageLoop")).get("skills")
            loop = tuple(k for k in skills[:4] if k in ("Q", "W", "E", "R")) if isinstance(skills, list) else ()
            yield SpecialPlay(key, _text(m.get("tabLabel")) or _text(m.get("name")) or key,
                              _text(m.get("summary"), 600), required, priority, tuple(_entries(rows, metadata)),
                              required_ids=ids(required), priority_ids=ids(priority), archmage_loop=loop)


def parse_hero(raw, metadata=None, special=None, site=None):
    hero = _dict(raw.get("hero"))
    hid, slug = _number(hero.get("id")), _text(hero.get("slug"))
    if not hid or not _SLUG.fullmatch(slug):
        return None
    metadata, site = metadata or {}, site or {}
    builds = {}
    for row in _rows(raw.get("builds")):
        key = _text(row.get("key"))
        if not key or key.startswith("special:") or key in builds:
            continue
        data = _dict(row.get("items"))
        core = list(_entries(data.get("core"), metadata))
        items, boots = equipment(core + list(_entries(data.get("recommended"), metadata)))
        if not items:
            continue
        builds[key] = PlaystyleBuild(
            key, _text(row.get("name")) or key, _rate(row.get("winRate")), _rate(row.get("pickRate")),
            _number(row.get("sampleCount")), tuple(_entries(data.get("starter"), metadata)),
            equipment(core)[0][:3], items, boots, _text(row.get("skillOrder") or raw.get("skillOrder")),
            low_sample=bool(row.get("lowSampleWarning")),
            augment_scores=tuple(_scores(_dict(row.get("augmentScores")))))
    if not builds:
        return None
    ranking = _dict(raw.get("ranking"))
    summary = _dict(raw.get("gameplay")).get("summary")
    tips = tuple(_text(x, 180) for x in summary[:3] if _text(x)) if isinstance(summary, list) else ()
    return HeroPlaystyles(str(hid), slug, _text(raw.get("defaultBuildKey")), tuple(builds.values()),
                          tuple(parse_specials(special or {}, metadata)), tuple(_entries(raw.get("summonerSpells"), {}, equipment_data=False)),
                          _text(site.get("version")), _text(site.get("dataDate")), combinations=tuple(_pairs(raw)),
                          gameplay_summary=tips, blue_win_rate=_rate(ranking.get("blueWinRate")),
                          red_win_rate=_rate(ranking.get("redWinRate")))


def fallback(hid, panel, metadata):
    data = panel["builds"]
    def first(rows):
        return (rows or [{}])[0]

    core = first(data["core"])
    items, boots = equipment(_entries(core.get("items", []) + [r["item"] for r in panel["item_stats"]], metadata))
    shoes = tuple(_entries([x["item"] for x in data["shoes"][:2]], metadata))
    skills = ">".join(k for k in first(panel["skills"]).get("max") or [] if isinstance(k, str))
    build = PlaystyleBuild("local", "本地统计", starter=tuple(_entries(first(data["start"]).get("items"), metadata)),
                           core=tuple(_entries(core.get("items"), metadata)), items=items, boots=shoes or boots,
                           skill_order=skills, source="fallback")
    return HeroPlaystyles(str(hid), "", "local", (build,), source="fallback",
                          summoners=tuple(_entries(first(panel["summoners"]).get("spells"), {}, equipment_data=False)),
                          version=panel.get("patch") or "")


def static_bytes(path, limit, session=None):
    """只请求固定站点的公开资源，不携带账号、安装标识或访问令牌。"""
    if not (_ICON.fullmatch(path) or re.fullmatch(
            r"data/(?:index|resources/items|(?:heroes|special-plays)/[a-z0-9][a-z0-9_-]{0,63})\.json", path)):
        raise ValueError("仅允许读取指定的公开静态资料")
    with (session or requests).get(BASE + path, timeout=(3, 5), stream=True, allow_redirects=False) as r:
        if r.status_code != 200:
            raise ValueError("静态资源请求失败")
        buf = bytearray()
        for block in r.iter_content(65536):
            buf.extend(block)
            if len(buf) > limit:
                raise ValueError("静态资源过大")
        return bytes(buf)


def download_json(path, session=None):
    return json.loads(static_bytes("data/" + path, 8 << 20, session).decode("utf-8-sig"))


def _guides(index):
    rows = index.get("guides")
    return {str(_number(row.get("id"))): row["slug"] for row in rows
            if isinstance(row, dict) and _number(row.get("id")) and isinstance(row.get("slug"), str)
            and _SLUG.fullmatch(row["slug"])} if isinstance(rows, list) else {}


class PlaystyleCache:
    """单个后台消费者合并重复请求，内存命中时不做文件和网络操作。"""
    def __init__(self, root: Path, fetch=None, store=None):
        self.root = root
        self.store = store
        self._session = requests.Session()
        self.fetch = fetch or self._download
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="playstyles")
        self._lock = threading.Lock()
        self._results, self._next, self._pending = {}, {}, set()
        self._queued = None
        self._latest = None
        self._files = {}
        self._retry = {}
        self.online = False
        self._closed = False

    def _download(self, path):
        return download_json(path, self._session)

    def enable(self, enabled):
        with self._lock:
            if enabled and not self.online:
                self._next.clear()
            self.online = enabled

    def close(self):
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._session.close()

    def peek(self, hid):
        """旁路查询本人流派，不调度下载，也不抢占正在预览的英雄。"""
        with self._lock:
            return self._results.get(str(hid))

    def get(self, hid):
        hid = str(hid)
        with self._lock:
            self._latest = hid
            if self._queued and self._queued[0] != hid and self._queued[1].cancel():
                self._pending.discard(self._queued[0])
                self._queued = None
            if not self._closed and hid not in self._pending and time.monotonic() >= self._next.get(hid, 0):
                self._pending.add(hid)
                self._queued = hid, self._pool.submit(self._load, hid)
            return self._results.get(hid)

    def _file(self, name, remote, valid, network, stamp=""):
        path = self.root / name
        if name not in self._files:
            data, at = {}, 0
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and valid(raw):
                    data, at = raw, path.stat().st_mtime
            except (OSError, ValueError, RecursionError):
                pass
            self._files[name] = data, at
        data, at = self._files[name]
        stale = not data or time.time() - at >= TTL or (stamp and data.get("_stamp") != stamp)
        if (network and self.online and not self._closed and stale and
                time.monotonic() >= self._retry.get(name, 0)):
            self._retry[name] = time.monotonic() + 60
            try:
                raw = self.fetch(remote)
                if isinstance(raw, dict) and valid(raw):
                    data = {**raw, "_stamp": stamp} if stamp else raw
                    self._files[name] = data, time.time()
                    self._retry.pop(name, None)
                    _write(path, data)
            except (OSError, ValueError, requests.RequestException, RecursionError) as exc:
                log.debug("流派资料更新失败，保留本地数据（%s）", type(exc).__name__)
        return data

    def _read(self, hid, network):
        index = self._file("index.json", "index.json", _guides, network)
        if network and self._latest not in (hid, None):
            return None
        slug = _guides(index).get(hid)
        if not slug:
            return None
        site = _dict(index.get("site"))
        stamp = _text(site.get("version")) + "/" + _text(site.get("dataDate"))

        def valid_hero(raw):
            hero = _dict(raw.get("hero"))
            return (str(hero.get("id")) == hid and hero.get("slug") == slug and parse_hero(raw) is not None)

        name = f"heroes/{slug}.json"
        raw = self._file(name, name, valid_hero, network, stamp)
        if not raw or not valid_hero(raw):
            return None
        version, _, date = str(raw.get("_stamp", stamp)).partition("/")
        site_info = {"version": version, "dataDate": date}
        fallback_items = item_metadata(self.store)
        # 先展示常规流派，不等可选图标和特殊玩法请求。刷新时保留上次完整结果。
        if network:
            core = parse_hero(raw, fallback_items, site=site_info)
            with self._lock:
                if core:
                    self._results.setdefault(hid, core)
                if self._latest not in (hid, None):
                    return None
        meta = self._file("items.json", "resources/items.json",
                          lambda x: any(k.isdigit() and isinstance(v, dict) for k, v in x.items()), network, stamp)
        if network and self._latest not in (hid, None):
            return None
        entries = self._file("special_index.json", "special-plays/index.json",
                             lambda x: isinstance(x.get("entries"), list), network, stamp)
        if network and self._latest not in (hid, None):
            return None
        special = {}
        if any(isinstance(x, dict) and x.get("slug") == slug for x in entries.get("entries", [])):
            special = self._file(f"specials/{slug}.json", f"special-plays/{slug}.json",
                                 lambda x: isinstance(x.get("categories"), list) and
                                 _dict(x.get("hero")).get("slug", slug) == slug, network, stamp)
        return parse_hero(raw, ChainMap(meta, fallback_items), special, site_info)

    def _load(self, hid):
        result = None
        try:
            for online in (False, True):
                if self._closed or (online and not self.online):
                    break
                if online and self._latest not in (hid, None):
                    break
                result = self._read(hid, online)
                if result:
                    with self._lock:
                        if self._results.get(hid) != result:
                            self._results[hid] = result
        finally:
            with self._lock:
                if self._latest in (hid, None):
                    self._next[hid] = time.monotonic() + (300 if self.online and result and not self._retry else 60)
                self._pending.discard(hid)
