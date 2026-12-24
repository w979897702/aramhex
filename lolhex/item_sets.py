"""将英雄流派转为商店配装，只替换助手生成的方案。"""
from __future__ import annotations

import time

from . import item_rules
from .data.playstyles import HeroPlaystyles

UID_PREFIX = "aramhex-"
MAX_SETS_PER_HERO = 6


def _block(title, ids):
    valid = dict.fromkeys(i for i in ids if type(i) is int and i > 0)
    return {"type": title, "items": [{"id": str(i), "count": 1} for i in valid]}


def build_item_sets(hero_id: str, hero_name: str, styles: HeroPlaystyles) -> list[dict]:
    """默认流派排在前面，剩余名额按资料顺序分给特殊玩法。"""
    if (not isinstance(hero_id, str) or not hero_id.isascii() or not hero_id.isdigit()
            or int(hero_id) <= 0 or styles.hero_id != hero_id):
        raise ValueError("英雄与流派资料不匹配")
    result = []

    def append(key, name, blocks):
        blocks = [block for block in blocks if block["items"]]
        if blocks:
            result.append({
                "uid": f"{UID_PREFIX}{hero_id}-{key}", "title": name,
                "type": "custom", "map": "HA", "mode": "any", "startedFrom": "blank",
                "associatedChampions": [int(hero_id)], "associatedMaps": [12],
                "sortrank": MAX_SETS_PER_HERO - len(result), "blocks": blocks,
            })

    default = styles.select() if styles.builds else None
    for build in sorted(styles.builds, key=lambda b: b is not default):
        if len(result) == MAX_SETS_PER_HERO:
            return result
        starter = [item.id for item in build.starter]
        starter.extend(item_rules.early_items(build, ()))
        title = "出门装" + (f" · 加点 {build.skill_order}" if build.skill_order else "")
        core = [item.id for item in build.core]
        name = f"{build.name} {build.win_rate:.1%}" if build.win_rate is not None else build.name
        append(build.key, name, [
            _block(title, starter),
            _block("核心三件", core),
            _block("后续推荐", (item.id for item in build.items if item.id not in core)),
            _block("鞋子", (item.id for item in build.boots)),
        ])
    for special in styles.specials:
        if len(result) == MAX_SETS_PER_HERO:
            break
        required = "、".join(special.required_augments)
        title = f"必备海克斯：{required}" if required else "特殊玩法推荐装"
        append(special.key, f"特殊·{special.name}", [_block(title, (item.id for item in special.items))])
    return result


def imported_styles(hero_id, hero_name, styles):
    """沿用实际写入时的排序、空块过滤和数量上限，特殊玩法键可包含分隔符。"""
    prefix = f"{UID_PREFIX}{hero_id}-"
    return {row["uid"][len(prefix):]: row["title"] for row in build_item_sets(hero_id, hero_name, styles)}


def block_fingerprints(hero_id, styles):
    """只比较实际写进商店的块名和有序装备，不受热度、样本量等刷新影响。"""
    prefix = f"{UID_PREFIX}{hero_id}-"
    return {row["uid"][len(prefix):]:
            tuple((block["type"], tuple((i["id"], i["count"]) for i in block["items"]))
                  for block in row["blocks"])
            for row in build_item_sets(hero_id, "", styles)}


def merge_item_sets(existing: dict, new_sets: list[dict], timestamp_ms: int | None = None) -> dict:
    """不原地修改客户端响应。无法确认列表结构时拒绝写回。"""
    if not isinstance(existing, dict) or not isinstance(existing.get("itemSets"), list):
        raise ValueError("客户端配装列表异常")
    kept = []
    for entry in existing["itemSets"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("uid", ""), str):
            raise ValueError("客户端配装条目异常")
        if not entry.get("uid", "").startswith(UID_PREFIX):
            kept.append(entry)
    if any(not isinstance(row, dict) or not isinstance(row.get("uid"), str)
           or not row["uid"].startswith(UID_PREFIX) for row in new_sets):
        raise ValueError("新配装缺少助手标识")
    timestamp = time.time_ns() // 1_000_000 if timestamp_ms is None else timestamp_ms
    return {**existing, "itemSets": kept + new_sets, "timestamp": timestamp}


def clear_item_sets(existing: dict, timestamp_ms: int | None = None) -> dict:
    return merge_item_sets(existing, [], timestamp_ms)


def unchanged_player_sets(first, second):
    """忽略客户端维护的时间戳，校验账号和玩家方案的完整内容、顺序。"""
    return (first.get("accountId") == second.get("accountId")
            and clear_item_sets(first, 0)["itemSets"] == clear_item_sets(second, 0)["itemSets"])


def verify_item_sets(expected, actual):
    """客户端可填充额外字段，助手方案只比较关联关系和实际出装。"""
    if not unchanged_player_sets(expected, actual):
        return False

    def contents(data):
        result = {}
        for row in data["itemSets"]:
            uid = row.get("uid", "")
            if uid.startswith(UID_PREFIX):
                if uid in result:
                    raise ValueError("重复的助手配装")
                blocks = [(block["type"], [(str(item["id"]), item["count"]) for item in block["items"]])
                          for block in row["blocks"]]
                result[uid] = (row["title"], row["associatedChampions"], row["associatedMaps"], blocks)
        return result

    return contents(expected) == contents(actual)
