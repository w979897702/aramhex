"""大法师双技能循环。冷却表中充能技能已采用每层的充能时间。"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from fractions import Fraction
from math import ceil, isfinite


# 仅限制展示给玩家的常规急速，保留真实门槛用于比较卡级和升级路径。
HASTE_CAP = 500
PURIST_MAGE_ID = "2018"
_MAGE = "纯粹主义者-术师"


def minimum_haste(cd_a, cd_b, purist_mage=False):
    """术师独立扣除 10% 基础冷却，与互刷返还相加后再反求急速。"""
    a, b = Fraction(str(cd_a)), Fraction(str(cd_b))
    refund = Fraction(3, 10) * min(a, b) / max(a, b)
    if purist_mage:
        refund += Fraction(1, 10)
    return max(0, ceil(100 / refund - 100))


def _over_cap(with_mage):
    if with_mage <= HASTE_CAP:
        return f"超{HASTE_CAP}上限，需{_MAGE}（{with_mage} 急速）"
    return f"超{HASTE_CAP}上限（含{_MAGE}也无法纯靠互刷无缝）"


def _pair(skills, i, j):
    return f"{i}级{skills[0]}+{j}级{skills[1]}"


def _describe(skills, pairs, limits):
    a, b = skills
    xs, ys = (sorted(set(axis)) for axis in zip(*pairs))
    offset = xs[0] - ys[0]
    if (len(pairs) > 1 and all(i - j == offset for i, j in pairs)
            and xs == list(range(xs[0], xs[-1] + 1))):
        if not offset:
            return f"同级{a}+{b} {xs[0]}~{xs[-1]}级均可"
        if len(pairs) > 2:
            higher, lower, span = (a, b, ys) if offset > 0 else (b, a, xs)
            return f"{higher}比{lower}高{abs(offset)}级（{lower}为{span[0]}~{span[-1]}级）"

    def ranks(values, limit, key):
        if len(values) == limit and limit > 1:
            return f"任意级{key}"
        return "、".join(map(str, values)) + f"级{key}"

    if len(pairs) == len(xs) * len(ys):
        return ranks(xs, limits[0], a) + "+" + ranks(ys, limits[1], b)
    return " / ".join(_pair(skills, i, j) for i, j in pairs)


@dataclass(frozen=True)
class _Rank:
    a: int
    b: int
    normal: int
    with_mage: int

    def need(self, has_purist_mage):
        return self.with_mage if has_purist_mage else self.normal


@dataclass(frozen=True)
class LoopPlan:
    skills: tuple[str, str]
    ranks: tuple[_Rank, ...]
    minimum: int
    minimum_purist: int
    recommendation: str
    warning: str

    @property
    def costs(self):
        """保持原有的两技能等级与常规急速门槛查询格式。"""
        return tuple((row.a, row.b, row.normal) for row in self.ranks)

    def live_status(self, levels, haste, has_purist_mage=False):
        if not levels:
            return ""
        i, j = (levels.get(key) for key in self.skills)
        if any(type(n) is not int or n < 0 for n in (i, j)):
            return ""
        reachable = [row for row in self.ranks if row.a >= i and row.b >= j]
        if not reachable:
            return ""
        # 相同门槛时选择剩余加点次数最少的组合，不建议玩家降级。
        best = min(reachable, key=lambda row: (row.need(has_purist_mage), row.a + row.b))
        goal = best.need(has_purist_mage)
        target = _pair(self.skills, best.a, best.b)
        if not i or not j:
            requirement = f"需 {goal} 急速" if goal <= HASTE_CAP else _over_cap(best.with_mage)
            return f"尚未学全 · 目标 {target}，{requirement}"
        rank = next((row for row in reachable if (row.a, row.b) == (i, j)), None)
        if rank is None:
            return ""
        need = rank.need(has_purist_mage)
        text = _pair(self.skills, i, j)
        current = None
        if type(haste) in (int, float) and 0 <= haste < 10**9 and isfinite(haste):
            # 避免浮点尾数撑宽浮窗，向下截断保证未达标时不显示为达标。
            current = Decimal(str(min(haste, HASTE_CAP))).quantize(Decimal("0.01"), rounding=ROUND_DOWN).normalize()
        if need > HASTE_CAP:
            if current is not None:
                text += f" · 急速 {current:f}/{HASTE_CAP}上限"
            if rank.with_mage <= HASTE_CAP:
                text += f" · 需{_MAGE}（{rank.with_mage} 急速）"
            else:
                text += " · 当前等级无法无缝"
        elif current is not None:
            progress = "已达理论无限循环" if current >= need else f"还差 {need - current:f} 急速"
            text += f" · 急速 {current:f}/{need} · {progress}"
        else:
            text += f" · 需 {need} 急速"
        if goal < need:
            if goal <= HASTE_CAP:
                benefit = f"可降至 {goal} 急速"
            elif best.with_mage <= HASTE_CAP:
                benefit = f"可缩小冷却差，带{_MAGE}需 {best.with_mage} 急速"
            else:
                benefit = "可缩小冷却差"
            text += f"\n升至 {target} {benefit}"
        return text


def plan(hero_id, archmage_loop, spell_cooldowns):
    """按表内真实等级枚举。跳过无冷却等级，保留原始等级编号。"""
    skills = tuple(archmage_loop or ())
    if (len(skills) != 2 or skills[0] == skills[1]
            or any(k not in ("Q", "W", "E", "R") for k in skills)):
        return None
    hero = spell_cooldowns.get(str(hero_id)) if isinstance(spell_cooldowns, dict) else None
    if not isinstance(hero, dict):
        return None
    cooldowns = []
    for key in skills:
        spell = hero.get(key)
        cd = spell.get("cd") if isinstance(spell, dict) else None
        if not isinstance(cd, list) or not 1 <= len(cd) <= 6:
            return None
        cooldowns.append(cd)
    a, b = cooldowns
    ranks = tuple(_Rank(i, j, minimum_haste(x, y), minimum_haste(x, y, purist_mage=True))
                  for i, x in enumerate(a, 1) for j, y in enumerate(b, 1)
                  if all(type(t) in (float, int) and 0 < t < 10**6 for t in (x, y)))
    if not ranks:
        return None
    minimum = min(row.normal for row in ranks)
    minimum_purist = min(row.with_mage for row in ranks)
    pairs = [(row.a, row.b) for row in ranks if row.normal == minimum and row.with_mage == minimum_purist]
    limits = len(a), len(b)
    choice = _describe(skills, pairs, limits)
    requirement = (f"理论最低 {minimum} 急速（带{_MAGE} {minimum_purist}）"
                   if minimum <= HASTE_CAP else _over_cap(minimum_purist))
    recommendation = f"推荐卡级 {choice} · {requirement}"
    full = next((row for row in ranks if (row.a, row.b) == limits), None)
    warning = ""
    if full is not None and (full.normal > minimum or full.with_mage > minimum_purist):
        avoid = []
        for key, limit, levels in zip(skills, limits, zip(*pairs)):
            if max(levels) < limit:
                avoid.append(f"勿升{key}，保留1级{key}" if max(levels) == 1 else f"勿点满{limit}级{key}")
        warning = "、".join(avoid) or "勿同时点满"
        if full.normal > HASTE_CAP:
            warning += f" · 两招满级{_over_cap(full.with_mage)}"
        else:
            warning += f" · 两招满级需 {full.normal} 急速（带{_MAGE} {full.with_mage}）"
    return LoopPlan(skills, ranks, minimum, minimum_purist, recommendation, warning)
