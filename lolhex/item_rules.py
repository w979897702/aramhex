"""装备和流派联动规则。原始海克斯统计独立保留。"""
from dataclasses import dataclass
from math import fsum

from .archmage import HASTE_CAP

BOOTS = {1001, 3005, 3006, 3008, 3009, 3020, 3047, 3111, 3117, 3158}
SPELLBLADE = {3078, 3100, 3508, 6662}  # 可购买多件，但咒刃被动不叠加
ITEM_CONFLICTS = ({3036, 3033, 6694}, {3156, 3053, 6673}, {3074, 3748, 6698, 226668},
                  SPELLBLADE, {3135, 3137, 3302, 8010}, {3003, 3004, 3119})
ITEM_PREREQS = dict.fromkeys((3003, 3040, 3004, 3042, 3119, 3121), 3070)
# 狂妄在召唤师峡谷和大乱斗的编号不同，统一以本地大乱斗资料的编号匹配。
HUBRIS_RIFT, HUBRIS_ARAM = 6697, 126697
STACKING = {3084, HUBRIS_ARAM}
# 两件叠层装的同系编号也算已购，避免海克斯装消失后又出现「尽早叠层」。
BASE_ITEMS = {3040: 3003, 3042: 3004, 3121: 3119, HUBRIS_RIFT: HUBRIS_ARAM,
              223084: 3084, 226697: HUBRIS_ARAM}

# 只收录静态表中按名称或说明能明确对应的装备，不推断任务是否完成。
AUGMENT_ITEMS = {
    "1152": {3084, 223084},  # 钢化你心
    "1318": {3157, 223157, 773157},  # 中娅沙漏
    "1319": {3068, 6664, 223068, 226664},  # 献祭
    "1320": {6676, 226676, 667666},  # 收集者
    "1336": {3031, 223031, 773031},  # 无尽之刃
    "1338": {6697, 126697, 226697},  # 狂妄
    "1340": {3222, 223222, 323222},  # 米凯尔的祝福
    "1379": {4011, 124011, 664011},  # 花晓之剑
    "1411": {3075, 223075, 323075, 773075},  # 荆棘之甲
    "1996": {3057, 773057, *SPELLBLADE},  # 耀光及带咒刃的成装
    "2140": {3074, 223074, 773074},  # 贪欲九头蛇
    "2143": {6610, 226610},  # 焚天
    "2157": {6333, 226333},  # 死亡之舞
    "3150": {4646, 224646},  # 风暴狂涌
    "7001": {773512},  # 兹若特传送门
    "7007": {3128, 773128},  # 冥火之拥
    "7009": {4402, 447104, 773084},  # 激发之匣
}


def base_item(iid):
    return BASE_ITEMS.get(iid, iid)


def conflicting_owned(item_id, owned, metadata=None):
    """同一装备的升级形态视为已购，不标互斥。"""
    target = base_item(item_id)
    have = {base_item(i): i for i in owned or ()}
    if target in have:
        return None
    for group in ITEM_CONFLICTS:
        if target not in group:
            continue
        for base, actual in have.items():
            if base in group:
                if metadata is None:
                    from .data.playstyles import item_metadata
                    metadata = item_metadata()
                return ((metadata.get(str(actual)) or {}).get("name")
                        or (metadata.get(str(base)) or {}).get("name") or str(actual))
    return None


def crit_is_full(crit_chance, owned=(), metadata=None, picked_augments=(), fractional_crit_seen=False):
    """兼容百分数与小数。单独的 1 也可能只表示 1% 暴击，必须有其他佐证。"""
    valid = type(crit_chance) in (int, float) and 0 <= crit_chance < 10**9
    full = valid and crit_chance >= 99.9
    if valid and .999 <= crit_chance <= 1.001:
        full = fractional_crit_seen or bool(picked_augments)
        if not full and owned:
            if metadata is None:
                from .data.playstyles import item_metadata
                metadata = item_metadata()
            full = any("CriticalStrike" in ((metadata.get(str(i)) or {}).get("types") or ()) for i in owned)
    return full


def stat_warnings(crit_chance, ability_haste, owned=(), metadata=None, picked_augments=(), fractional_crit_seen=False):
    warnings = []
    if crit_is_full(crit_chance, owned, metadata, picked_augments, fractional_crit_seen):
        warnings.append("暴击率已满 100%，后续无需再补暴击装")
    if type(ability_haste) in (int, float) and HASTE_CAP <= ability_haste < 10**9:
        warnings.append(f"技能急速已达 {HASTE_CAP} 上限，继续堆急速无额外冷却收益")
    return tuple(warnings)


def owned_augment_item_name(aid, matched, metadata=None):
    """先查实际持有的编号，再查基础编号和同组标准装备，兼容变体缺名。"""
    if metadata is None:
        from .data.playstyles import item_metadata
        metadata = item_metadata()
    for iid in (*sorted(matched), *sorted({base_item(i) for i in matched}), *sorted(AUGMENT_ITEMS[aid])):
        name = (metadata.get(str(iid)) or {}).get("name")
        if name and name != str(iid):
            return name


def early_items(build, owned):
    """同系升级也算已经持有。按出装顺序去重。"""
    have = {base_item(i) for i in owned}
    have.update(base_item(i.id) for i in getattr(build, "starter", ()))
    tear = 3070 in have or not have.isdisjoint(ITEM_PREREQS)
    result = []
    for item in build.items:
        iid = base_item(item.id)
        if iid in ITEM_PREREQS and not tear:
            result.append(3070)
            tear = True
        elif iid in STACKING and iid not in have:
            result.append(item.id)
            have.add(iid)
    return tuple(result)


