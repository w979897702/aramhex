"""从本地 Wiki 英雄 Lua 数据表提取大乱斗修正，不执行 Lua 代码。

用法：python scripts/update_aram_balance.py Champions.lua --updated 2026-12-08
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path


FIELDS = ("dmg_dealt", "dmg_taken", "healing", "shielding", "ability_haste",
          "tenacity", "total_as", "energyregen_mod")
TOKEN = re.compile(r"""--\[\[.*?\]\]|--[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[a-zA-Z_]\w*|[+-]?\d+(?:\.\d+)?|[{}\[\]=,;]""", re.S)


def parse_lua(text):
    """按花括号层次读取标量，忽略字符串或注释里的伪字段以及其他模式。"""
    tokens = [t for t in TOKEN.findall(text) if not t.startswith("--")]
    stack, heroes = [], {}
    key = None
    for i, token in enumerate(tokens):
        if token == "=":
            key = tokens[i-2 if tokens[i-1] == "]" else i-1].strip("'\"")
        elif token == "{":
            stack.append((key, {}))
            key = None
        elif token == "}":
            if not stack:
                raise ValueError("多余的右括号")
            name, row = stack.pop()
            if name == "aram" and stack:
                stack[-1][1]["aram"] = row
            if "aram" in row and isinstance(row.get("id"), int) and row["id"] > 0:
                values = row["aram"]
                changes = {k: values[k] for k in FIELDS
                           if k in values and values[k] != (0 if k == "ability_haste" else 1)}
                if changes:
                    heroes[str(row["id"])] = changes
            key = None
        elif key:
            if stack and (key == "id" or key in FIELDS) and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", token):
                stack[-1][1][key] = float(token) if "." in token else int(token)
            key = None
    if stack or not heroes:
        raise ValueError("数据不完整或没有匹配的平衡修正")
    return dict(sorted(heroes.items(), key=lambda pair: int(pair[0])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--updated", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "lolhex/data/aram_balance.json")
    args = parser.parse_args()
    data = {"source": "wiki.leagueoflegends.com", "updated": args.updated.isoformat(),
            "heroes": parse_lua(args.input.read_text("utf-8-sig"))}
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
