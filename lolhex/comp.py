"""阵容倾向仅供对照。职业是公开标签，不能代替实际伤害统计。"""

from .data.store import balance_badge, balance_text
from .item_rules import base_item
from .panel import sort_summoners

# 有明显治疗或持续回复机制的英雄，避免按战士或辅助标签一概推断。
HEALERS = {"8", "16", "19", "36", "50", "266", "350"}

# 同一组内不分先后。只匹配明确属性名，不把随机碎片或读错的标题猜成属性。
SHARD_PRIORITIES = {
    "法师": ("法强", "急速", "法穿"),
    "战士": ("攻击力", "生命", "急速"),
    "射手": ("攻速", "暴击", "攻击力"),
    "坦克": ("双抗", "生命", "韧性"),
    "刺客": ("穿甲", "攻击力", "急速"),
    "辅助": ("治疗护盾", "急速", "法强"),
}
_SHARD_NAMES = {
    "法强": ("法术强度", "法强", "魔法攻擊", "魔法攻击", "魔力", "abilitypower"),
    "急速": ("技能急速", "技能加速", "急速", "スキルヘイスト", "abilityhaste"),
    "法穿": ("法术穿透", "魔法穿透", "法穿", "魔法防御貫通", "magicpenetration"),
    "攻击力": ("攻击力", "物理攻擊", "物理攻击", "攻擊", "攻撃力", "attackdamage"),
    "生命": ("生命值", "生命", "生命值与体型", "生命和體型", "生命值和体型", "体力", "体力とサイズ", "health", "healthandsize"),
    "攻速": ("攻击速度", "攻速", "攻撃速度", "attackspeed"),
    "暴击": ("暴击", "暴击伤害", "暴擊", "暴擊傷害", "クリティカル", "クリティカルダメージ", "critical", "criticaldamage", "criticalstrike"),
    "双抗": ("护甲", "魔法抗性", "魔抗", "物理防禦", "魔法防禦", "物理防御", "魔法防御", "armor", "magicresist", "magicresistance"),
    "韧性": ("韧性", "韌性", "行動妨害耐性", "tenacity"),
    "穿甲": ("穿甲", "物理致命", "脅威", "lethality"),
    "治疗护盾": ("治疗与护盾强度", "治療與護盾量", "治疗和护盾强度", "体力回復&シールド効果", "heal&shieldpower"),
}


def shard_profile(build, roles, metadata):
    """优先尊重玩家选择，流派名不明确时再用核心装备和英雄定位。"""
    name = getattr(build, "name", "").lower()
    for profile, words in (("战士", ("战士", "重装", "半肉")),
                           ("坦克", ("坦克", "肉", "坦度", "心之钢")),
                           ("辅助", ("辅助", "奶妈", "护盾")),
                           ("法师", ("法师", "法术", "法强", "法穿", "ap")),
                           ("射手", ("射手", "暴击", "攻速", "特效", "adc")),
                           ("刺客", ("刺客", "穿甲"))):
        if any(word in name for word in words):
            return profile
    if getattr(build, "key", "").lower() == "ap":
        return "法师"
    tags = [(metadata.get(str(item.id)) or {}).get("types") or ()
            for item in (getattr(build, "core", ()) or getattr(build, "items", ()))[:3]]
    for profile, stats in (("法师", {"SpellDamage"}), ("射手", {"CriticalStrike", "AttackSpeed"}),
                           ("坦克", {"Armor", "SpellBlock", "MagicResist"}), ("刺客", {"ArmorPenetration"})):
        if sum(not stats.isdisjoint(row) for row in tags) >= 2:
            return profile
    if sum({"Damage", "Health"}.issubset(row) for row in tags) >= 2:
        return "战士"
    role_names = {"marksman": "射手", "mage": "法师", "fighter": "战士", "tank": "坦克",
                  "assassin": "刺客", "support": "辅助"}
    return next((role_names[r] for r in roles if r in role_names), None)


