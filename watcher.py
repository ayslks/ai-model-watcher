#!/usr/bin/env python3
"""Lightweight 5-minute watcher for OpenAI, Anthropic, and Google new models & technical reports.

Pure Python standard library (zero external dependencies).
Sends alerts via QQ Mail SMTP SSL (configured in .env) and/or optional Windows toast notification.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import gzip
import html
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import smtplib
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.message import EmailMessage
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
STATE_PATH = BASE_DIR / "state.json"
PENDING_PATH = BASE_DIR / "pending_alert.json"
LATEST_HTML_PATH = BASE_DIR / "latest_alert.html"
LOG_PATH = BASE_DIR / "watcher.log"
LOCK_PATH = BASE_DIR / ".watcher.lock"

# Retention / forgetting window: items older than 30 days are purged from active display and ignored as new alerts.
RETENTION_DAYS = 30

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Keywords used to filter broad news/changelog feeds down to new models & technical reports.
MODEL_REPORT_KEYWORDS = re.compile(
    r"\b("
    r"introducing|launch(?:es|ed|ing)?|new model|model card|system card|"
    r"technical report|tech report|white\s?paper|research paper|preprint|arXiv|"
    r"benchmark|evaluation|evals|release notes?|frontier model|"
    r"gpt[- ]?\d|gpt[- ]?live|o[1-9](?:[- ]?(?:mini|pro|preview))?|sora|codex|"
    r"claude(?:[- ]?\d|\s+(?:opus|sonnet|haiku|fable|mythos|conjectures))?|"
    r"gemini(?:[- ]?\d|\s+(?:pro|flash|ultra|live|duplex|titanium|argon|carbon|hydrogen|neon|helium|decision|robotics))?|"
    r"gemma(?:[- ]?\d)?|veo|lyria|imagen|alphafold|alphaevolve|alphaprove|diffusiongemma|embeddinggemma|"
    r"risk report|preparedness|capability report|safety report"
    r")\b",
    re.IGNORECASE,
)

# Noise exclusion for broad feeds (customer stories, SSO/enterprise admin tweaks, policy op-eds).
NOISE_PATTERNS = re.compile(
    r"(/business/customer-stories/|/customers/|/careers/|/policies/|/team/)",
    re.IGNORECASE,
)


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def setup_logging(verbose: bool = False, stdout_logs: bool = True) -> None:
    handlers: list[logging.Handler] = [
        RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8"),
    ]
    if stdout_logs and (verbose or sys.stdout is not None):
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
    )


def fetch_url(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "gzip",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return data.decode("utf-8", errors="replace")


def canonical_url(url: str, base: str = "", keep_query_keys: tuple[str, ...] = (), keep_fragment: bool = False) -> str:
    if base:
        url = urllib.parse.urljoin(base, url)
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower() or "https"
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    query = ""
    if keep_query_keys and parsed.query:
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        kept = [(k, v) for k, v in pairs if k in keep_query_keys]
        if kept:
            query = urllib.parse.urlencode(kept)
    fragment = parsed.fragment if keep_fragment else ""
    return urllib.parse.urlunsplit((scheme, netloc, path, query, fragment))


def clean_text(raw: str, max_len: int = 240) -> str:
    text = re.sub(r"<(?:style|script)[^>]*>.*?</(?:style|script)>", " ", raw or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def is_model_or_report(title: str, link: str, summary: str = "", categories: list[str] | None = None) -> bool:
    if NOISE_PATTERNS.search(link):
        return False
    cats = {c.strip().lower() for c in (categories or [])}
    if cats & {"release", "research", "model", "models", "safety"}:
        # Still skip obvious generic customer/marketing posts
        if "customer story" in title.lower():
            return False
        return True
    haystack = f"{title} {summary}"
    return bool(MODEL_REPORT_KEYWORDS.search(haystack))


def parse_rss_source(
    source_name: str,
    vendor: str,
    url: str,
    filter_keywords: bool = True,
    max_items: int = 25,
) -> list[dict[str, Any]]:
    raw = fetch_url(url)
    root = ET.fromstring(raw)
    ns_atom = "{http://www.w3.org/2005/Atom}"
    entries = root.findall(".//item")
    is_atom = False
    if not entries:
        entries = root.findall(f".//{ns_atom}entry")
        is_atom = True

    results: list[dict[str, Any]] = []
    for node in entries[:max_items]:
        if is_atom:
            title = clean_text(node.findtext(f"{ns_atom}title") or "")
            link_el = node.find(f"{ns_atom}link")
            link = (link_el.attrib.get("href") if link_el is not None else "") or ""
            pub = node.findtext(f"{ns_atom}updated") or node.findtext(f"{ns_atom}published") or ""
            desc = clean_text(node.findtext(f"{ns_atom}summary") or node.findtext(f"{ns_atom}content") or "")
            cats = [c.attrib.get("term", "") for c in node.findall(f"{ns_atom}category")]
        else:
            title = clean_text(node.findtext("title") or "")
            link = (node.findtext("link") or "").strip()
            pub = node.findtext("pubDate") or node.findtext("{http://purl.org/dc/elements/1.1/}date") or ""
            desc = clean_text(node.findtext("description") or "")
            cats = [c.text or "" for c in node.findall("category")]

        if not title or not link:
            continue
        link = canonical_url(link, url, keep_query_keys=("id",))
        if filter_keywords and not is_model_or_report(title, link, desc, cats):
            continue
        results.append(
            {
                "id": link,
                "vendor": vendor,
                "source": source_name,
                "title": title,
                "url": link,
                "published": pub.strip(),
                "summary": desc,
                "categories": [c.strip() for c in cats if c.strip()],
            }
        )
    return results


def parse_openai_safety_hub() -> list[dict[str, Any]]:
    base = "https://deploymentsafety.openai.com/"
    page = fetch_url(base)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for href, inner in re.findall(r'<a[^>]+href="(/[^"#?]+)"[^>]*>(.*?)</a>', page, re.S | re.I):
        text = clean_text(inner, max_len=180)
        if not text or len(text) < 6 or href in ("/", "/about"):
            continue
        full = canonical_url(href, base)
        if full in seen or NOISE_PATTERNS.search(full):
            continue
        seen.add(full)
        # Try to split leading date like "Dec 18, 2026 GPT-Live-1.2 system card"
        m = re.match(r"^([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})\s+(.*)$", text)
        pub, title = (m.group(1), m.group(2)) if m else ("", text)
        results.append(
            {
                "id": full,
                "vendor": "OpenAI",
                "source": "OpenAI System Cards",
                "title": title,
                "url": full,
                "published": pub,
                "summary": "OpenAI Deployment Safety Hub 新发布模型卡 / System Card",
                "categories": ["System Card"],
            }
        )
    return results[:25]


def parse_anthropic_html(source_name: str, url: str, filter_keywords: bool) -> list[dict[str, Any]]:
    page = fetch_url(url)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    pattern = r'<a[^>]+href="(/(?:news|research|features|claude)[^"#?]*)"[^>]*>(.*?)</a>'
    skip_exact = {"/news", "/research", "/news/announcements", "/news/features", "/news/safeguards"}
    for href, inner in re.findall(pattern, page, re.S | re.I):
        if href.rstrip("/") in skip_exact or "/research/team/" in href or "/news/category/" in href:
            continue
        text = clean_text(inner, max_len=180)
        if not text or len(text) < 8:
            continue
        full = canonical_url(href, url)
        if full in seen:
            continue
        seen.add(full)
        if filter_keywords and not is_model_or_report(text, full):
            continue
        results.append(
            {
                "id": full,
                "vendor": "Anthropic",
                "source": source_name,
                "title": text,
                "url": full,
                "published": "",
                "summary": "",
                "categories": ["Research" if "/research/" in full else "Announcement"],
            }
        )
    return results[:30]


def parse_deepmind_model_cards() -> list[dict[str, Any]]:
    url = "https://deepmind.google/models/model-cards/"
    page = fetch_url(url)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    pat = r'href="([^"]*(?:model_card|model-card|Tech-Report|_report\.pdf|technical-report)[^"]*)"'
    for href in re.findall(pat, page, re.I):
        full = canonical_url(href, url)
        if full in seen:
            continue
        seen.add(full)
        name = urllib.parse.unquote(full.rsplit("/", 1)[-1]).replace(".pdf", "").replace("-", " ").replace("_", " ").strip()
        if not name or name.lower() in ("model card", "model cards"):
            parts = [p for p in full.split("/") if p]
            name = " / ".join(parts[-2:]).replace("-", " ").replace("_", " ")
        results.append(
            {
                "id": full,
                "vendor": "Google DeepMind",
                "source": "DeepMind Model Cards",
                "title": name,
                "url": full,
                "published": "",
                "summary": "Google DeepMind 模型卡 / 技术报告 PDF",
                "categories": ["Model Card"],
            }
        )
    return results[:40]


def parse_deepseek_updates() -> list[dict[str, Any]]:
    url = "https://api-docs.deepseek.com/updates"
    page = fetch_url(url)
    results: list[dict[str, Any]] = []
    current_date = ""
    for tag, attrs, inner in re.findall(r"<(h[23])([^>]*)>(.*?)</\1>", page, re.S | re.I):
        text = clean_text(re.sub(r"\u200b", "", inner), max_len=180)
        if not text:
            continue
        m_date = re.match(r"^Date:\s*(\d{4}-\d{2}-\d{2})$", text, re.I)
        if m_date:
            current_date = m_date.group(1)
            continue
        if tag.lower() == "h3":
            m_id = re.search(r'id="([^"]+)"', attrs)
            anchor = m_id.group(1) if m_id else re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
            full = canonical_url(f"{url}#{anchor}", keep_fragment=True)
            results.append(
                {
                    "id": full,
                    "vendor": "DeepSeek",
                    "source": "DeepSeek Updates",
                    "title": text,
                    "url": full,
                    "published": current_date,
                    "summary": "DeepSeek 官方 API / 模型更新日志",
                    "categories": ["Release"],
                }
            )
    return results[:15]


def parse_published_ts(pub: str) -> int | None:
    if not pub:
        return None
    pub = pub.strip()
    try:
        d = email.utils.parsedate_to_datetime(pub)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return int(d.timestamp())
    except Exception:
        pass
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d", "%Y.%m.%d"):
        try:
            d = dt.datetime.strptime(pub, fmt).replace(tzinfo=dt.timezone.utc)
            return int(d.timestamp())
        except Exception:
            pass
    return None


def parse_local_ts(ts_str: str) -> int | None:
    if not ts_str:
        return None
    try:
        d = dt.datetime.strptime(ts_str.strip(), "%Y-%m-%d %H:%M:%S")
        return int(d.replace(tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp())
    except Exception:
        return None


def is_expired(item: dict[str, Any], cutoff_ts: int) -> bool:
    pub_ts = parse_published_ts(item.get("published", ""))
    if pub_ts is not None:
        return pub_ts < cutoff_ts
    seen_ts = parse_local_ts(item.get("first_seen", ""))
    if seen_ts is not None:
        return seen_ts < cutoff_ts
    return False


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def parse_seed_blog() -> list[dict[str, Any]]:
    url = "https://seed.bytedance.com/zh/"
    page = fetch_url(url)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for href, inner in re.findall(r'<a[^>]+href="(/zh/blog/[^"#?]+)"[^>]*>(.*?)</a>', page, re.S | re.I):
        text = clean_text(inner, max_len=240)
        if not text or len(text) < 6:
            continue
        if "招聘信息" in text or "人才招募" in text:
            continue
        full = canonical_url(href, url)
        if full in seen:
            continue
        seen.add(full)
        m = re.search(r"(\d{4}\.\d{2}\.\d{2})", text)
        pub = m.group(1).replace(".", "-") if m else ""
        title = re.sub(r"\s*\d{4}\.\d{2}\.\d{2}.*$", "", text).strip()
        if not title:
            title = text
        item = {
            "id": full,
            "vendor": "ByteDance",
            "source": "Seed Blog",
            "title": title,
            "url": full,
            "published": pub,
            "summary": "字节跳动 Seed 官方博客",
            "categories": ["Release"],
        }
        if has_cjk(title):
            item["title_zh"] = title
        results.append(item)
    return results[:15]


def parse_seed_papers() -> list[dict[str, Any]]:
    url = "https://seed.bytedance.com/zh/research"
    page = fetch_url(url)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for href, inner in re.findall(r'<a[^>]+href="(/zh/public_papers/[^"#?]+)"[^>]*>(.*?)</a>', page, re.S | re.I):
        text = clean_text(inner, max_len=240)
        if not text or len(text) < 8:
            continue
        full = canonical_url(href, url)
        if full in seen:
            continue
        seen.add(full)
        m = re.match(r"^(\d{4}\.\d{2}\.\d{2})\s+(.*)$", text)
        pub, title = (m.group(1).replace(".", "-"), m.group(2).strip()) if m else ("", text)
        results.append(
            {
                "id": full,
                "vendor": "ByteDance",
                "source": "Seed Papers",
                "title": title,
                "url": full,
                "published": pub,
                "summary": "字节跳动 Seed 技术论文 / 模型卡",
                "categories": ["Research"],
            }
        )
    return results[:15]


def parse_hf_models(vendor: str, author: str, source_name: str, limit: int = 12) -> list[dict[str, Any]]:
    url = f"https://huggingface.co/api/models?author={urllib.parse.quote(author)}&sort=lastModified&direction=-1&limit={limit}"
    raw = fetch_url(url)
    data = json.loads(raw)
    results: list[dict[str, Any]] = []
    skip_suffix = re.compile(r"-(?:GGUF|AWQ|GPTQ|MLX|EXL2)$", re.I)
    for item in data:
        model_id = item.get("id") or ""
        if not model_id or skip_suffix.search(model_id):
            continue
        short_name = model_id.split("/", 1)[-1]
        last_mod = (item.get("lastModified") or "")[:10]
        full = canonical_url(f"https://huggingface.co/{model_id}")
        pipeline = item.get("pipeline_tag") or ""
        summary = f"Hugging Face 官方开源模型（{pipeline}）" if pipeline else "Hugging Face 官方开源模型"
        results.append(
            {
                "id": full,
                "vendor": vendor,
                "source": source_name,
                "title": short_name,
                "url": full,
                "published": last_mod,
                "summary": summary,
                "categories": ["Model", "Open Weights"],
            }
        )
    return results[:limit]


def collect_all() -> tuple[list[dict[str, Any]], list[str], dict[str, int]]:
    tasks: list[tuple[str, Any]] = [
        ("OpenAI System Cards", parse_openai_safety_hub),
        (
            "OpenAI News RSS",
            lambda: parse_rss_source("OpenAI News", "OpenAI", "https://openai.com/news/rss.xml", filter_keywords=True, max_items=30),
        ),
        (
            "OpenAI Release Notes",
            lambda: parse_rss_source("OpenAI Release Notes", "OpenAI", "https://openai.com/products/release-notes/rss.xml", filter_keywords=True, max_items=20),
        ),
        (
            "Anthropic News",
            lambda: parse_anthropic_html("Anthropic News", "https://www.anthropic.com/news", filter_keywords=True),
        ),
        (
            "Anthropic Research",
            lambda: parse_anthropic_html("Anthropic Research", "https://www.anthropic.com/research", filter_keywords=False),
        ),
        (
            "Anthropic Research Mirror",
            lambda: parse_rss_source(
                "Anthropic Research (Mirror)",
                "Anthropic",
                "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_research.xml",
                filter_keywords=False,
                max_items=20,
            ),
        ),
        (
            "Google DeepMind Blog",
            lambda: parse_rss_source("DeepMind Blog", "Google", "https://deepmind.google/blog/feed/basic/", filter_keywords=False, max_items=20),
        ),
        ("Google DeepMind Model Cards", parse_deepmind_model_cards),
        (
            "Google Research Blog",
            lambda: parse_rss_source("Google Research", "Google", "https://research.google/blog/rss/", filter_keywords=True, max_items=25),
        ),
        ("DeepSeek Updates", parse_deepseek_updates),
        (
            "DeepSeek HuggingFace",
            lambda: parse_hf_models("DeepSeek", "deepseek-ai", "DeepSeek HuggingFace", limit=10),
        ),
        (
            "Qwen Official RSS",
            lambda: parse_rss_source("Qwen Blog", "Qwen", "https://qwen.ai/research/rss", filter_keywords=False, max_items=20),
        ),
        (
            "Qwen HuggingFace",
            lambda: parse_hf_models("Qwen", "Qwen", "Qwen HuggingFace", limit=12),
        ),
        ("ByteDance Seed Blog", parse_seed_blog),
        ("ByteDance Seed Papers", parse_seed_papers),
        (
            "ByteDance Seed HuggingFace",
            lambda: parse_hf_models("ByteDance", "ByteDance-Seed", "Seed HuggingFace", limit=10),
        ),
    ]

    all_items: list[dict[str, Any]] = []
    errors: list[str] = []
    source_stats: dict[str, int] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks}
        for fut in concurrent.futures.as_completed(future_map):
            name = future_map[fut]
            try:
                items = fut.result()
                logging.info("Fetched %-28s -> %d items", name, len(items))
                source_stats[name] = len(items)
                all_items.extend(items)
            except Exception as exc:
                msg = f"{name}: {type(exc).__name__}: {exc}"
                logging.warning("Source failed: %s", msg)
                source_stats[name] = -1
                errors.append(msg)

    # Deduplicate by canonical URL (prefer richer metadata/summary).
    deduped: dict[str, dict[str, Any]] = {}
    for item in all_items:
        key = item["id"]
        prev = deduped.get(key)
        if prev is None or (len(item.get("summary", "")) > len(prev.get("summary", ""))):
            deduped[key] = item
    return list(deduped.values()), errors, source_stats


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"initialized": False, "seen": {}, "last_check": None}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def send_toast(title: str, body: str) -> None:
    # Best-effort Windows toast notification using built-in WinRT APIs.
    safe_title = title.replace("'", "''")
    safe_body = body.replace("'", "''")
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "$tpl = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        f"$tpl.GetElementsByTagName('text').Item(0).AppendChild($tpl.CreateTextNode('{safe_title}')) > $null; "
        f"$tpl.GetElementsByTagName('text').Item(1).AppendChild($tpl.CreateTextNode('{safe_body}')) > $null; "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($tpl); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('AI Model Watcher').Show($toast)"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            timeout=10,
            check=False,
        )
    except Exception as exc:
        logging.warning("Toast notification failed: %s", exc)


def format_email(items: list[dict[str, Any]], now_str: str) -> tuple[str, str, str]:
    vendors = sorted({it["vendor"] for it in items})
    vendor_tag = "/".join(vendors)
    subject = f"[AI新发布] {vendor_tag}：发现 {len(items)} 条新模型/技术报告 ({now_str})"

    plain_lines = [f"检测到 {len(items)} 条新模型或技术报告更新（{now_str}）：", ""]
    html_cards = []
    badge_color = {
        "OpenAI": "#10a37f",
        "Anthropic": "#c96442",
        "Google": "#1a73e8",
        "Google DeepMind": "#1a73e8",
        "DeepSeek": "#4f46e5",
        "Qwen": "#7c3aed",
        "ByteDance": "#0ea5e9",
    }

    for idx, it in enumerate(items, 1):
        display_title = it.get("title_zh") or it["title"]
        orig_line = it["title"] if it.get("title_zh") and it.get("title_zh") != it["title"] else ""
        plain_lines.append(f"{idx}. [{it['vendor']} · {it['source']}] {display_title}")
        if orig_line:
            plain_lines.append(f"   原标题: {orig_line}")
        if it.get("published"):
            plain_lines.append(f"   发布时间: {it['published']}")
        if it.get("summary"):
            plain_lines.append(f"   摘要: {it['summary']}")
        plain_lines.append(f"   链接: {it['url']}")
        plain_lines.append("")

        color = badge_color.get(it["vendor"], "#444444")
        orig_html = (
            f'<div style="color:#6b7280;font-size:12px;margin-top:3px;">{html.escape(orig_line)}</div>'
            if orig_line
            else ""
        )
        pub_html = (
            f'<div style="color:#666;font-size:12px;margin-top:4px;">发布时间：{html.escape(it["published"])}</div>'
            if it.get("published")
            else ""
        )
        sum_html = (
            f'<p style="color:#333;font-size:14px;line-height:1.5;margin:8px 0 0;">{html.escape(it["summary"])}</p>'
            if it.get("summary")
            else ""
        )
        html_cards.append(
            f'<div style="border:1px solid #e5e7eb;border-left:4px solid {color};border-radius:8px;padding:12px 16px;margin-bottom:12px;background:#fff;">'
            f'<div style="margin-bottom:6px;">'
            f'<span style="display:inline-block;background:{color};color:#fff;font-size:11px;padding:2px 8px;border-radius:999px;font-weight:600;">{html.escape(it["vendor"])}</span> '
            f'<span style="color:#6b7280;font-size:12px;">{html.escape(it["source"])}</span>'
            f"</div>"
            f'<a href="{html.escape(it["url"])}" style="color:#111827;font-size:16px;font-weight:700;text-decoration:none;">{html.escape(display_title)}</a>'
            f"{orig_html}{pub_html}{sum_html}"
            f'<div style="margin-top:8px;"><a href="{html.escape(it["url"])}" style="color:{color};font-size:13px;">查看原文 →</a></div>'
            f"</div>"
        )

    html_body = (
        '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif;max-width:680px;margin:0 auto;padding:16px;background:#f9fafb;">'
        f'<h2 style="margin:0 0 4px;color:#111827;">AI 新模型与技术报告提醒</h2>'
        f'<div style="color:#6b7280;font-size:13px;margin-bottom:16px;">监控时间：{html.escape(now_str)} · 共 {len(items)} 条新动态</div>'
        + "".join(html_cards)
        + '<div style="color:#9ca3af;font-size:12px;margin-top:16px;">由本地 AI Model Watcher（每小时整点轮询）自动发送</div>'
        + "</div>"
    )
    return subject, "\n".join(plain_lines), html_body


def send_email(subject: str, plain_body: str, html_body: str) -> None:
    host = os.environ.get("SMTP_HOST", "smtp.qq.com").strip()
    port = int(os.environ.get("SMTP_PORT", "465").strip())
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    to_email = os.environ.get("TO_EMAIL", user).strip()

    if not user or not password or not to_email:
        raise RuntimeError("Missing SMTP_USER / SMTP_PASS / TO_EMAIL in .env")

    msg = EmailMessage()
    msg["From"] = email.utils.formataddr(("AI Model Watcher", user))
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(plain_body, charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")

    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls(context=context)
            smtp.login(user, password)
            smtp.send_message(msg)
    logging.info("Email sent to %s: %s", to_email, subject)


def acquire_lock() -> bool:
    if LOCK_PATH.exists():
        age = dt.datetime.now().timestamp() - LOCK_PATH.stat().st_mtime
        if age < 240:  # stale lock after 4 minutes
            return False
    LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_lock() -> None:
    try:
        LOCK_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenAI/Anthropic/Google 5-min release watcher")
    parser.add_argument("--init", action="store_true", help="Initialize baseline state without sending alerts")
    parser.add_argument("--dry-run", action="store_true", help="Print new items without sending email or saving state")
    parser.add_argument("--check-json", action="store_true", help="Fetch sources, save pending_alert.json & latest_alert.html, print JSON summary")
    parser.add_argument("--mark-seen", action="store_true", help="Mark items from pending_alert.json as seen after external delivery")
    parser.add_argument("--apply-zh", type=str, default="", help="Apply Chinese title mapping JSON file {id: title_zh} to state.json")
    parser.add_argument("--test-email", action="store_true", help="Send a test email using .env SMTP settings")
    parser.add_argument("--show-latest", type=int, default=0, help="Print N latest fetched items and exit")
    args = parser.parse_args()

    load_env(ENV_PATH)
    setup_logging(
        verbose=bool(args.init or args.dry_run or args.test_email or args.show_latest or args.mark_seen or args.apply_zh),
        stdout_logs=not args.check_json,
    )

    if args.apply_zh:
        mapping = json.loads(Path(args.apply_zh).read_text(encoding="utf-8"))
        state = load_state()
        meta = state.get("items_meta", {})
        updated = 0
        for item_id, zh_title in mapping.items():
            if item_id in meta and isinstance(zh_title, str) and zh_title.strip():
                meta[item_id]["title_zh"] = zh_title.strip()
                updated += 1
        state["items_meta"] = meta
        save_state(state)
        logging.info("Applied %d Chinese titles.", updated)
        return 0

    if args.mark_seen:
        if not PENDING_PATH.exists():
            logging.info("No pending_alert.json to mark seen.")
            return 0
        pending = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
        state = load_state()
        seen = state.get("seen", {})
        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        count = 0
        for it in pending.get("items", []):
            seen[it["id"]] = now_str
            count += 1
        state["seen"] = seen
        state["last_check"] = now_str
        save_state(state)
        PENDING_PATH.unlink(missing_ok=True)
        logging.info("Marked %d pending items as seen.", count)
        return 0

    if args.test_email:
        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        subj, plain, html_b = format_email(
            [
                {
                    "vendor": "OpenAI",
                    "source": "测试消息",
                    "title": "AI Model Watcher QQ 邮箱推送测试成功",
                    "url": "https://deploymentsafety.openai.com/",
                    "published": now_str,
                    "summary": "每 5 分钟自动检查 OpenAI、Anthropic 与 Google 的新模型和技术报告，有更新时会第一时间推送到此邮箱。",
                }
            ],
            now_str,
        )
        send_email(f"[测试] {subj}", plain, html_b)
        return 0

    if not args.dry_run and not args.show_latest:
        if not acquire_lock():
            if args.check_json:
                print(json.dumps({"skipped": True, "reason": "lock_active", "new_count": 0}, ensure_ascii=False))
            else:
                logging.info("Another instance is running; skipping.")
            return 0

    try:
        items, errors, source_stats = collect_all()
        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if args.show_latest:
            for it in items[: args.show_latest]:
                print(f"[{it['vendor']} | {it['source']}] {it['title']} -> {it['url']}")
            return 0

        state = load_state()
        seen: dict[str, str] = state.get("seen", {})
        items_meta: dict[str, dict[str, Any]] = state.get("items_meta", {})
        cutoff_ts = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=RETENTION_DAYS)).timestamp())

        # Merge fetched items (preserving existing title_zh and first_seen), skipping anything already past retention.
        active_fetched: list[dict[str, Any]] = []
        for it in items:
            prev = items_meta.get(it["id"], {})
            merged = dict(prev)
            merged.update(it)
            if prev.get("title_zh") and not it.get("title_zh"):
                merged["title_zh"] = prev["title_zh"]
            merged.setdefault("first_seen", seen.get(it["id"], now_str))
            if is_expired(merged, cutoff_ts):
                continue
            items_meta[it["id"]] = merged
            active_fetched.append(merged)

        # Forgetting mechanism: purge any stored item older than RETENTION_DAYS from active items_meta.
        # Note: `seen` keeps IDs so expired static entries are never re-emailed as "new".
        forgotten_ids = [k for k, v in items_meta.items() if is_expired(v, cutoff_ts)]
        for fid in forgotten_ids:
            items_meta.pop(fid, None)
        if forgotten_ids:
            logging.info("Forgotten %d items older than %d days.", len(forgotten_ids), RETENTION_DAYS)

        if args.init or not state.get("initialized"):
            for it in active_fetched:
                seen[it["id"]] = now_str
            state = {
                "initialized": True,
                "retention_days": RETENTION_DAYS,
                "seen": seen,
                "items_meta": items_meta,
                "source_stats": source_stats,
                "last_check": now_str,
                "last_errors": errors,
            }
            if not args.dry_run:
                save_state(state)
            if args.check_json:
                print(json.dumps({"initialized": True, "seen_count": len(seen), "active_count": len(items_meta), "forgotten_count": len(forgotten_ids), "new_count": 0, "errors": errors, "source_stats": source_stats}, ensure_ascii=False))
            else:
                logging.info("Baseline initialized with %d active items (%d forgotten).", len(items_meta), len(forgotten_ids))
            return 0

        new_items = [it for it in active_fetched if it["id"] not in seen]
        logging.info("Checked %d active items (forgotten %d), found %d new.", len(active_fetched), len(forgotten_ids), len(new_items))

        if args.check_json:
            state["retention_days"] = RETENTION_DAYS
            state["items_meta"] = items_meta
            state["source_stats"] = source_stats
            state["last_check"] = now_str
            state["last_errors"] = errors
            save_state(state)
            payload: dict[str, Any] = {
                "checked_at": now_str,
                "retention_days": RETENTION_DAYS,
                "total_items": len(items_meta),
                "forgotten_count": len(forgotten_ids),
                "new_count": len(new_items),
                "errors": errors,
                "source_stats": source_stats,
                "items": new_items,
            }
            if new_items:
                subject, _, html_b = format_email(new_items, now_str)
                # Keep Gmail subject free of Windows cmd special characters (%, ", &, |, <, >)
                safe_subject = re.sub(r'[%\"&|<>]', " ", subject).strip()
                payload["subject"] = safe_subject
                payload["html_path"] = str(LATEST_HTML_PATH)
                payload["pending_path"] = str(PENDING_PATH)
                PENDING_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                LATEST_HTML_PATH.write_text(html_b, encoding="utf-8")
            print(json.dumps(payload, ensure_ascii=False))
            return 0

        if new_items:
            if args.dry_run:
                for it in new_items:
                    print(f"NEW [{it['vendor']} | {it['source']}] {it['title']} -> {it['url']}")
                return 0

            subject, plain, html_b = format_email(new_items, now_str)
            sent_any = False

            if os.environ.get("SMTP_PASS", "").strip() and os.environ.get("TO_EMAIL", "").strip():
                send_email(subject, plain, html_b)
                sent_any = True
            else:
                logging.warning("SMTP credentials not configured in .env; skipping email send.")

            if os.environ.get("ENABLE_TOAST", "0").strip() in ("1", "true", "yes"):
                first = new_items[0]
                send_toast(
                    f"AI 新发布 ({len(new_items)} 条)",
                    f"[{first['vendor']}] {first['title'][:80]}",
                )
                sent_any = True

            # Only mark items as seen after at least one notification succeeded.
            if sent_any:
                for it in new_items:
                    seen[it["id"]] = now_str
        else:
            logging.info("No new models or technical reports.")

        state["seen"] = seen
        state["items_meta"] = items_meta
        state["source_stats"] = source_stats
        state["last_check"] = now_str
        state["last_errors"] = errors
        if not args.dry_run:
            save_state(state)
        return 0
    finally:
        if not args.dry_run and not args.show_latest:
            release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
