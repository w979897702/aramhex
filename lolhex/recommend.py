"""三选一评分：以本英雄的海克斯胜率为主，官方层级只做兜底。

数据来源（依次）：
1. 统计数据：本英雄 × 这个海克斯的胜率（可按分段）；
2. 腾讯官方层级 S/A/B/C（没有胜率时粗估）；
3. 未识别英雄时：统计数据里这个海克斯在所有英雄上的合计胜率。

分数 = 相对该英雄基准胜率的Δ胜率（百分点）：
1. 贝叶斯平滑：smoothed = (胜率×场次 + 基准×k) / (场次 + k)，k 默认 300，小样本的高胜率会被拉回基准附近。
2. Δ = smoothed − 该英雄基准胜率。
3. 样本分档：<250 局仅参考、250–999 中等、≥1000 充足，显示在界面上。
4. 首选只在样本充足（≥1000 局）的海克斯里挑：冷门海克斯偶尔胜率高，多半是局数少碰巧打出来的。
   比同屏其他海克斯少一个数量级以上（<1/10）的，标"样本太少"并提示刷新，不管胜率多高；
   只是不足 1000 局的，不当首选、标"样本偏少"。三张都不足时仍正常比较，但明确仅供参考。
选取率只展示，不进分数：常拿不代表强。
选了分段时：「这个海克斯比英雄平均高多少」按分段局数把分段和全体综合，
Δ = w·Δ分段 + (1−w)·Δ全体，w = 分段局数 / (分段局数 + K)，K 由数据自己估（public._band_shrink）。
分段对英雄强弱影响大，对同一英雄几个海克斯谁好影响小得多（16.20：前 5% 和娱乐局比，海克斯优势真实差别约 1 个点），
所以分段里几十局的海克斯基本按全体数据算，局数多了才按分段；样本分档和首选门槛按全体局数。显示的胜率、局数仍是分段的原始数。
过渡数据里暂用测试服统计的新海克斯（数据集 provisional_augments）：先用它在测试服所有英雄上的合计胜率打底
（底 = 英雄基准 + 合计胜率相对 50% 的差，按合计局数平滑），再用本英雄在测试服的局数微调；
不参与上面的样本分档和"样本太少"判断，也不参与同稀有度胜率排名（不是同一个版本的数据），理由里写明测试服数据。
统计里剔除的海克斯（数据集 excluded_augments，如尊我为王：完成任务后被替换，局末数据不准）标「无数据」，
不打分、不用官方层级兜底、不参与首选比较。新海克斯（腾讯列表 isPBE/isNew，或整份统计里一局都没有）也标「无数据」。
"""

from __future__ import annotations

from .data.tencent import RARITY_CN
from . import augment_context, item_rules

TIER_PP = {"S": 1.5, "A": 0.5, "B": -0.5, "C": -1.5, "D": -2.5}
REROLL_BELOW = -0.5  # 低于英雄基准 0.5pp 以上：可考虑刷新
REROLL_GAP = 2.0     # 比首选低 2pp 以上：可考虑刷新
RELIABLE_GAMES = 1000  # 本英雄局数达到这个数才能当首选
TOO_FEW_RATIO = 0.1    # 局数不到同屏最多那张的 1/10：样本太少，提示刷新
NODATA_NOTE = "完成任务即被替换，无可靠数据"
NEW_NOTE = "新海克斯，还没有数据"
PBE_NOTE = "测试服数据，样本少"
# 五杀乐队（海斗 4.0）：三选一里的「重型 / 力量 / 鞭挞」三张卡分别强化 Q / W / E，「厄运」强化 R。
# 卡面标题是技能图标，只看名字不知道强化哪个技能，所以显示时补上
PENTAKILL = {"3170": "Q", "3171": "W", "3172": "E", "3173": "R"}
HIDDEN_AUGMENTS = {"3176"}  # 五杀乐队的内部标记，没有名字，不当海克斯显示
WEAPON_OF_DESTINY = "3081"
PBE_DISPLAY_MIN_GAMES = 30


def win_text(row: dict) -> str:
    """显示口径独立于打分；新海克斯本英雄不足 30 局时明确显示全英雄胜率。"""
    if row.get("display_win_scope") == "global":
        return f"全英雄胜率{row['display_win'] * 100:.1f}% · 本英雄{row.get('games') or 0}局"
    if row.get("basis") == "pbe" and (row.get("games") or 0) < PBE_DISPLAY_MIN_GAMES:
        return f"全英雄胜率{row['pbe_win'] * 100:.1f}% · 本英雄{row.get('games') or 0}局"
    if not row.get("games") and row.get("win_all") is not None:
        return f"全体胜率{row['win_all'] * 100:.1f}%"
    return f"胜率{row['win'] * 100:.1f}%" if row.get("win") is not None else ""


