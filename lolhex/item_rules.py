"""装备规则只影响装备提示，不参与海克斯胜率计算。"""

BOOTS = {1001, 3005, 3006, 3008, 3009, 3020, 3047, 3111, 3117, 3158}
ITEM_CONFLICTS = ({3036, 3033, 6694}, {3156, 3053, 6673}, {3074, 3748, 6698, 226668},
                  {3078, 3100, 3508, 6662}, {3135, 3137, 3302}, {3003, 3004, 3119})
ITEM_PREREQS = dict.fromkeys((3003, 3040, 3004, 3042, 3119, 3121), 3070)
# 狂妄在召唤师峡谷和大乱斗的编号不同，统一以本地大乱斗资料的编号匹配。
HUBRIS_RIFT, HUBRIS_ARAM = 6697, 126697
STACKING = {3084, HUBRIS_ARAM}
BASE_ITEMS = {3040: 3003, 3042: 3004, 3121: 3119, HUBRIS_RIFT: HUBRIS_ARAM}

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
    "1996": {3057, 773057},  # 耀光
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