def legendary_items(owned, metadata, styles=None):
    prices = {}
    if styles:
        prices = {base_item(item.id): item.price for b in styles.builds for item in b.items if item.price}
    result = []
    for iid in owned:
        key = base_item(iid)
        alternate = HUBRIS_RIFT if iid == HUBRIS_ARAM else key
        meta = metadata.get(str(iid)) or metadata.get(str(alternate)) or {}
        price = prices.get(key) or meta.get("total")
        if (iid not in BOOTS and not meta.get("into") and "Boots" not in (meta.get("types") or ())
                and type(price) in (int, float) and price >= 2000):
            result.append(iid)
    return tuple(result)


def suggest(styles, active, owned):
    """核心命中权重大于备选命中。通用装备、平分或差距小的情况保持安静。"""
    if not styles or len(styles.builds) < 2 or not owned:
        return None
    if any(s.key == active for s in styles.specials):
        return None
    ids = {base_item(i) for i in owned}
    scores = {}
    for b in styles.builds:
        core = {base_item(i.id) for i in b.core}
        pool = {base_item(i.id) for i in b.items}
        scores[b.key] = len(core & ids) * 2 + len((pool - core) & ids)
    best, second = sorted(scores, key=scores.get, reverse=True)[:2]
    if best != styles.select(active).key and scores[best] - scores[second] >= 2:
        return best
    return None


@dataclass(frozen=True)
class StyleSuggestion:
    style_key: str
    reason_kind: str
    detail: str = ""


def augment_label(aid, names=None):
    from .i18n import chinese_augment_name
    return (names or {}).get(aid) or chinese_augment_name(aid) or aid


def matches_augment(aid, name, names, ids):
    # 只允许没有对应编号的条目回退到名称，避免同名不同技能误匹配。
    return aid in ids or any(title == name and (i >= len(ids) or not ids[i])
                             for i, title in enumerate(names))


def picked_special(styles, picked, names=None):
    """按已满足的必备、优先数量排序；并列沿用资料顺序。"""
    best, hits = None, (0, 0)
    if not picked:
        return None
    for sp in getattr(styles, "specials", ()):
        required = [aid for aid in picked if matches_augment(
            aid, augment_label(aid, names), sp.required_augments, sp.required_ids)]
        if not required:
            continue
        priority = sum(matches_augment(aid, augment_label(aid, names), sp.priority_augments, sp.priority_ids)
                       for aid in picked)
        if (len(required), priority) > hits:
            hits = len(required), priority
            best = StyleSuggestion(sp.key, "augment_special", augment_label(required[-1], names))
    return best


def flow_scores(build):
    if getattr(build, "low_sample", False):
        return {}
    return {row.id: row for row in getattr(build, "augment_scores", ()) if row.games >= row.minimum}


def suggest_style(styles, active, owned, picked_augments=(), augment_names=None):
    """owned 沿用 suggest 的口径，仅传已识别的传说装。流派切换由玩家确认。"""
    if not styles or not styles.builds or any(s.key == active for s in styles.specials):
        return None
    picked = tuple(dict.fromkeys(map(str, picked_augments)))
    special = picked_special(styles, picked, augment_names)
    if special:
        return special
    equip = suggest(styles, active, owned)
    if equip:
        return StyleSuggestion(equip, "equip")
    if not picked:
        return None
    current = styles.select(active).key
    totals = {}
    drivers = {}
    for build in styles.builds:
        if build.low_sample:
            continue
        scores = flow_scores(build)
        deltas = {aid: scores[aid].flow_delta for aid in picked if aid in scores}
        totals[build.key] = fsum(deltas.values())
        if deltas:
            drivers[build.key] = max(deltas, key=deltas.get)
    if not totals:
        return None
    best = max(totals, key=totals.get)
    if (best != current and round(totals[best], 10) >= .025
            and round(totals[best] - totals.get(current, 0), 10) >= .025):
        return StyleSuggestion(best, "augment_flow", augment_label(drivers[best], augment_names))
    return None


@dataclass(frozen=True)
class BonusItem:
    id: int
    name: str
    augment_name: str
    price: int | None = None


def augment_bonus_items(picked_augments, owned, build=None, metadata=None, augment_names=None):
    """同系装备只提示一次。没有背包数据时仍展示，缺本地装备资料则不猜。"""
    if metadata is None:
        from .data.playstyles import item_metadata
        metadata = item_metadata()
    seen = set(owned or ())
    result = []
    for aid in map(str, picked_augments):
        ids = AUGMENT_ITEMS.get(aid)
        if not ids or not seen.isdisjoint(ids):
            continue
        item = next((i for i in getattr(build, "items", ()) if i.id in ids and i.name and i.name != str(i.id)), None)
        if item:
            result.append(BonusItem(item.id, item.name, augment_label(aid, augment_names), item.price))
        else:
            for iid in sorted(ids, key=lambda i: (base_item(i) != i, i)):
                meta = metadata.get(str(iid)) or {}
                if meta.get("name"):
                    result.append(BonusItem(iid, meta["name"], augment_label(aid, augment_names), meta.get("total")))
                    break
        seen.update(ids)
    return tuple(result)
