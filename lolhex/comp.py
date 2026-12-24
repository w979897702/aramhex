"""阵容倾向仅供对照。职业是公开标签，不能代替实际伤害统计。"""

from .panel import sort_summoners

# 有明显治疗或持续回复机制的英雄，避免按战士或辅助标签一概推断。
HEALERS = {"8", "16", "19", "36", "50", "266", "350"}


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


def counter_hints(enemies, heroes, metadata):
    """每位英雄每类最多计一次。装备优先，职业兜底，不保存身份或推断技能状态。"""
    heal = magic = physical = tank = steel = 0
    for hid, items in enemies:
        _, ad, ap = _profile(heroes, hid)
        tags = set()
        for iid in items:
            row = metadata.get(str(iid)) or {}
            if row.get("category") == "complete_equipment" or (row.get("total") or 0) >= 2000:
                tags.update(row.get("types") or ())
        if tags & {"Damage", "SpellDamage"}:
            ad = "Damage" in tags and "SpellDamage" not in tags
            ap = "SpellDamage" in tags and "Damage" not in tags
        physical += ad
        magic += ap
        heal += bool(hid in HEALERS or tags & {"LifeSteal", "SpellVamp"})
        heart = 3084 in items or 223084 in items
        steel += heart
        tank += heart or "tank" in ((heroes.get(hid) or {}).get("roles") or ())
    notes = []
    if heal >= 2:
        notes.append("回复较多 · 重伤")
    if magic >= 3:
        notes.append("偏魔法 · 魔抗")
    if physical >= 3:
        notes.append("偏物理 · 护甲")
    if steel >= 2 or tank >= 3:
        notes.append("多坦克或心之钢 · 切坦、对应穿透")
    return tuple(notes)