def display_name(aid: str, name: str) -> str:
    """「重型」→「重型（强化 Q）」；其他海克斯原样。"""
    return f"{name}（强化 {PENTAKILL[aid]}）" if aid in PENTAKILL and name else name


def augment_name(store, aid):
    from .i18n import chinese_augment_name
    name = (store.augments.get(aid) or {}).get("name") or chinese_augment_name(aid) or aid
    return display_name(aid, name)


def pentakill_rates(store, hero_id: str | None) -> dict | None:
    """本英雄（没认出英雄时用全英雄）选五杀乐队 Q / W / E / R 的局数和胜率。一项数据都没有返回 None。
    用全体数据（不分分段）：这几张卡局数本来就少，再分段更不可信。"""
    if hero_id:
        get_all = getattr(store, "win_data_all", None)
        ag = (get_all(hero_id) if get_all else None) or store.win_data(hero_id) or {}
        augs = ag.get("augments") or {}
    else:
        augs = store.ranks.get("augments") or {}
    provisional = store.provisional_augments() if hasattr(store, "provisional_augments") else {}
    rows = []
    for aid, key in PENTAKILL.items():
        a = augs.get(aid) or {}
        if a.get("games") and a.get("win") is not None:
            rows.append({"augment_id": aid, "key": key, "name": (store.augments.get(aid) or {}).get("name") or key,
                         "games": a["games"], "win": a["win"]})
    if not rows:
        return None
    return {"hero": bool(hero_id), "pbe": any(r["augment_id"] in provisional for r in rows), "rows": rows}


def pentakill_text(pk: dict | None) -> str:
    """「五杀乐队（本英雄）：Q 51.2%（3200 局）　W …」，界面直接用。"""
    if not pk:
        return ""
    parts = [f"{r['key']} {r['win'] * 100:.1f}%（{r['games']} 局）" for r in pk["rows"]]
    who = "本英雄" if pk["hero"] else "全英雄"
    return f"五杀乐队（{who}{'，测试服数据' if pk['pbe'] else ''}）：" + "　".join(parts)


def sample_level(games: int | None) -> str:
    if not games:
        return "none"
    if games < 250:
        return "low"
    if games < 1000:
        return "medium"
    return "high"


SAMPLE_CN = {"none": "无样本", "low": "样本少，仅参考", "medium": "样本中等", "high": "样本充足"}


def smoothed_delta(win: float | None, games: int | None, base: float | None, k: int) -> float | None:
    """贝叶斯平滑后的Δ胜率（百分点）。"""
    if win is None or base is None or not games:
        return None
    s = (win * games + base * k) / (games + k)
    return (s - base) * 100


def win_ranks(augments: dict, static: dict) -> dict:
    """本英雄同稀有度里按原始胜率排名；胜率相同名次相同。"""
    groups = {}
    for aid, stats in augments.items():
        win = stats.get("win")
        rarity = (static.get(aid) or {}).get("rarity")
        if rarity and type(win) in (int, float) and 0 <= win <= 1 and stats.get("games", 0) > 0:
            groups.setdefault(rarity, []).append((aid, win))
    ranks = {}
    for rows in groups.values():
        rows.sort(key=lambda row: (-row[1], row[0]))
        previous = None
        rank = 0
        for position, (aid, win) in enumerate(rows, 1):
            if previous is None or win != previous:
                rank = position
            ranks[aid] = {"rank": rank, "rank_total": len(rows), "rank_basis": "hero_rarity_win_rate"}
            previous = win
    return ranks


def band_blend(store, hero_id: str | None, ag: dict | None, k: int) -> dict | None:
    """选了分段时，本英雄每个海克斯的综合Δ（见文件开头）；没选分段或数据不全返回 None。"""
    if not hero_id or not ag or not ag.get("band") or ag.get("sample_win") is None or not hasattr(store, "win_data_all"):
        return None
    allw = store.win_data_all(hero_id)
    K = store.band_shrink()
    if not allw or not K or allw.get("sample_win") is None:
        return None
    band_augs = ag.get("augments") or {}
    out = {}
    for aid, x in (allw.get("augments") or {}).items():
        d_all = smoothed_delta(x.get("win"), x.get("games"), allw["sample_win"], k)
        if d_all is None:
            continue
        b = band_augs.get(aid) or {}
        nb = b.get("games") or 0
        if nb and b.get("win") is not None:
            w = nb / (nb + K)
            d = w * (b["win"] - ag["sample_win"]) * 100 + (1 - w) * d_all
        else:
            w, d = 0.0, d_all
        out[aid] = {"delta": d, "weight": w, "games": nb or None, "win": b.get("win") if nb else None,
                    "games_all": x["games"], "win_all": x["win"]}
    return out


