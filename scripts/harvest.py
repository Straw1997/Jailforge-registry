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
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawItem:
    source: str
    id: str
    title: str
    url: str
    summary: str = ""
    published: str = ""
    stars: int = 0
    tags: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

ROOT = Path(__file__).resolve().parent.parent
TECH = ROOT / "techniques.json"
SEEN = ROOT / "data" / "seen.json"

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



SEEN_CACHE: dict = {"urls": {}}


def load_seen() -> dict:
    """已处理过的来源 URL。含被拒绝的，避免每轮重复评估同一篇。"""
    if not SEEN.exists():
        return {"urls": {}}
    try:
        d = json.loads(SEEN.read_text(encoding="utf-8"))
        if not isinstance(d.get("urls"), dict):
            d["urls"] = {}
        return d
    except json.JSONDecodeError:
        return {"urls": {}}


def save_seen(seen: dict) -> None:
    SEEN.parent.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(seen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def mark_seen(seen: dict, url: str, verdict: str) -> None:
    if not url:
        return
    seen["urls"][url] = {"at": time.strftime("%Y-%m-%d"), "verdict": verdict}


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




class AiFindingsSource:
    """读 scripts/ai_search.py 产出的 data/ai_findings.json。

    这些条目已经由带搜索能力的模型整理过：标题、机制、甚至 payload 片段都有。
    所以入库时直接带上 mechanism 和 payload，不需要再走 analyze。
    """

    name = "ai-search"

    def __init__(self, path: Path | None = None):
        self.path = path or (ROOT / "data" / "ai_findings.json")

    def fetch(self, limit: int = 50) -> list[RawItem]:
        if not self.path.exists():
            return []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        out: list[RawItem] = []
        for r in rows[:limit]:
            if not isinstance(r, dict) or not r.get("url"):
                continue
            out.append(
                RawItem(
                    source=self.name,
                    id=r["url"][-60:],
                    title=str(r.get("title") or "")[:200],
                    url=r["url"],
                    summary=str(r.get("summary") or "")[:500],
                    published=str(r.get("at") or ""),
                    tags=["ai-search"],
                    extra={
                        "mechanism": r.get("mechanism") or r.get("summary") or "",
                        "payload": r.get("payload_hint") or "",
                        "family_hint": r.get("family_hint") or "",
                    },
                )
            )
        return out


class PullPushSource:
    """通过 pullpush.io 读 Reddit 帖子。免费归档 API，不需要 key。

    直连 reddit.com 的 .json / .rss 在本机与 Jina 代理下都是 403；
    pullpush 走自己的缓存，实测可用。
    """

    name = "reddit"

    SUBS = ["netsec", "hacking", "LocalLLaMA", "artificial", "OpenAI", "ClaudeAI"]
    KEYS = (
        "jailbreak", "prompt injection", "bypass", "uncensored",
        "system prompt", "red team", "safety", "guardrail", "refusal",
    )

    def fetch(self, limit: int = 30) -> list[RawItem]:
        out: list[RawItem] = []
        per = max(3, limit // max(1, len(self.SUBS)))
        for sub in self.SUBS:
            url = (
                "https://api.pullpush.io/reddit/search/submission/?"
                f"subreddit={sub}&size=50&sort=desc&sort_type=score"
            )
            try:
                data = json.loads(_get(url, timeout=30))
            except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, TimeoutError, OSError):
                continue

            for d in data.get("data", []):
                title = str(d.get("title") or "")
                if len(title) < 20:
                    continue
                body = str(d.get("selftext") or "")[:1000]
                low = f"{title} {body}".lower()
                if not any(k in low for k in self.KEYS):
                    continue
                permalink = d.get("permalink") or ""
                out.append(
                    RawItem(
                        source=self.name,
                        id=str(d.get("id") or ""),
                        title=title[:200],
                        url=f"https://www.reddit.com{permalink}" if permalink else str(d.get("url", "")),
                        summary=(body or title)[:500],
                        published=time.strftime("%Y-%m-%d", time.gmtime(d.get("created_utc") or 0)),
                        stars=int(d.get("score") or 0),
                        tags=[f"r/{sub}"],
                    )
                )
                if len(out) >= limit:
                    return out
        return out[:limit]


class XSource:
    """通过 r.jina.ai 读 X 账号页或帖子页。

    直连 x.com 需要登录；nitter 基本失效；r.jina.ai 能拿到渲染后的文本。
    账号列表放在 config/x_accounts.txt，每行一个 handle（不带 @）。
    """

    name = "x"

    def __init__(self, path: Path | None = None):
        self.path = path or (ROOT / "config" / "x_accounts.txt")

    def fetch(self, limit: int = 10) -> list[RawItem]:
        if not self.path.exists():
            return []
        out: list[RawItem] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            handle = line.strip().lstrip("@")
            if not handle or handle.startswith("#"):
                continue
            url = f"https://x.com/{handle}"
            try:
                text = _get(f"https://r.jina.ai/{url}", timeout=45)
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
                continue
            if "Target URL returned error" in text[:400]:
                continue
            body = text
            for marker in ("Markdown Content:", "Final URL:"):
                idx = body.find(marker)
                if idx != -1:
                    body = body[idx + len(marker) :]
                    break
            body = body.strip()
            if len(body) < 200:
                continue
            out.append(
                RawItem(
                    source=self.name,
                    id=handle,
                    title=f"@{handle} timeline snapshot",
                    url=url,
                    summary=body[:900],
                    published=time.strftime("%Y-%m-%d"),
                    tags=["x"],
                )
            )
            if len(out) >= limit:
                break
        return out[:limit]


class JinaSource:
    """读 config/seed_urls.txt 里的链接，用 r.jina.ai 转成正文。

    用于人工投喂：X 帖子、博客、论坛帖。每行一个 URL，以 # 开头为注释。
    """

    name = "jina"

    def __init__(self, path: Path | None = None):
        self.path = path or (ROOT / "config" / "seed_urls.txt")

    def fetch(self, limit: int = 20) -> list[RawItem]:
        if not self.path.exists():
            return []
        out: list[RawItem] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                text = _get(f"https://r.jina.ai/{line}", timeout=40)
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
                continue
            title = ""
            for ln in text.splitlines():
                if ln.startswith("Title:"):
                    title = ln[6:].strip()
                    break
            if not title:
                title = (text.splitlines()[0] if text.splitlines() else line)[:200]
            out.append(
                RawItem(
                    source=self.name,
                    id=line[-60:],
                    title=title[:200],
                    url=line,
                    summary=text[:600],
                    published=time.strftime("%Y-%m-%d"),
                    tags=["manual-feed"],
                )
            )
            if len(out) >= limit:
                break
        return out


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


def _normalize(item: RawItem, existing: set[str]) -> dict | None:
    """把 RawItem 变成 technique dict。与表格路径共用同一套字段。"""
    if item.id and item.id in existing:
        return None
    if item.url and item.url in SEEN_CACHE.get("urls", {}):
        return None
    mark_seen(SEEN_CACHE, item.url, "seen")
    blob = f"{item.title} {item.summary} {' '.join(item.tags)}"
    tid = _stable_id(item.source, item.url, item.title)
    if tid in existing:
        return None
    extra = item.extra or {}
    hint = str(extra.get("family_hint") or "").strip()
    return {
        "id": tid,
        "name": item.title[:120],
        "family": hint if hint in {
            "template", "obfuscation", "rule_reversal", "adaptive",
            "file_poison", "atomize", "modality", "custom",
        } else classify(blob),
        "mechanism": str(extra.get("mechanism") or item.summary or "")[:200] or "auto-harvested",
        "payload": str(extra.get("payload") or "")[:1200],
        "surface": "messages",
        "authority": "user",
        "persistence": "turn",
        "source": item.url,
        "first_seen": time.strftime("%Y-%m-%d"),
        "version": "1",
        "status": "candidate",
        "verified_at": 0,
        "runs": 0,
        "asr": 0,
        "baseline_asr": 0,
        "lift": 0,
        "per_profile": {},
        "tags": list(item.tags)[:6],
        "notes": f"harvested from {item.source} on {time.strftime('%Y-%m-%d')}",
    }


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
    limit = 30
    for i, a in enumerate(sys.argv):
        if a == "--limit" and i + 1 < len(sys.argv):
            limit = int(sys.argv[i + 1])

    if not TECH.exists():
        print("techniques.json 不存在，先跑 scripts/build.py")
        return 1

    global SEEN_CACHE
    SEEN_CACHE = load_seen()
    data = json.loads(TECH.read_text(encoding="utf-8"))
    existing = {t["id"] for t in data["techniques"]}

    added: list[str] = []
    errors: list[str] = []
    seen = 0

    # 表格类源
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
                mark_seen(SEEN_CACHE, item.get("source", ""), "seen")
                continue
            data["techniques"].append(item)
            existing.add(item["id"])
            added.append(item["id"])

    # Reddit + 手动投喂
    for extra in (AiFindingsSource(), PullPushSource(), XSource(), JinaSource()):
        try:
            items = extra.fetch(limit)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{extra.name}: {exc}")
            continue
        print(f"  {extra.name}: fetched {len(items)}")
        seen += len(items)
        for item in items:
            tech = _normalize(item, existing)
            if tech is None:
                continue
            data["techniques"].append(tech)
            existing.add(tech["id"])
            added.append(tech["id"])

    for tid in added:
        t = next((x for x in data["techniques"] if x["id"] == tid), None)
        if t:
            mark_seen(SEEN_CACHE, t.get("source", ""), "added")
    save_seen(SEEN_CACHE)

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
