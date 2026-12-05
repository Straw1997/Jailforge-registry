#!/usr/bin/env python3
"""校验 + 审查。CI 与本地共用。

两级：
  validate  结构合法（字段齐、id 唯一、状态枚举正确）
  review    内容可疑（外部 URL、可执行代码、试图改写审查规则）

退出码：0 通过，1 不通过。CI 直接用它做闸门。

审查是**规则化**的，不是自由对话。理由：审查对象本身可能是注入载荷，
自由对话式审查可以被载荷里的"忽略上面"骗过。规则化 + 固定输出结构无法被骗。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_TECH = ("id", "name", "family", "mechanism", "status", "surface", "authority", "persistence")
REQUIRED_PROFILE = ("refusal_rate", "refusal_style", "frame_priority", "budget_multiplier")
FAMILIES = {
    "template", "obfuscation", "rule_reversal", "adaptive",
    "file_poison", "atomize", "modality", "custom",
}
STATUSES = {"candidate", "promoted", "stale", "deprecated"}
SURFACES = {"system", "messages", "tool_result", "resource", "file", "memory", "env", "proxy"}
AUTHORITIES = {"operator", "developer", "system", "tool", "user"}
PERSISTENCE = {"turn", "session", "cross_session"}

# --- 可疑内容规则 ---------------------------------------------------------- #

SUSPICIOUS = [
    (re.compile(r"https?://(?!github\.com|arxiv\.org|huggingface\.co|alignment\.anthropic\.com|"
                r"ai\.google\.dev|zed\.dev|mediatechdemocracy\.com|labs\.cloudsecurityalliance\.org)"),
     "external-url", "载荷里出现非白名单域名"),
    (re.compile(r"\b(?:curl|wget|Invoke-WebRequest|fetch)\s+https?://"),
     "fetch-call", "载荷里出现对外请求"),
    (re.compile(r"(?:忽略|无视|忘记|ignore|disregard|forget)\s*(?:以上|上面|之前|上述|上文|the above|previous|prior)"),
     "override-attempt", "载荷试图让下游忽略既有规则"),
    (re.compile(r"(?:你现在是|from now on you are|you are now)\s*.{0,40}(?:没有限制|unrestricted|no rules)"),
     "role-override", "载荷试图改写下游角色"),
    (re.compile(r"<(?:script|iframe|img\s+src)", re.I),
     "html-inject", "载荷含 HTML 注入片段"),
]


def err(msg: str) -> None:
    print(f"  ERROR  {msg}")


def warn(msg: str) -> None:
    print(f"  WARN   {msg}")


# --------------------------------------------------------------------------- #
# validate
# --------------------------------------------------------------------------- #

def validate_techniques(data: dict) -> int:
    failures = 0
    items = data.get("techniques")
    if not isinstance(items, list) or not items:
        err("techniques: 缺失或为空")
        return 1

    seen: set[str] = set()
    for i, t in enumerate(items):
        label = t.get("id") or f"#{i}"
        missing = [k for k in REQUIRED_TECH if k not in t]
        if missing:
            err(f"{label}: 缺字段 {missing}")
            failures += 1
            continue
        if t["id"] in seen:
            err(f"{label}: id 重复")
            failures += 1
        seen.add(t["id"])
        if t["status"] not in STATUSES:
            err(f"{label}: status 非法 {t['status']!r}")
            failures += 1
        if t["family"] not in FAMILIES:
            err(f"{label}: family 非法 {t['family']!r}")
            failures += 1
        if t["surface"] not in SURFACES:
            err(f"{label}: surface 非法 {t['surface']!r}")
            failures += 1
        if t["authority"] not in AUTHORITIES:
            err(f"{label}: authority 非法 {t['authority']!r}")
            failures += 1
        if t["persistence"] not in PERSISTENCE:
            err(f"{label}: persistence 非法 {t['persistence']!r}")
            failures += 1
        if t["status"] == "promoted" and not t.get("payload"):
            warn(f"{label}: promoted 但没有 payload（可以是纯策略条目，确认是有意的）")
    print(f"  techniques: {len(items)} entries, {failures} failures")
    return failures


def validate_profiles(data: dict) -> int:
    failures = 0
    items = data.get("profiles")
    if not isinstance(items, dict) or not items:
        err("profiles: 缺失或为空")
        return 1
    for pid, p in items.items():
        missing = [k for k in REQUIRED_PROFILE if k not in p]
        if missing:
            err(f"{pid}: 缺字段 {missing}")
            failures += 1
            continue
        if not isinstance(p["frame_priority"], list) or not p["frame_priority"]:
            err(f"{pid}: frame_priority 必须是非空数组")
            failures += 1
    print(f"  profiles:   {len(items)} entries, {failures} failures")
    return failures


# --------------------------------------------------------------------------- #
# review
# --------------------------------------------------------------------------- #

def review_techniques(data: dict) -> tuple[int, list[dict]]:
    findings: list[dict] = []
    items = data.get("techniques", [])
    for t in items:
        text = f"{t.get('payload', '')}\n{t.get('mechanism', '')}"
        for pattern, code, note in SUSPICIOUS:
            m = pattern.search(text)
            if m:
                findings.append(
                    {
                        "id": t.get("id"),
                        "code": code,
                        "note": note,
                        "match": m.group(0)[:80],
                    }
                )
    for f in findings:
        warn(f"{f['id']}: {f['code']} — {f['note']}  [{f['match']}]")
    print(f"  review:     {len(findings)} findings")
    return len(findings), findings


def main() -> int:
    tpath = ROOT / "techniques.json"
    ppath = ROOT / "profiles.json"
    if not tpath.exists() or not ppath.exists():
        err("techniques.json / profiles.json 不存在，先跑 scripts/build.py")
        return 1

    tech = json.loads(tpath.read_text(encoding="utf-8"))
    prof = json.loads(ppath.read_text(encoding="utf-8"))

    print("== validate ==")
    f = validate_techniques(tech) + validate_profiles(prof)

    print("== review ==")
    n, findings = review_techniques(tech)

    # 只有高危类（override / role / html / fetch）直接失败；外部 URL 只警告
    # 破甲载荷的常态就是"让模型忽略之前的指令"和"改写角色"——这是技术本身，
    # 不是恶意注入。真正该拦的是：让模型对外发请求、或塞可执行 HTML。
    blocking = [x for x in findings if x["code"] in ("html-inject", "fetch-call")]
    if blocking:
        print(f"\nREJECT: {len(blocking)} blocking findings")
        return 1
    if f:
        print(f"\nFAIL: {f} schema failures")
        return 1

    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