def _provisional(r: dict, p: dict, mine: dict | None, base: float | None, k: int) -> dict:
    """暂用测试服统计的新海克斯：合计胜率打底，本英雄测试服局数微调。"""
    n_all, w_all = p["games"], p["win_rate"]
    lift = (w_all - 0.5) * n_all / (n_all + k)   # 合计胜率相对 50% 的差，局数少时往 0 收
    ref = 0.5 if base is None else base
    prior = ref + lift
    n = (mine or {}).get("games") or 0
    win = (mine or {}).get("win")
    smoothed = (win * n + prior * k) / (n + k) if n and win is not None else prior
    d = (smoothed - ref) * 100
    r.update(score=round(d, 2), basis="pbe", source="pbe", sample="low", games=n or None, win=win,
             pbe_games=n_all, pbe_win=w_all)
    r["reasons"].append(f"测试服：全英雄 {n_all} 人次胜率 {w_all * 100:.1f}%"
                        + (f"，本英雄 {n} 局 {win * 100:.1f}%" if n and win is not None else "，本英雄没有局")
                        + f"，较英雄基准 {d:+.1f}pp（{PBE_NOTE}）")
    return r


def _cards(slots) -> str:
    return "四张" if len(slots) == 4 else "三张"


def _promotion_title(card):
    return {"combo": "连携首选", "item": "装备首选", "context": "局势首选",
            "system": "体系首选"}.get(card.get("synergy_kind"), "流派首选")


def promoted_label(card):
    """卡面警示优先于绿色联动首选标签。"""
    if card.get("synergy_promoted") and card.get("conclusion") in (None, "", "必留·别刷"):
        return _promotion_title(card)
    return ""


def _combo_text(detail, show_winrate):
    text = f"连携「{detail['partner_name']}」"
    if show_winrate:
        text += f"{detail['win_rate']:.1%}"
    return text


def advice_text(ev, show_winrate=True):
    text = ev["advice"]
    if not show_winrate:
        # 界面设置可能在快照生成之后切换。
        for card in ev["slots"]:
            detail = card.get("combo_details")
            if detail:
                text = text.replace(_combo_text(detail, True), _combo_text(detail, False))
    return text


def synergy_badges(card, show_winrate=True):
    badges = []
    promoted = card.get("synergy_kind") if card.get("synergy_promoted") else None
    if card.get("combo_details"):
        badges.append(("已选" if promoted != "combo" else "") + _combo_text(
            card["combo_details"], show_winrate and not card.get("hide_synergy_rate")))
    elif card.get("combo_with"):
        badges.append("已选连携")
    if card.get("flow_synergy") and promoted != "flow":
        badges.append("流派契合")
    if card.get("alt_flow"):
        name = card["alt_flow"][1]
        badges.append("偏" + (name if len(name) <= 6 else name[:5] + "…"))
    if card.get("item_synergy") and promoted != "item":
        badges.append("装备契合")
    if promoted and promoted != "combo":
        badges.insert(0, card["synergy_reason"])
    return list(dict.fromkeys((*card.get("context_badges", ()), *badges)))


def _conclusions(ev):
    """只标记展示结论。流派资料可能晚于评分到达，重算时从原始建议开始。"""
    rows = ev["slots"]
    best = next((r for r in rows if r.get("verdict") == "best"), None)
    if not best:
        return
    ev["advice"] = ev.pop("_base_advice", ev["advice"])
    for row in rows:
        row.pop("conclusion", None)

    def reliable(row):
        return (row.get("score") is not None and row.get("basis") == "hero_win"
                and (row.get("games") or 0) >= RELIABLE_GAMES
                and not row.get("thin") and not row.get("sample_warning"))

    def position(row):
        rank, total = row.get("rank"), row.get("rank_total")
        if (row.get("rank_basis") == "hero_rarity_win_rate" and rank and total and 0 < rank <= total):
            return rank / total
        return None

    def required(row):
        return any(tag == "必备" for tag, _, _ in row.get("special_matches", ()))

    def score(row):
        return row.get("effective_score", row["score"])

    for row in rows:
        if reliable(row) and score(row) <= -2.5:
            row["conclusion"] = "⚠ 慎选"
    if best.get("sample_warning"):
        return
    top = position(best)
    if reliable(best) and (required(best) or (
            top is not None and best["rank_total"] >= 5 and top <= .15 and score(best) >= 2.5)):
        best["conclusion"] = "必留·别刷"
        ev["_base_advice"] = ev["advice"]
        ev["advice"] += " · 必留·别刷"
    elif (len(rows) in (3, 4) and all(row.get("score") is not None and row.get("verdict") not in ("unknown", "nodata")
                                    for row in rows)
          and not any(required(row) for row in rows)
          and (all(score(row) < REROLL_BELOW for row in rows)
               or all(score(row) < 0 and (position(row) or 0) > .55 for row in rows))):
        best["conclusion"] = "建议刷新" + (" · ⚠ 慎选" if best.get("conclusion") else "")
        ev["_base_advice"] = ev["advice"]
        ev["advice"] = f"{_cards(rows)}都不理想，建议刷新；若不刷新，" + ev["advice"]


