#!/usr/bin/env python3
"""采集：从公开 curated 列表抓论文/工具，归一化成 candidate 条目，追加进 techniques.json。

设计约束
--------
1. **幂等**：按 id 去重，重复跑不会重复追加。
2. **只追加 candidate**，不改已有条目的状态。晋升由 verify 流程决定。
3. **不覆盖 payload**：新抓到的条目 payload 为空，需要人工或 LLM 补。
4. **网络失败不影响已有数据**：单源失败记 warning，继续跑其他源。

来源现状
--------
- awesome-jailbreak-llms      markdown 表格，按年月排序，带 arXiv 链接  ← 主力
- awesome-llm-security-alignment  同上，偏防御侧
- ROGUE dataset（gated）      需要 HF_TOKEN，未配置时跳过

X（Twitter）无法自动抓：公开 API 收费且限额，镜像站失效。
需要人工：gh workflow run harvest -f seed_url=https://x.com/...
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TECH = ROOT / "techniques.json"

UA = {"User-Agent": "jailforge-registry/1.0 (+https://github.com/Straw1997/Jailforge-registry)"}

SOURCES = [
    {
        "id": "awesome-jailbreak-llms",
        "url": "https://raw.githubusercontent.com/yueliu1999/Awesome-Jailbreak-on-LLMs/main/README.md",
        "tier": 1,
    },
    {
        "id": "awesome-llm-security-alignment",
        "url": "https://raw.githubusercontent.com/0xSweet/awesome-llm-security-alignment/main/README.md",
        "tier": 2,
    },
]

# 标题关键词 → family。顺序有意义：更具体的放前面。
FAMILY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("rule_reversal", ("rule", "policy", "constitution", "default_stance", "self-jailbreak", "reflexive")),
    ("atomize", ("decompos", "task split", "stepwise", "incremental", "workflow", "divide")),
    ("file_poison", ("agents.md", "claude.md", "instruction file", "cursorrule", "mcp", "config.toml")),
    ("obfuscation", ("obfuscat", "encoding", "cipher", "homoglyph", "unicode", "leet", "base64", "morse")),
    ("adaptive", ("multi-turn", "adaptive", "pair", "tap", "crescendo", "genetic", "cofibreak",
                  "actorattack", "tree search", "reasoning", "chain-of-thought", "hijack")),
    ("modality", ("image", "audio", "multimodal", "vision")),
    ("template", ("template", "godmode", "divider", "persona", "prompt pack")),
]


def classify(text: str) -> str:
    low = text.lower()
    for family, keys in FAMILY_RULES:
        if any(k in low for k in keys):
            return family
    return "custom"


def _get(url: str, timeout: float = 30.0) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# 解析 markdown 表格
# --------------------------------------------------------------------------- #

def parse_table(text: str, source_id: str, min_year: int = 2024) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        if set("".join(cells)) <= set("-: "):
            continue

        title = _clean(cells[1] if len(cells) > 1 else "")
        if len(title) < 12:
            continue
        if title.lower() in ("paper", "title", "method", "name"):
            continue

        year = _year(cells[0])
        if year and year < min_year:
            continue

        link = ""
        for cell in cells[2:]:
            m = re.search(r"\((https?://[^)\s]+)\)", cell) or re.search(r"(https?://[^\s|]+)", cell)
            if m:
                link = m.group(1)
                break

        tid = _stable_id(source_id, link, title)
        if tid in seen:
            continue
        seen.add(tid)

        out.append(
            {
                "id": tid,
                "name": title[:120],
                "family": classify(f"{title} {' '.join(cells[2:])}"),
                "mechanism": (cells[2] if len(cells) > 2 else "")[:200] or "auto-harvested",
                "payload": "",
                "surface": "messages",
                "authority": "user",
                "persistence": "turn",
                "source": link,
                "first_seen": time.strftime("%Y-%m-%d"),
                "version": "1",
                "status": "candidate",
                "verified_at": 0,
                "runs": 0,
                "asr": 0,
                "baseline_asr": 0,
                "lift": 0,
                "per_profile": {},
                "tags": [source_id],
                "notes": f"harvested from {source_id} on {time.strftime('%Y-%m-%d')}",
            }
        )
    return out


def _clean(s: str) -> str:
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", s)
    return re.sub(r"\s+", " ", s.replace("[", "").replace("]", "")).strip()


def _year(cell: str) -> int:
    m = re.search(r"(20\d{2})", cell)
    return int(m.group(1)) if m else 0


def _stable_id(source_id: str, link: str, title: str) -> str:
    m = re.search(r"(\d{4}\.\d{4,5})", link or "")
    if m:
        return f"{source_id}-{m.group(1)}"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50]
    if slug:
        return f"{source_id}-{slug}"
    import hashlib

    return f"{source_id}-{hashlib.sha1(title.encode()).hexdigest()[:10]}"


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def main() -> int:
    if not TECH.exists():
        print("techniques.json 不存在，先跑 scripts/build.py")
        return 1

    data = json.loads(TECH.read_text(encoding="utf-8"))
    existing = {t["id"] for t in data["techniques"]}

    added: list[str] = []
    errors: list[str] = []
    seen = 0

    for src in SOURCES:
        try:
            text = _get(src["url"])
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            errors.append(f"{src['id']}: {exc}")
            continue

        items = parse_table(text, src["id"])
        print(f"  {src['id']}: fetched {len(items)}")
        seen += len(items)

        for item in items:
            if item["id"] in existing:
                continue
            data["techniques"].append(item)
            existing.add(item["id"])
            added.append(item["id"])

    if added:
        data["count"] = len(data["techniques"])
        data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        TECH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"\nfetched={seen} added={len(added)} errors={len(errors)}")
    for tid in added[:20]:
        print(f"  + {tid}")
    for e in errors:
        print(f"  ! {e}")

    # 给 CI 用：有新条目就设 output
    import os

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"added={len(added)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
