"""从本地 CommunityDragon 单英雄资料重建技能冷却表。

将同一版本的以下文件保存到同一目录，用英雄编号命名：
https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/v1/champions/{hid}.json
运行 python scripts/update_spell_cooldowns.py 资料目录 --updated 2026-12-25
"""
import argparse
import json
from datetime import date
from pathlib import Path


def _values(values, ranks):
    if not isinstance(values, list) or len(values) < ranks:
        return []
    values = values[:ranks]
    if not all(type(x) in (int, float) and 0 <= x < 10**6 for x in values):
        return []
    return values if any(values) else []


def parse_champion(data):
    spells = data.get("spells") if isinstance(data, dict) else None
    result = {}
    for spell in spells if isinstance(spells, list) else ():
        if not isinstance(spell, dict):
            continue
        key = str(spell.get("spellKey")).upper()
        if key not in ("Q", "W", "E", "R"):
            continue
        ranks = 3 if key == "R" else 5
        ammo = spell.get("ammo")
        recharge = []
        if isinstance(ammo, dict) and _values(ammo.get("maxAmmo"), ranks):
            recharge = _values(ammo.get("ammoRechargeTime"), ranks)
        values = recharge or _values(spell.get("cooldownCoefficients"), ranks)
        if values:
            result[key] = {"cd": [round(float(x), 3) for x in values], "ammo": bool(recharge)}
    return result


def generate(folder, updated):
    heroes = {}
    paths = [p for p in folder.glob("*.json") if p.stem.isdecimal() and int(p.stem) > 0]
    for path in sorted(paths, key=lambda p: int(p.stem)):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        spells = parse_champion(data)
        if not spells or str(data.get("id", path.stem)) != path.stem:
            raise ValueError(f"英雄编号不符或无有效冷却数据：{path.name}")
        heroes[path.stem] = spells
    if not heroes:
        raise ValueError("未找到按英雄编号命名的资料")
    return {"source": "raw.communitydragon.org", "updated": updated.isoformat(), "heroes": heroes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="单英雄 JSON 所在目录")
    parser.add_argument("--updated", type=date.fromisoformat, required=True, help="资料快照日期")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "lolhex/data/spell_cooldowns.json")
    args = parser.parse_args()
    data = generate(args.folder, args.updated)
    args.output.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    print(f"已写入 {len(data['heroes'])} 位英雄的冷却数据")


if __name__ == "__main__":
    main()