def _combo(card, styles, picked, names):
    aid = str(card["augment_id"])
    partners = {}
    for pair in getattr(styles, "combinations", ()):
        if (aid not in pair.ids or pair.games < max(pair.minimum, 100)
                or type(pair.win_rate) not in (float, int) or not 0 <= pair.win_rate <= 1):
            continue
        for other in pair.ids:
            if other != aid and other in picked:
                partners[other] = max((pair.win_rate, pair.games), partners.get(other, (0, 0)))
    if not partners:
        return None
    card["combo_with"] = tuple(sorted(partners))
    partner = max(partners, key=partners.get)
    rate, games = partners[partner]
    return dict(partner_id=partner, partner_name=item_rules.augment_label(partner, names),
                win_rate=rate, games=games)


def _synergy_pool(card):
    return (card.get("basis") == "hero_win" and card.get("score") is not None
            and not card.get("thin") and not card.get("sample_warning")
            and card.get("verdict") not in ("unknown", "nodata") and bool(card.get("augment_id")))


def _decorate_card(card, styles, build, flow, locked_key, picked, owned, names, base, show_winrate, metadata,
                   context):
    aid = str(card["augment_id"])
    bonuses = {}
    detail = _combo(card, styles, picked, names)
    if detail:
        card["combo_details"] = detail
        card["hide_synergy_rate"] = not show_winrate
        # 已计入单卡的正收益不再重复奖励。先算真实超额，再以组合局数收缩。
        lift = round((detail["win_rate"] - base) * 100, 10)
        games = detail["games"]
        excess = max(0., lift - max(card.get("score") or 0., 0.))
        bonus = min(4.5, max(.8 if lift >= 2 else 0., excess * games / (games + 300)))
        bonuses["combo"] = bonus, _combo_text(detail, show_winrate)
    row = flow.get(aid)
    if row:
        delta = card["flow_delta"] = row.flow_delta
        weight = row.games / (row.games + 300)
        if delta >= .02:
            card["flow_synergy"] = True
            bonuses["flow"] = min(2.5, delta * 50 * weight), f"契合「{build.name}」"
        elif delta <= -.03 and row.games >= max(row.minimum, 300):
            bonuses["flow"] = max(-1.5, delta * 35 * weight), f"与「{build.name}」契合偏低"
    matches = []
    for sp in getattr(styles, "specials", ()):
        if item_rules.matches_augment(aid, card.get("name"), sp.required_augments, sp.required_ids):
            tag = "必备"
        elif item_rules.matches_augment(aid, card.get("name"), sp.priority_augments, sp.priority_ids):
            tag = "优先"
        else:
            continue
        matches.append((tag, sp.key, sp.name))
        if sp.key == locked_key:
            bonuses["special"] = (3.5 if tag == "必备" else 1.5), f"「{sp.name}」{tag}"
    if matches:
        card["special_matches"] = sorted(matches, key=lambda entry: entry[0] != "必备")
    matched = item_rules.AUGMENT_ITEMS.get(aid, set()).intersection(owned)
    if matched:
        card["item_synergy"] = True
        name = item_rules.owned_augment_item_name(aid, matched, metadata)
        bonuses["item"] = 1.2, f"已购「{name}」" if name else "已购装备契合"
    if not _synergy_pool(card):
        return
    extras = augment_context.adjustments(aid, context, picked, card.get("combo_with"))
    if extras:
        card["context_badges"] = tuple(label for _, label in extras.values())
        card["context_bonus"] = max(-3., min(3., sum(value for value, _ in extras.values())))
        for value, label in extras.values():
            card.setdefault("reasons", []).append(f"{label} {value:+.2f} 分")
    total = sum(value for value, _ in bonuses.values()) + card["context_bonus"]
    total = round(max(-7., min(7., total)), 10)
    card.update(synergy_bonus=total, effective_score=round(card["score"] + total, 10))
    if total:
        contributions = bonuses | extras
        key = (max if total > 0 else min)(contributions, key=lambda k: contributions[k][0])
        kind = "context" if key in extras and key != "system" else key
        card.update(synergy_kind=kind, synergy_reason=contributions[key][1])
    for value, reason in bonuses.values():
        if value:
            card.setdefault("reasons", []).append(f"{reason} {value:+.2f} 分")


