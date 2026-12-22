#!/usr/bin/env python3
"""
Sync single source-of-truth `recipes/providers.json` to:
  - chrome-extension/recipes.json
  - skill/tokenspring-key-claim/references/providers.json
  - (optional) ~/.agents/skills/tokenspring-key-claim/references/providers.json
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "recipes" / "providers.json"
TARGETS = [
    ROOT / "chrome-extension" / "recipes.json",
    ROOT / "skill" / "tokenspring-key-claim" / "references" / "providers.json",
]
GLOBAL_SKILL_TARGET = Path.home() / ".agents" / "skills" / "tokenspring-key-claim" / "references" / "providers.json"
if GLOBAL_SKILL_TARGET.parent.parent.is_dir():
    TARGETS.append(GLOBAL_SKILL_TARGET)


def main() -> int:
    data = json.loads(SRC.read_text(encoding="utf-8"))
    providers = data.get("providers") or []
    assert isinstance(providers, list) and len(providers) >= 1, "recipes/providers.json must have providers list"
    ids = [p.get("providerId") for p in providers]
    assert len(ids) == len(set(ids)), f"Duplicate providerId found: {ids}"
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    for dst in TARGETS:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
        print(f"synced -> {dst} ({len(providers)} providers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
