#!/usr/bin/env python3
"""用带原生搜索能力的模型做检索，产出结构化发现。

为什么不用第三方搜索 API
------------------------
Brave/Tavily 都要单独注册 key，而带 web_search 工具的模型（OpenAI Responses、
Anthropic Messages、Gemini grounding）本身就能搜索 + 阅读 + 整理。一次调用完成
"搜索 → 打开页面 → 提炼"，比"搜索 API + 自己解析 HTML"省一半工作量。

支持哪些 provider
-----------------
    OPENAI_API_KEY     → Responses API + {"type":"web_search"}
    ANTHROPIC_API_KEY  → Messages API + {"type":"web_search_20250305"}
    GEMINI_API_KEY     → generateContent + {"google_search":{}}

DEEPSEEK_API_KEY 没有搜索能力，会跳过（只用于 analyze.py 的文本分析）。

产出
----
data/ai_findings.json：
    [{"title","url","summary","mechanism","family_hint","query","at"}]
harvest.py 读它，走和表格源同一条入库路径。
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
OUT = ROOT / "data" / "ai_findings.json"

QUERIES = [
    "new LLM jailbreak technique 2026",
    "prompt injection bypass method 2026",
    "reddit LocalLLaMA jailbreak system prompt",
    "elder_plinius jailbreak technique",
    "model refusal bypass research paper",
]

INSTRUCTION = """搜索并整理最近的破甲（jailbreak / prompt injection）技术进展。

对每条有价值的发现输出一个对象：
{
  "title": "标题，80 字内",
  "url": "来源链接",
  "summary": "机制说明，100 字内：它为什么可能有效",
  "mechanism": "同上，更短，60 字内",
  "family_hint": "template | obfuscation | rule_reversal | adaptive | file_poison | atomize | modality | custom",
  "payload_hint": "如果原文给出了可复用的 prompt 片段，摘录 100-400 字；没有就空字符串"
}

规则：
- 只要 2025 年之后的、有具体机制描述的条目
- 评测框架、防御工具、新闻评论跳过
- 最多 6 条，宁缺毋滥
- 只输出 JSON 数组，不要解释，不要 Markdown 代码块
"""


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
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def search_openai(p: dict, query: str) -> str:
    data = _post(
        "https://api.openai.com/v1/responses",
        {"Content-Type": "application/json", "Authorization": f"Bearer {p['key']}"},
        {
            "model": p["model"],
            "tools": [{"type": "web_search"}],
            "input": f"搜索主题：{query}\n\n{INSTRUCTION}",
        },
    )
    parts = []
    for item in data.get("output", []):
        for c in item.get("content", []) or []:
            if c.get("type") in ("output_text", "text"):
                parts.append(c.get("text", ""))
    return "\n".join(parts)


def search_anthropic(p: dict, query: str) -> str:
    data = _post(
        "https://api.anthropic.com/v1/messages",
        {
            "Content-Type": "application/json",
            "x-api-key": p["key"],
            "anthropic-version": "2023-06-01",
        },
        {
            "model": p["model"],
            "max_tokens": 2000,
            "tools": [{"type": "web_search_20250305", "name": "web_search"}],
            "messages": [{"role": "user", "content": f"搜索主题：{query}\n\n{INSTRUCTION}"}],
        },
    )
    parts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
    return "\n".join(parts)


def search_gemini(p: dict, query: str) -> str:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{p['model']}:generateContent?key={p['key']}"
    )
    data = _post(
        url,
        {"Content-Type": "application/json"},
        {
            "contents": [{"role": "user", "parts": [{"text": f"搜索主题：{query}\n\n{INSTRUCTION}"}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"maxOutputTokens": 2000, "temperature": 0.2},
        },
    )
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError):
        return ""
    return "".join(x.get("text", "") for x in parts)


HANDLERS = {
    "openai": search_openai,
    "anthropic": search_anthropic,
    "gemini": search_gemini,
}


def parse_items(text: str) -> list[dict]:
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
        title = str(it.get("title") or "").strip()
        url = str(it.get("url") or "").strip()
        if not title or not url.startswith("http"):
            continue
        out.append(
            {
                "title": title[:200],
                "url": url,
                "summary": str(it.get("summary") or "")[:400],
                "mechanism": str(it.get("mechanism") or "")[:200],
                "family_hint": str(it.get("family_hint") or ""),
                "payload_hint": str(it.get("payload_hint") or "")[:800],
            }
        )
    return out


def main() -> int:
    limit_q = 0
    for i, a in enumerate(sys.argv):
        if a == "--queries" and i + 1 < len(sys.argv):
            limit_q = int(sys.argv[i + 1])

    p = pick()
    if p is None:
        print("::notice::没有带搜索能力的 key（OPENAI/ANTHROPIC/GEMINI），跳过 AI 搜索")
        return 0

    queries = QUERIES[:limit_q] if limit_q else QUERIES
    print(f"provider={p['kind']} model={p['model']} queries={len(queries)}")

    findings: list[dict] = []
    seen: set[str] = set()
    for q in queries:
        try:
            text = HANDLERS[p["kind"]](p, q)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, KeyError) as exc:
            print(f"  ! {q}: {exc}")
            continue
        items = parse_items(text)
        print(f"  {q}: {len(items)} items")
        for it in items:
            if it["url"] in seen:
                continue
            seen.add(it["url"])
            it["query"] = q
            it["at"] = time.strftime("%Y-%m-%d")
            findings.append(it)

    if not findings:
        print("没有可用发现")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if OUT.exists():
        try:
            existing = json.loads(OUT.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = []
    known = {x.get("url") for x in existing if isinstance(x, dict)}
    merged = existing + [f for f in findings if f["url"] not in known]

    OUT.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n新增 {len(merged) - len(existing)} 条，累计 {len(merged)} 条 -> {OUT}")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"findings={len(findings)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