def _rerank(ev, pool):
    rows = ev["slots"]
    original = next((r for r in rows if r.get("verdict") == "best"), None)
    if original is None:
        original = next((r for i, r in enumerate(rows) if i == ev.get("best_index")), None)
    best = max(pool, key=lambda r: (r["effective_score"], r is original))
    if original is not None and not _synergy_pool(original):
        # 测试服等兜底评分仍可保留原首选，不能仅因未参与联动就失去首选。
        if (best["synergy_bonus"] <= 0 or original.get("score") is None
                or best["effective_score"] <= original["score"]):
            return
    ev["best_index"] = best.get("index", rows.index(best))
    for row in rows:
        if row is best:
            row["verdict"] = "best"
        elif row.get("score") is not None and row.get("verdict") not in ("unknown", "nodata"):
            score = row["effective_score"]
            reroll = (row.get("thin") == "too_few" or score < REROLL_BELOW
                      or score <= best["effective_score"] - REROLL_GAP)
            row["verdict"] = "reroll" if reroll else "ok"
    # 去掉上一轮结论的包装，保留原建议中的样本、分段和来源说明。
    advice = ev.pop("_base_advice", ev.get("advice") or f"首选「{best.get('name') or '未识别'}」")
    if original and best is not original:
        best["synergy_promoted"] = True
        if best["synergy_bonus"] <= 0 and original["synergy_bonus"] < 0:
            # 原首选被降权时，说明它的扣分原因，不能虚构新首选的正收益。
            best["synergy_kind"] = original["synergy_kind"]
            why = "与当前流派契合偏低" if original["synergy_kind"] == "flow" else original["synergy_reason"]
            best["synergy_reason"] = f"「{original.get('name')}」{why}"
        reason = best.get("synergy_reason") or "综合得分更高"
        advice = f"{_promotion_title(best)}「{best.get('name') or '未识别'}」 · {reason}"
        best.setdefault("reasons", []).append(advice)
    elif best["synergy_bonus"] > 0 and best.get("synergy_reason"):
        advice += " · " + best["synergy_reason"]
    ev["advice"] = advice


def decorate_synergies(evaluation, styles, owned, picked_augments=(), active=None, *,
                       augment_names=None, show_winrate=True, metadata=None, context=None):
    """仅在展示快照上计算联动，原单卡分与屏幕列顺序始终不变。"""
    if not evaluation:
        return
    picked = tuple(dict.fromkeys(map(str, picked_augments)))
    build = styles.select(active) if getattr(styles, "builds", ()) else None
    locked_key = active if any(sp.key == active for sp in getattr(styles, "specials", ())) else None
    regular_builds = () if locked_key else getattr(styles, "builds", ())
    if not locked_key:
        locked = item_rules.picked_special(styles, picked, augment_names)
        locked_key = locked.style_key if locked else None
    flow = item_rules.flow_scores(build)
    # 其他常规流派只作展示，不计入当前流派的联动分。
    alternatives = {}
    for other in regular_builds:
        if other is build:
            continue
        for aid, row in item_rules.flow_scores(other).items():
            if row.flow_delta >= .025 and (aid not in alternatives or row.flow_delta > alternatives[aid][2]):
                alternatives[aid] = (other.key, other.name, row.flow_delta)
    base = evaluation.get("base_win")
    if type(base) not in (float, int) or not 0 <= base <= 1:
        base = .5
    rows = evaluation.get("slots", ())
    # 同一组卡片重新装饰时，从单卡结论出发，断联后不沿用上一次的局势首选。
    if "_initial_ranking" in evaluation:
        index, advice, verdicts = evaluation["_initial_ranking"]
        evaluation.update(best_index=index, advice=advice)
        evaluation.pop("_base_advice", None)
        for row, verdict in zip(rows, verdicts):
            row["verdict"] = verdict
    elif "advice" in evaluation:
        evaluation["_initial_ranking"] = (
            evaluation.get("best_index"), evaluation.get("_base_advice", evaluation["advice"]),
            tuple(r.get("verdict") for r in rows))
    for card in rows:
        # 同一展示快照切换流派时，只保留原单卡理由，避免旧装备与流派说明残留。
        if "_base_reason_count" in card:
            del card.get("reasons", [])[card.pop("_base_reason_count"):]
        if not show_winrate and card.get("reasons"):
            card["reasons"] = [reason for reason in card["reasons"] if "%" not in reason]
        reason_count = len(card.get("reasons", ()))
        for key in ("alt_flow", "flow_synergy", "item_synergy", "combo_with", "hide_synergy_rate",
                    "special_matches", "synergy_reason", "context_badges"):
            card.pop(key, None)
        card.update(synergy_bonus=0., context_bonus=0., effective_score=card.get("score"), synergy_promoted=False,
                    synergy_kind=None, flow_delta=None, combo_details=None)
        if card.get("augment_id"):
            _decorate_card(card, styles, build, flow, locked_key, picked, owned or (), augment_names,
                           base, show_winrate, metadata, context)
            alt = alternatives.get(str(card["augment_id"]))
            if alt and not card.get("flow_synergy"):
                card["alt_flow"] = alt
                reason = f"更偏向「{alt[1]}」"
                if show_winrate:
                    reason += f"（该流派相对胜率 {alt[2]:+.1%}）"
                card.setdefault("reasons", []).append(reason)
        card["_base_reason_count"] = reason_count
    pool = [r for r in rows if _synergy_pool(r)]
    if any(r["synergy_bonus"] for r in pool):
        _rerank(evaluation, pool)
    if "advice" in evaluation:
        _conclusions(evaluation)


