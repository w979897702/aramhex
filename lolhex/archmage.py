"""大法师双技能循环。冷却表中充能技能已采用每层的充能时间。"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from fractions import Fraction
from math import ceil, isfinite


def minimum_haste(cd_a, cd_b):
    """两次返还各为对方基础冷却的 30%。用十进制原值的分数避免整点多算 1 急速。"""
    a, b = Fraction(str(cd_a)), Fraction(str(cd_b))
    return max(0, ceil(1000 * max(a, b) / (3 * min(a, b))) - 100)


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
class LoopPlan:
    skills: tuple[str, str]
    # 每项依次是两个技能等级、理论急速门槛。
    costs: tuple[tuple[int, int, int], ...]
    minimum: int
    recommendation: str
    warning: str

    def live_status(self, levels, haste):
        if not levels:
            return ""
        i, j = (levels.get(key) for key in self.skills)
        if any(type(n) is not int or n < 0 for n in (i, j)):
            return ""
        reachable = [row for row in self.costs if row[0] >= i and row[1] >= j]
        if not reachable:
            return ""
        # 相同门槛时选择剩余加点次数最少的组合，不建议玩家降级。
        x, y, goal = min(reachable, key=lambda row: (row[2], row[0] + row[1]))
        target = _pair(self.skills, x, y)
        if not i or not j:
            return f"尚未学全 · 目标 {target}，需 {goal} 急速"
        need = next((cost for a, b, cost in reachable if a == i and b == j), None)
        if need is None:
            return ""
        text = _pair(self.skills, i, j)
        if type(haste) in (int, float) and 0 <= haste < 10**9 and isfinite(haste):
            # 避免浮点尾数撑宽浮窗，向下截断保证未达标时不显示为达标。
            current = Decimal(str(haste)).quantize(Decimal("0.01"), rounding=ROUND_DOWN).normalize()
            progress = "已达理论无限循环" if current >= need else f"还差 {need - current:f} 急速"
            text += f" · 急速 {current:f}/{need} · {progress}"
        else:
            text += f" · 需 {need} 急速"
        if goal < need:
            text += f"\n升至 {target} 可降至 {goal} 急速"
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
    costs = tuple((i, j, minimum_haste(x, y))
                  for i, x in enumerate(a, 1) for j, y in enumerate(b, 1)
                  if all(type(t) in (float, int) and 0 < t < 10**6 for t in (x, y)))
    if not costs:
        return None
    minimum = min(cost for _, _, cost in costs)
    pairs = [(i, j) for i, j, cost in costs if cost == minimum]
    limits = len(a), len(b)
    choice = _describe(skills, pairs, limits)
    recommendation = f"推荐卡级 {choice} · 理论最低 {minimum} 急速"
    full = next((cost for i, j, cost in costs if (i, j) == limits), None)
    warning = ""
    if full is not None and full > minimum:
        avoid = []
        for key, limit, ranks in zip(skills, limits, zip(*pairs)):
            if max(ranks) < limit:
                avoid.append(f"勿升{key}，保留1级{key}" if max(ranks) == 1 else f"勿点满{limit}级{key}")
        warning = "、".join(avoid) or "勿同时点满"
        warning += f" · 两招满级需 {full} 急速"
    return LoopPlan(skills, costs, minimum, recommendation, warning)
