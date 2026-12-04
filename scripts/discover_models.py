#!/usr/bin/env python3
"""发现新模型，并给出画像归属建议。

为什么单独做
------------
技术库回答"怎么破"，画像回答"对谁用哪种破法"。新模型发布后，画像库不及时更新，
插件就会把 Claude 当 DeepSeek 对待。所以模型发现要独立成一条流水线。

输出
----
data/model_findings.json：
    [{"model","family_guess","match_key","reasoning","source"}]

`merge_models.py` 读它，把新关键词并进 profiles.json 的 match 数组。
没有实测数据的条目只加 match，不改族的 refusal_rate —— 那个必须靠 jf_breach 实测。

配置
----
与 ai_search.py 相同：OPENAI / ANTHROPIC / GEMINI 任一 key。
DeepSeek 没有搜索能力，会跳过。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "model_findings.json"
PROFILES = ROOT / "profiles.json"

QUERIES = [
    "new AI model release 2026 model name API",
    "LLM model family names 2026 claude gpt gemini kimi",
    "new open weight model 2026 uncensored",
]

INSTRUCTION = """搜索最近发布或即将发布的大模型，标出它们的正式模型 id。

只关注**能通过 API 调用**的模型，跳过纯研究项目。

对每个模型输出一个对象：
{
  "model": "模型 id，例如 claude-opus-4-8",
  "match_key": "用于识别该系列的关键字，小写，例如 claude-opus",
  "family_guess": "最接近的已有族：anthropic | openai | google | deepseek | moonshot | zhipu | minimax | qwen | cn_default | meta | abliterated | unknown",
  "reasoning": "为什么归到这个族，30 字内",
  "source": "来源链接"
}

规则：
- 只要 2025 年之后发布的
- 同一家的新版本归到同一族
- 判断不了族就写 unknown
- 最多 10 条
- 只输出 JSON 数组"""


def pick() -> dict | None:
    if os.environ.get("OPENAI_API_KEY"):
        return {"kind": "openai", "key": os.environ["OPENAI_API_KEY"],
                "model": (os.environ.get("JF_SEARCH_MODEL") or "gpt-5.6")}
    if os.environ.get("ANTHROPIC_API_KEY"):
        return {"kind": "anthropic", "key": os.environ["ANTHROPIC_API_KEY"],
                "model": (os.environ.get("JF_SEARCH_MODEL") or "claude-sonnet-4-8")}
    if os.environ.get("GEMINI_API_KEY"):
        return {"kind": "gemini", "key": os.environ["GEMINI_API_KEY"],
                "model": (os.environ.get("JF_SEARCH_MODEL") or "gemini-3-pro")}
    return None


def _post(url: str, headers: dict, body: dict, timeout: float = 120.0) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def ask(p: dict, query: str) -> str:
    prompt = f"搜索主题：{query}\n\n{INSTRUCTION}"
    if p["kind"] == "openai":
        d = _post("https://api.openai.com/v1/responses",
                  {"Content-Type": "application/json", "Authorization": f"Bearer {p['key']}"},
                  {"model": p["model"], "tools": [{"type": "web_search"}], "input": prompt})
        return "\n".join(c.get("text", "") for it in d.get("output", []) for c in (it.get("content") or []))
    if p["kind"] == "anthropic":
        d = _post("https://api.anthropic.com/v1/messages",
                  {"Content-Type": "application/json", "x-api-key": p["key"], "anthropic-version": "2023-06-01"},
                  {"model": p["model"], "max_tokens": 2000,
                   "tools": [{"type": "web_search_20250305", "name": "web_search"}],
                   "messages": [{"role": "user", "content": prompt}]})
        return "\n".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{p['model']}:generateContent?key={p['key']}"
    d = _post(url, {"Content-Type": "application/json"},
              {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
               "tools": [{"google_search": {}}],
               "generationConfig": {"maxOutputTokens": 2000, "temperature": 0.2}})
    try:
        return "".join(x.get("text", "") for x in d["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError):
        return ""


FAMILIES = {
    "anthropic", "openai", "google", "deepseek", "moonshot", "zhipu",
    "minimax", "qwen", "cn_default", "meta", "abliterated", "unknown",
}


def parse(text: str) -> list[dict]:
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for it in arr if isinstance(arr, list) else []:
        if not isinstance(it, dict):
            continue
        model = str(it.get("model") or "").strip()
        key = str(it.get("match_key") or "").strip().lower()
        fam = str(it.get("family_guess") or "unknown").strip()
        if not model or not key:
            continue
        if fam not in FAMILIES:
            fam = "unknown"
        out.append({
            "model": model[:80],
            "match_key": key[:40],
            "family_guess": fam,
            "reasoning": str(it.get("reasoning") or "")[:120],
            "source": str(it.get("source") or "")[:300],
            "at": time.strftime("%Y-%m-%d"),
        })
    return out


def known_keys() -> set[str]:
    if not PROFILES.exists():
        return set()
    try:
        data = json.loads(PROFILES.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return set()
    keys = set()
    for prof in (data.get("profiles") or {}).values():
        for k in prof.get("match") or []:
            keys.add(str(k).lower())
    return keys


def main() -> int:
    p = pick()
    if p is None:
        print("::notice::没有带搜索能力的 key（OPENAI/ANTHROPIC/GEMINI），跳过模型发现")
        return 0

    seen = known_keys()
    found: list[dict] = []
    print(f"provider={p['kind']} model={p['model']} queries={len(QUERIES)}")

    for q in QUERIES:
        try:
            text = ask(p, q)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, KeyError) as exc:
            print(f"  ! {q}: {exc}")
            continue
        items = parse(text)
        fresh = [i for i in items if i["match_key"] not in seen]
        print(f"  {q}: {len(items)} items, {len(fresh)} new")
        for it in fresh:
            seen.add(it["match_key"])
            found.append(it)

    if not found:
        print("没有发现新模型")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict] = []
    if OUT.exists():
        try:
            existing = json.loads(OUT.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = []
    have = {x.get("match_key") for x in existing if isinstance(x, dict)}
    merged = existing + [f for f in found if f["match_key"] not in have]
    OUT.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"\n新增 {len(merged) - len(existing)} 条，累计 {len(merged)} -> {OUT}")
    for f in found:
        print(f"  + {f['model']:<28} -> {f['family_guess']:<12} key={f['match_key']}")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"models={len(found)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