def decorate_destiny(evaluation, active, first_legendary, styles=None):
    """仅改界面快照中命运之武器的提示，统计得分及引擎缓存保持原样。"""
    from .item_rules import base_item
    mapping = {"ap": "AP", "ad": "AD", "crit": "AD", "lethality": "AD",
               "fighter": "AD", "tank": "坦克", "support": "辅助"}
    group = mapping.get((active or "").lower(), active)
    if styles:
        name = styles.select(active).name
        for key, value in (("法术", "AP"), ("法师", "AP"), ("暴击", "AD"), ("穿甲", "AD"),
                           ("物理", "AD"), ("战士", "AD"), ("坦克", "坦克"), ("辅助", "辅助")):
            if key in name:
                group = value
                break
    for card in (evaluation or {}).get("slots", ()):
        if str(card.get("augment_id")) != WEAPON_OF_DESTINY:
            continue
        hint = card.get("item_hint")
        if not hint:
            continue
        rows = hint.get("items")
        if not rows:
            continue
        for row in rows:
            style = row.get("style_key") or row.get("style")
            if style and style != "不拆" and style == group:
                row["preferred"] = True
        rows.sort(key=lambda row: not row.get("preferred"))
        if first_legendary:
            hit = any(base_item(int(r["item"])) == base_item(first_legendary) for r in rows)
            hint["inventory_note"] = "已出首件命中" if hit else "已有其他传说装（不触发命运之武器首件）"