def shard_hints(texts, build, roles, metadata):
    profile = shard_profile(build, roles, metadata)
    preferred = SHARD_PRIORITIES.get(profile, ())
    hints = []
    for text in texts:
        name = "".join(text.lower().split()).replace("＆", "&")
        for suffix in ("碎片", "のかけら", "かけら", "shards", "shard"):
            if name.endswith(suffix):
                name = name.removesuffix(suffix)
                break
        hints.append(next((f"{profile}优先 · {stat}" for stat in preferred if name in _SHARD_NAMES[stat]), ""))
    return tuple(hints)


def _profile(heroes, hid):
    roles = set((heroes.get(hid) or {}).get("roles") or ())
    front = bool(roles & {"tank", "fighter"})
    physical = bool(roles & {"marksman", "fighter", "assassin"})
    magic = "mage" in roles
    # 双修和纯辅助不硬分到任一伤害类型。
    return front, physical and not magic, magic and not physical


def check_team(team, bench, heroes):
    if len(team) != 5 or len(set(team)) != 5 or not all((heroes.get(h) or {}).get("roles") for h in team):
        return "", ()
    front, ad, ap = (sum(group) for group in zip(*(_profile(heroes, h) for h in team)))
    gaps = []
    if not front:
        gaps.append((0, "缺前排"))
    if ad >= 4 and not ap:
        gaps.append((2, "偏物理，缺魔法"))
    if ap >= 4 and not ad:
        gaps.append((1, "偏魔法，缺物理"))
    summary = f"定位参考 · 前排 {front} / 物理 {ad} / 魔法 {ap}"
    if gaps:
        summary += " · " + "、".join(text for _, text in gaps)
    choices = []
    for row in bench:
        hid = row["hero_id"]
        if hid in team or (row.get("win") or 0) < .50:
            continue
        profile = _profile(heroes, hid)
        if any(profile[i] for i, _ in gaps):
            choices.append(row)
    return summary, tuple(r["hero_id"] for r in sorted(choices, key=lambda r: -r["win"])[:3])


def spell_hint(pair, rows, spells):
    if len(pair) != 2:
        return ""
    groups = sort_summoners(rows)
    if not groups or groups[0]["games"] < 1000:
        return ""

    def names(ids):
        return tuple((spells.get(str(i)) or {}).get("name") for i in ids)
    actual = names(pair)
    choices = [names(row["spells"]) for row in groups]
    if not all(actual) or not all(choices[0]) or any(set(actual) == set(group) for group in choices):
        return ""
    return "本人技能 " + "＋".join(actual) + " · 可参考 " + "＋".join(choices[0])


def select_notes(cs, store, styles, show_winrate=True):
    balance = getattr(store, "aram_balance", {})
    brief = getattr(getattr(store, "playstyles", None), "special_brief", None)
    for field in ("team", "bench", "cards"):
        for row in cs.get(field, ()):
            stats = balance.get(row["hero_id"])
            row.update(balance_tag=balance_badge(stats), balance_text=balance_text(stats))
            count, subtitle = brief(row["hero_id"]) if brief else (0, "")
            if count:
                row.update(special_count=count, special_summary=subtitle)
            else:
                row.pop("special_count", None)
                row.pop("special_summary", None)
    summary, fills = check_team([r["hero_id"] for r in cs.get("team", ())], cs.get("bench", ()), store.heroes)
    for row in cs.get("bench", ()):
        if row["hero_id"] in fills:
            row["fills_gap"] = True
    notes = [summary] if summary else []
    side = cs.get("side")
    if show_winrate and side in (1, 2) and styles and styles.hero_id == cs.get("mine"):
        rate = styles.blue_win_rate if side == 1 else styles.red_win_rate
        if rate is not None:
            notes.append(("本人蓝方" if side == 1 else "本人红方") + f" · 英雄胜率 {rate:.1%}")
    if cs.get("mine") and cs.get("my_spells") and hasattr(store, "hero_spells"):
        rows, _ = store.hero_spells(cs["mine"])
        hint = spell_hint(cs["my_spells"], rows, store.spells)
        if hint:
            notes.append(hint)
    return tuple(notes)


