"""主界面和可交互浮窗共用的局内手动记录与提示。"""
from html import escape


def augment_links(snap, compact=False):
    if "augment_choices" not in snap:
        return ""
    names = snap["augment_names"]
    picked = snap["picked_augments"]
    sid = snap["match"].session_id
    color = "#8fd5ff" if compact else "#2558b8"

    def links(action, ids):
        return "　".join(f"<a style='color:{color}' href='{action}:{sid}:{i}'>{escape(names[i])}</a>"
                        for i in ids if i.isdecimal())

    choices = links("pick", (i for i in snap["augment_choices"] if i not in picked))
    result = []
    if choices:
        result.append(("点选记录 · " if snap.get("evaluation") else "上轮补记 · ") + choices)
    if picked:
        result.append("已选（点撤销） · " + links("remove", picked))
    return "<br>".join(result)


def counter_text(snap, compact=False):
    hints = snap.get("counter_hints")
    if not hints:
        return ""
    sid = snap["match"].session_id
    color = "#8fd5ff" if compact else "#2558b8"
    return ("敌方倾向参考　" + "、".join(map(escape, hints)) +
            f"　<a style='color:{color}' href='dismiss:{sid}'>忽略</a>")


def handle_link(engine, href):
    action, _, key = href.partition(":")
    if action == "dismiss":
        engine.dismiss_counters(key, engine.snapshot().get("counter_hints", ()))
        return True
    if action in ("pick", "remove"):
        sid, _, aid = key.partition(":")
        engine.record_augment(sid, aid, remove=action == "remove")
        return True
    return False


def gameplay(styles):
    tips = getattr(styles, "gameplay_summary", ())
    return "<b>玩法要点</b><br>" + "<br>".join(escape(t) for t in tips) if tips else ""