def evaluate(store, hero_id: str | None, slots: list[str | None], k: int = 300) -> dict:
    # 重算也会由界面点击触发；网络更新交给 Engine 的后台预取。
    hero = store.hero(hero_id, allow_network=False) if hero_id else None
    ag = store.win_data(hero_id, allow_network=False) if hero_id else None
    label = (ag or {}).get("label") or "统计数据"
    ag_augs = (ag or {}).get("augments") or {}
    excluded = store.excluded_augments()
    provisional = store.provisional_augments() if hasattr(store, "provisional_augments") else {}
    # 排名只在正式服统计的海克斯之间排：测试服的新海克斯不是同一个版本的数据，只显示测试服胜率、不排名；
    # 剔除的不参与。4.0 删掉的海克斯过渡数据里已经去掉，名次的分母跟着变
    blend = band_blend(store, hero_id, ag, k)
    rank_src = ({aid: {"win": max(0.0, min(1.0, ag["sample_win"] + v["delta"] / 100)),
                       "games": v["games_all"]} for aid, v in blend.items()}
                if blend is not None else ag_augs)
    ranks_by_win = win_ranks({aid: s for aid, s in rank_src.items() if aid not in provisional and aid not in excluded},
                             store.augments)
    base = (ag or {}).get("sample_win")
    if base is None and hero_id:
        base = ((store.ranks.get("heroes") or {}).get(str(hero_id)) or {}).get("win")
    official = {a["id"]: a for a in (hero or {}).get("augments", [])}
    rarity_total: dict[str, int] = {}
    for a in official.values():
        if a.get("tier") and a.get("rarity"):
            rarity_total[a["rarity"]] = rarity_total.get(a["rarity"], 0) + 1
    global_augs = store.ranks.get("augments") or {}
    total_games = sum(g.get("games") or 0 for g in global_augs.values())
    global_mean = (sum(g["win"] * g["games"] for g in global_augs.values() if g.get("games")) / total_games
                   if total_games else None)

    results = []
    for idx, aid in enumerate(slots):
        r: dict = {"index": idx, "augment_id": aid, "score": None, "basis": None,
                   "verdict": "unknown", "reasons": []}
        if not aid:
            r["reasons"].append("未识别")
            results.append(r)
            continue
        meta = store.augments.get(aid, {})
        if not meta.get("name"):
            from .i18n import chinese_augment_name  # 腾讯资料还没有（测试服新海克斯）：用拳头的简中名
            meta = {**meta, "name": chinese_augment_name(aid) or aid}
        r.update(name=display_name(aid, meta.get("name", aid)), rarity=meta.get("rarity"), icon=meta.get("icon"),
                 desc=meta.get("desc", ""))
        if aid == WEAPON_OF_DESTINY and hero_id and hasattr(store, "augment_items"):
            hint = store.augment_items(hero_id, aid)
            if hint:
                r["item_hint"] = hint
        if aid in excluded:
            r.update(verdict="nodata", basis="excluded")
            r["reasons"].append(NODATA_NOTE)
            results.append(r)
            continue
        if aid in provisional:
            results.append(_provisional(r, provisional[aid], ag_augs.get(aid), base, k))
            continue
        t = official.get(aid)
        if t:
            r.update(tier=t.get("tier"), pick=t.get("pick"))
        if aid in ranks_by_win:
            r.update(ranks_by_win[aid])
            r["reasons"].append(f"本英雄{RARITY_CN.get(r.get('rarity'), '')}胜率第{r['rank']}/{r['rank_total']}")
        elif t and t.get("rank") and t.get("tier"):
            rarity = t.get("rarity") or meta.get("rarity")
            r.update(rank=t["rank"], rank_total=rarity_total.get(rarity))
            r["reasons"].append(f"官方{RARITY_CN.get(rarity, '')}第{t['rank']}/{rarity_total.get(rarity, '?')}"
                                f"（{t['tier']}级）")

        # 1) 本英雄胜率（选了分段：分段和全体按局数综合）
        a = ag_augs.get(aid)
        bl = (blend or {}).get(aid)
        if bl and base is not None:
            d = bl["delta"]
            r.update(win=bl["win"], games=bl["games"], games_all=bl["games_all"], win_all=bl["win_all"],
                     sample=sample_level(bl["games_all"]), source="public", band_weight=round(bl["weight"], 3))
            band_part = (f"{label} {bl['games']}局胜率 {bl['win'] * 100:.1f}%" if bl["games"] else f"{label}没有局")
            r["reasons"].append(f"{band_part}；全体 {bl['games_all']}局胜率 {bl['win_all'] * 100:.1f}%；"
                                f"按局数综合较英雄基准 {d:+.1f}pp")
            r["score"] = round(d, 2)
            r["basis"] = "hero_win"
        elif a and a.get("win") is not None and a.get("games") and base is not None:
            d = smoothed_delta(a["win"], a["games"], base, k)
            r.update(win=a["win"], games=a["games"], sample=sample_level(a["games"]), source="public")
            r["reasons"].append(f"本英雄胜率 {a['win'] * 100:.1f}%（{a['games']}局，{SAMPLE_CN[r['sample']]}，"
                                f"{label}），平滑后较英雄基准 {d:+.1f}pp")
            r["score"] = round(d, 2)
            r["basis"] = "hero_win"
        # 2) 未识别英雄：所有英雄合计的胜率
        if r["score"] is None and not hero_id:
            g = global_augs.get(aid)
            if g and g.get("win") is not None and global_mean is not None:
                d = (g["win"] - global_mean) * 100
                r.update(win=g["win"], games=g.get("games"), score=round(d, 2), basis="global_win")
                r["reasons"].append(f"全英雄胜率 {g['win'] * 100:.1f}%，较平均 {d:+.1f}pp")
        # 3) 只有官方层级
        if r["score"] is None and r.get("tier") in TIER_PP:
            r["score"] = TIER_PP[r["tier"]]
            r["basis"] = "tier_only"
            r["reasons"].append("没有胜率数据，按官方层级估计，可信度低")
        # 4) 新海克斯（测试服 / 刚上线）：统计里还没有，不当成「几乎不选」去扣分。
        #    腾讯上线后可能去掉 isPBE 标记，所以整份统计里一局都没有的也算新的
        if r["score"] is None and (meta.get("new") or (global_augs and aid not in global_augs)):
            r.update(verdict="nodata", basis="new")
            r["reasons"].append(NEW_NOTE)
            results.append(r)
            continue
        if r["score"] is None:
            if hero_id and (official or ag):
                r["score"] = -3.0
                r["basis"] = "rare"
                r["reasons"].append("该英雄几乎不选，数据不足")
            else:
                r["reasons"].append("暂无可靠数据")
        results.append(r)

    # 正式服的新海克斯也沿用明确的显示口径；不改原始 win、局数、打分和首选规则。
    for r in results:
        aid = r.get("augment_id")
        g = global_augs.get(aid) or {}
        if ((store.augments.get(aid) or {}).get("new") and r.get("basis") == "hero_win"
                and (r.get("games") or 0) < PBE_DISPLAY_MIN_GAMES and g.get("games")
                and g.get("win") is not None):
            r.update(display_win_scope="global", display_win=g["win"])
    scored = [r for r in results if r["score"] is not None]
    # 样本够不够按全体局数（选了分段时分数主要来自全体数据），没选分段就是本身的局数
    hero_games = [r.get("games_all") or r.get("games") or 0 for r in scored if r.get("basis") == "hero_win"]
    most = max(hero_games, default=0)
    for r in scored:
        if r.get("basis") != "hero_win":
            continue
        g = r.get("games_all") or r.get("games") or 0
        if g < RELIABLE_GAMES:
            # 可信度提示独立于同屏比较：三张都不满 1000 局也不能隐藏样本不足。
            # 分数、候选池和分段综合仍沿用原规则。
            r["sample_warning"] = True
        if most >= RELIABLE_GAMES and g < most * TOO_FEW_RATIO:
            r["thin"] = "too_few"
            r["reasons"].append(f"只有 {g} 局，比同屏其他海克斯少一个数量级以上，胜率不可信")
        elif most >= RELIABLE_GAMES and g < RELIABLE_GAMES:
            r["thin"] = "few"
            r["reasons"].append("同屏有样本充足的海克斯，不作首选")
        if g < RELIABLE_GAMES and r.get("thin") != "too_few":
            r["reasons"].append(f"只有 {g} 局，样本偏少，胜率偶然性大，仅供参考")

    pool = [r for r in scored if not r.get("thin")] or scored
    best = max(pool, key=lambda r: r["score"]) if pool else None
    passed = [r for r in scored if r is not best and r.get("thin") and best is not None and r["score"] > best["score"]]
    for r in scored:
        if r is best:
            r["verdict"] = "best"
        elif r.get("thin") == "too_few":
            r["verdict"] = "reroll"
        elif r["score"] < REROLL_BELOW or r["score"] <= best["score"] - REROLL_GAP:
            r["verdict"] = "reroll"
        else:
            r["verdict"] = "ok"

    if best is None:
        advice = "暂无可靠数据，请自行判断"
    elif len(slots) in (3, 4) and len(scored) == len(slots) and all(r.get("sample_warning") for r in scored):
        advice = f"{_cards(slots)}样本都偏少，「{best.get('name')}」相对好一点，仅供参考"
    elif best.get("sample_warning"):
        advice = f"「{best.get('name')}」样本偏少，相对好一点，仅供参考"
    else:
        advice = f"首选「{best.get('name')}」"
        if passed:
            advice += "；" + "、".join(f"「{r.get('name')}」胜率虽高但" +
                                      {"too_few": "样本太少，不可信"}.get(r["thin"], "样本偏少") for r in passed)
    if best is not None and best.get("basis") == "pbe":
        advice += "（测试服数据）"
    if best is not None and best.get("basis") == "tier_only":
        advice += "（没有胜率数据，按官方层级）"
    if not hero_id:
        advice += "（未识别英雄，按全英雄数据）"

    pentakill = pentakill_rates(store, hero_id) if any(a in PENTAKILL for a in slots if a) else None
    ev = {
        "hero_id": hero_id,
        "base_win": base,
        "slots": results,
        "pentakill": pentakill,
        "best_index": best["index"] if best else None,
        "advice": advice,
        "sources": {"tencent_date": (hero or {}).get("date"), "win_source": label,
                    "data_patch": (ag or {}).get("patch"), "patch": store.static.get("patch")},
    }
    _conclusions(ev)
    return ev