def counter_key(hint):
    """本局忽略按威胁英雄或建议类型生效，击杀、阵亡和人数变化不重新提醒。"""
    if hint.startswith("重点提防："):
        return "threat:" + hint.removeprefix("重点提防：").partition("（")[0]
    for prefix, key in (("敌方偏法伤", "magic"), ("敌方偏物理", "physical"),
                        ("回复较多", "heal"), ("多坦克或心之钢", "tank")):
        if hint.startswith(prefix):
            return key
    return hint


def enemy_profile(enemies, heroes, metadata, enemy_scores=()):
    """每件输出成装每类计一票。双修持平不猜，无输出成装才参考职业。"""
    heal = magic = physical = tank = steel = 0
    squishy = 0
    threat = None
    for index, (hid, items) in enumerate(enemies):
        ap_items = ad_items = 0
        tags = set()
        for iid in items:
            row = metadata.get(str(iid)) or metadata.get(str(base_item(iid))) or {}
            if row.get("category") == "complete_equipment" or (
                    not row.get("category") and not row.get("into") and (row.get("total") or 0) >= 2000):
                stats = set(row.get("types") or ())
                tags.update(stats)
                ap_items += bool(stats & {"SpellDamage", "MagicPenetration"})
                ad_items += bool(stats & {"Damage", "CriticalStrike", "ArmorPenetration", "Lethality"})
        if ap_items or ad_items:
            ap, ad = ap_items > ad_items, ad_items > ap_items
        else:
            _, ad, ap = _profile(heroes, hid)
        physical += ad
        magic += ap
        heal += bool(hid in HEALERS or tags & {"LifeSteal", "SpellVamp"})
        heart = 3084 in items or 223084 in items
        steel += heart
        roles = set((heroes.get(hid) or {}).get("roles") or ())
        tank += heart or "tank" in roles
        # 缺英雄资料、前排战士或出了心之钢时，不能根据零坦克推断为全脆皮。
        squishy += bool(roles) and not heart and not roles.intersection(("tank", "fighter"))
        score = enemy_scores[index] if enemy_scores and index < len(enemy_scores) else None
        name = (heroes.get(hid) or {}).get("name")
        if score and name:
            kills, deaths = score
            lead = kills - deaths
            if kills >= 6 and lead >= 4 and (not threat or (lead, kills) > threat[:2]):
                threat = lead, kills, deaths, name, ap, ad
    return dict(tank_count=tank, magic_count=magic, physical_count=physical, heal_count=heal,
                all_squishy=len(enemies) == squishy == 5, steel_count=steel, threat=threat)


def counter_hints(enemies, heroes, metadata, enemy_scores=()):
    return profile_hints(enemy_profile(enemies, heroes, metadata, enemy_scores))


def profile_hints(profile):
    magic, physical = profile["magic_count"], profile["physical_count"]
    threat = profile["threat"]
    notes = []
    if threat:
        _, kills, deaths, name, ap, ad = threat
        kind = "法伤" if ap else "物理" if ad else "类型未定"
        defense = " · 魔抗" if ap else " · 护甲" if ad else ""
        notes.append(f"重点提防：{name}（{kills}/{deaths} · {kind}）{defense}")
    ratio = f"（{magic} AP / {physical} AD）"
    if magic >= 3:
        notes.append(f"敌方偏法伤{ratio} · 魔抗")
    if physical >= 3:
        notes.append(f"敌方偏物理{ratio} · 护甲")
    if profile["heal_count"] >= 2:
        notes.append("回复较多 · 重伤")
    if profile["steel_count"] >= 2 or profile["tank_count"] >= 3:
        notes.append("多坦克或心之钢 · 切坦、对应穿透")
    return tuple(notes)
