#!/usr/bin/env python3
"""把新发现的模型关键词并进画像规则。

设计
----
不在 profiles.json 上直接改：它是 build.py 的产物，下次重跑会被覆盖。
而是写 data/model_overrides.json，由 build.py 在生成时合并进去。

    data/model_overrides.json
      {"openai": ["gpt-7", "gpt-8"], "deepseek": ["ds-v4"]}

这样：
- profiles.json 永远是 build.py 的输出，可复现
- 增量在 overrides 里，可 review、可回滚
- 插件读 profiles.json 就能拿到最新的 match 规则
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FINDINGS = ROOT / "data" / "model_findings.json"
OVERRIDES = ROOT / "data" / "model_overrides.json"

FAMILIES = {
    "anthropic", "openai", "google", "deepseek", "moonshot", "zhipu",
    "minimax", "qwen", "cn_default", "meta", "abliterated",
}


def main() -> int:
    if not FINDINGS.exists():
        print("没有 model_findings.json，跳过")
        return 0

    try:
        findings = json.loads(FINDINGS.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        print("model_findings.json 解析失败")
        return 1

    overrides: dict[str, list[str]] = {}
    if OVERRIDES.exists():
        try:
            overrides = json.loads(OVERRIDES.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            overrides = {}

    added = 0
    for f in findings:
        fam = f.get("family_guess")
        key = str(f.get("match_key") or "").strip().lower()
        if fam not in FAMILIES or not key:
            continue
        bucket = overrides.setdefault(fam, [])
        if key not in bucket:
            bucket.append(key)
            added += 1

    if not added:
        print("没有新的关键词需要合并")
        return 0

    OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
    OVERRIDES.write_text(json.dumps(overrides, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"新增 {added} 个关键词 -> {OVERRIDES}")
    for fam, keys in overrides.items():
        print(f"  {fam}: {keys}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
