"""本机局势修正。只按已核对的强化符文编号匹配，不从名称或实时说明猜测机制。"""

# 只计跨战斗成长及需要持续推进的任务，不计一场战斗内叠满的临时层数。
# 1338 的内置说明为空，按「升级：狂妄」与装备绑定核对。
GROWTH = {
    "1068", "1136", "1152", "1154", "1204", "1338", "1353", "1388", "1390",
    "2055", "2083", "2103", "2116", "3016", "3048", "3053", "3081", "3132",
}
ANTI_TANK = {"1028", "1036", "1084", "1133", "1195", "1996", "2098", "2133"}
MAGIC_RESIST = {"3264"}
ARMOR = {"3265"}
# 珠光护手、易损等能解锁新的暴击方式。急急小子按急速增加移速，不提供急速。
CRIT_ONLY = {"1047"}
HASTE_ONLY = {"1030", "1068", "1103", "1150", "1151", "1388", "2100"}

# 每组至少一方是核心。同组多个伙伴只计一次，已有实测二元连携时不再加分。
SYSTEMS = (
    ("暴击法术", {"1048", "1092", "3123"}, {"1047", "1077", "1336", "3018"}),
    ("攻击特效", {"1029", "2010", "3086"}, {"2016", "3052", "3058"}),
    ("持续灼烧", {"1036", "1045", "2102"}, {"1092"}),
    ("护盾治疗", {"1037", "1076", "1095", "1118", "1141", "2004", "2104", "3149", "3163"},
     {"1005", "3025", "2144"}),
    ("体型生命", {"1041", "1152", "1181", "1353"}, {"1013", "1056", "1375", "3053"}),
)


def adjustments(aid, context, picked, combo_with):
    """返回局势与体系的独立理由。无有效本人快照时保持静默。"""
    if not context:
        return {}
    bonuses = {}
    profile = context.get("enemies_profile") or {}
    if aid in GROWTH and (context.get("level") or 0) >= 11:
        bonuses["growth"] = -1.5, "后期叠层慢"
    if aid in ANTI_TANK:
        if profile.get("tank_count", 0) >= 2:
            bonuses["tank"] = 1.2, "克多前排"
        elif profile.get("tank_count") == 0 and profile.get("all_squishy"):
            bonuses["tank"] = -.8, "敌方全脆皮"
    if ((aid in MAGIC_RESIST and profile.get("magic_count", 0) >= 3)
            or (aid in ARMOR and profile.get("physical_count", 0) >= 3)):
        bonuses["resist"] = .8, "契合敌方伤害"
    if aid in CRIT_ONLY and context.get("crit_full"):
        bonuses["crit"] = -2., "暴击溢出"
    if aid in HASTE_ONLY and (context.get("ability_haste") or 0) >= 460:
        bonuses["haste"] = -1.5, "急速近上限"
    if picked and not combo_with:
        partners = set(picked) - {aid}
        for name, core, related in SYSTEMS:
            if ((aid in core and (partners & core or partners & related))
                    or (aid in related and partners & core)):
                bonuses["system"] = 1., f"体系·{name}"
                break
    return bonuses
