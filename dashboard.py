#!/usr/bin/env python3
"""Editorial magazine-style local web dashboard for AI Model Watcher (pure Python stdlib).

Serves http://127.0.0.1:8765 reading live state.json and providing POST /api/check to trigger a scan.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import os
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import watcher  # noqa: E402

HOST = "127.0.0.1"
PORT = 8765

SOURCES_META = [
    {"name": "OpenAI System Cards", "vendor": "OpenAI", "url": "https://deploymentsafety.openai.com/", "desc": "模型安全与能力评估卡"},
    {"name": "OpenAI News RSS", "vendor": "OpenAI", "url": "https://openai.com/news/rss.xml", "desc": "官方模型发布与研究公告"},
    {"name": "OpenAI Release Notes", "vendor": "OpenAI", "url": "https://openai.com/products/release-notes/rss.xml", "desc": "API 与产品更新日志"},
    {"name": "Anthropic News", "vendor": "Anthropic", "url": "https://www.anthropic.com/news", "desc": "Claude 模型与重大发布"},
    {"name": "Anthropic Research", "vendor": "Anthropic", "url": "https://www.anthropic.com/research", "desc": "安全、对齐与前沿研究"},
    {"name": "Anthropic Research Mirror", "vendor": "Anthropic", "url": "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_research.xml", "desc": "补全发布日期与英文摘要"},
    {"name": "Google DeepMind Blog", "vendor": "Google", "url": "https://deepmind.google/blog/feed/basic/", "desc": "Gemini / Alpha 系列动态"},
    {"name": "Google DeepMind Model Cards", "vendor": "Google", "url": "https://deepmind.google/models/model-cards/", "desc": "模型卡与 PDF 技术报告"},
    {"name": "Google Research Blog", "vendor": "Google", "url": "https://research.google/blog/rss/", "desc": "算法、理论与开源医疗模型"},
    {"name": "DeepSeek Updates", "vendor": "DeepSeek", "url": "https://api-docs.deepseek.com/updates", "desc": "官方 API 与模型更新日志"},
    {"name": "DeepSeek HuggingFace", "vendor": "DeepSeek", "url": "https://huggingface.co/deepseek-ai", "desc": "官方开源模型权重"},
    {"name": "Qwen Official RSS", "vendor": "Qwen", "url": "https://qwen.ai/research/rss", "desc": "通义千问官方研究博客"},
    {"name": "Qwen HuggingFace", "vendor": "Qwen", "url": "https://huggingface.co/Qwen", "desc": "Qwen 开源权重库"},
    {"name": "ByteDance Seed Blog", "vendor": "ByteDance", "url": "https://seed.bytedance.com/zh/", "desc": "Seed 官方中文博客"},
    {"name": "ByteDance Seed Papers", "vendor": "ByteDance", "url": "https://seed.bytedance.com/zh/research", "desc": "技术论文与模型卡"},
    {"name": "ByteDance Seed HuggingFace", "vendor": "ByteDance", "url": "https://huggingface.co/ByteDance-Seed", "desc": "Seed 开源模型权重"},
]


def parse_ts(pub: str) -> tuple[int | None, str]:
    if not pub:
        return None, ""
    pub = pub.strip()
    try:
        d = email.utils.parsedate_to_datetime(pub)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return int(d.timestamp()), d.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d", "%Y.%m.%d"):
        try:
            d = dt.datetime.strptime(pub, fmt).replace(tzinfo=dt.timezone.utc)
            return int(d.timestamp()), d.strftime("%Y-%m-%d")
        except Exception:
            pass
    return None, pub


def classify(it: dict[str, Any]) -> str:
    txt = f"{it.get('title', '')} {it.get('source', '')} {' '.join(it.get('categories', []))}".lower()
    if "system card" in txt or "model card" in txt:
        return "card"
    if any(k in txt for k in ("research", "report", "paper", "proof", "evaluation", "safety", "flashprove", "index")):
        return "report"
    return "model"


def build_payload() -> dict[str, Any]:
    watcher.load_env(watcher.ENV_PATH)
    state = watcher.load_state()
    meta_map = state.get("items_meta", {})
    cutoff_ts = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=watcher.RETENTION_DAYS)).timestamp())
    items = []
    for raw in meta_map.values():
        if watcher.is_expired(raw, cutoff_ts):
            continue
        ts, disp = parse_ts(raw.get("published", ""))
        vendor = "Google" if "Google" in raw.get("vendor", "") else raw.get("vendor", "")
        title = (raw.get("title") or "").replace("&amp;", "&").replace("&#x27;", "'")
        title_zh = (raw.get("title_zh") or "").strip()
        summary = (raw.get("summary") or "").replace("&amp;", "&").replace("&#x27;", "'")
        items.append(
            {
                "vendor": vendor,
                "source": raw.get("source", ""),
                "title": title,
                "title_zh": title_zh or title,
                "url": raw.get("url", ""),
                "date_display": disp,
                "date_short": disp[:10] if disp and re.match(r"\d{4}-\d{2}-\d{2}", disp) else "",
                "ts": ts,
                "summary": summary,
                "kind": classify(raw),
            }
        )
    items.sort(key=lambda x: (x["ts"] is not None, x["ts"] or 0, x["title"]), reverse=True)
    return {
        "last_check": state.get("last_check") or "",
        "retention_days": state.get("retention_days", watcher.RETENTION_DAYS),
        "errors": state.get("last_errors", []),
        "source_stats": state.get("source_stats", {}),
        "sources_meta": SOURCES_META,
        "email_target": os.environ.get("TO_EMAIL", "").strip() or "your-email@example.com",
        "items": items,
    }


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>AI Radar · 前沿模型周刊</title>
<style>
  :root { --bg:#f7f5f1; --card:#ffffff; --fg:#1a1917; --muted:#6f6b63; --border:#e6e1d8; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#101114; --card:#17191f; --fg:#f4f2ee; --muted:#9a968e; --border:#262932; }
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--fg); -webkit-font-smoothing:antialiased; }
  .serif { font-family:Georgia,"Songti SC","STSong","Noto Serif SC",serif; }
  a { color:inherit; text-decoration:none; }
  .wrap { max-width:1040px; margin:0 auto; padding:0 24px; }
  header { border-bottom:1px solid var(--border); background:var(--bg); }
  .topline { display:flex; justify-content:space-between; font-size:11.5px; color:var(--muted); padding:14px 0 8px; border-bottom:1px solid var(--border); gap:12px; flex-wrap:wrap; }
  .mast { display:flex; justify-content:space-between; align-items:center; gap:16px; padding:20px 0; flex-wrap:wrap; }
  .brand { border:none; background:none; padding:0; text-align:left; color:var(--fg); cursor:pointer; }
  .brand-title { font-size:32px; font-weight:700; letter-spacing:-.02em; line-height:1; }
  .brand-sub { font-size:12px; color:var(--muted); margin-top:6px; }
  .controls { display:flex; gap:10px; align-items:center; }
  input[type=search] { padding:8px 14px; border-radius:999px; border:1px solid var(--border); background:var(--card); color:var(--fg); font-size:12.5px; width:220px; outline:none; }
  .btn { padding:8px 14px; border-radius:999px; border:1px solid var(--border); background:var(--card); color:var(--fg); font-size:12px; font-weight:600; cursor:pointer; }
  .tabs { position:relative; display:flex; gap:6px; overflow-x:auto; padding-bottom:14px; }
  .nav-pill { position:absolute; top:0; left:0; border-radius:999px; background:var(--fg); transition:transform .32s cubic-bezier(.22,1,.36,1), width .32s cubic-bezier(.22,1,.36,1); pointer-events:none; z-index:0; }
  .tab { position:relative; z-index:1; border:1px solid transparent; background:transparent; color:var(--muted); font-size:12.5px; padding:6px 12px; border-radius:999px; cursor:pointer; white-space:nowrap; display:inline-flex; align-items:center; gap:6px; transition:color .22s ease; }
  .tab:hover { color:var(--fg); }
  .tab.active { color:var(--bg); font-weight:600; }
  @keyframes ambient-breathe { 0%, 100% { transform:scale(1) translate(0,0); opacity:.72; } 50% { transform:scale(1.12) translate(-10px,8px); opacity:1; } }
  .lead-orb { position:absolute; right:-56px; top:-56px; width:220px; height:220px; border-radius:999px; pointer-events:none; filter:blur(42px); animation:ambient-breathe 9s ease-in-out infinite; }
  .dot { width:6px; height:6px; border-radius:99px; display:inline-block; }
  main { padding:30px 0 48px; display:grid; gap:28px; }
  .bento { display:grid; grid-template-columns:7fr 5fr; gap:16px; }
  @media (max-width:860px) { .bento { grid-template-columns:1fr; } }
  .card { position:relative; overflow:hidden; background:var(--card); border:1px solid var(--border); border-radius:18px; padding:22px; transition:transform .28s cubic-bezier(.22,1,.36,1), box-shadow .28s ease, border-color .28s ease; display:flex; flex-direction:column; justify-content:space-between; gap:14px; }
  .card::before { content:""; position:absolute; inset:0; border-radius:inherit; pointer-events:none; opacity:0; transition:opacity .28s ease; background:radial-gradient(300px circle at var(--mx,50%) var(--my,50%), var(--spot,rgba(255,255,255,.12)), transparent 65%); }
  .card:hover::before { opacity:1; }
  .card:hover { transform:translateY(-2px); border-color:var(--spot-bd, var(--fg)); box-shadow:0 16px 34px -20px rgba(0,0,0,.35); }
  @keyframes radar-spin { from { transform:rotate(0deg); } to { transform:rotate(360deg); } }
  .radar-arm { transform-origin:12px 12px; animation:radar-spin 6s linear infinite; }
  @keyframes enter-up { from { opacity:0; transform:translateY(12px) scale(.992); } to { opacity:1; transform:translateY(0) scale(1); } }
  .stagger { opacity:0; animation:enter-up .52s cubic-bezier(.22,1,.36,1) forwards; }
  @keyframes grow-x { from { transform:scaleX(0); } to { transform:scaleX(1); } }
  .pulse-bar { display:flex; height:8px; border-radius:99px; overflow:hidden; gap:2px; background:var(--card); transform-origin:left center; animation:grow-x .85s cubic-bezier(.22,1,.36,1) forwards; }
  .scroll-bar { position:fixed; top:0; left:0; right:0; height:2px; z-index:50; transform-origin:left center; transform:scaleX(0); pointer-events:none; background:linear-gradient(90deg,#10a37f,#c96442,#2563eb,#4f46e5,#7c3aed,#0ea5e9); opacity:.85; }
  .lead-grid { position:absolute; inset:0; pointer-events:none; opacity:.06; background-image:linear-gradient(currentColor 1px,transparent 1px),linear-gradient(90deg,currentColor 1px,transparent 1px); background-size:28px 28px; -webkit-mask-image:radial-gradient(circle at 82% 22%,#000 0%,transparent 62%); mask-image:radial-gradient(circle at 82% 22%,#000 0%,transparent 62%); }
  @media (prefers-reduced-motion: reduce) { .radar-arm, .lead-orb, .stagger, .pulse-bar { animation:none!important; opacity:1!important; transform:none!important; } .card, .nav-pill { transition:none!important; } }
  .lead { padding:28px; min-height:240px; }
  .side-stack { display:flex; flex-direction:column; gap:16px; }
  .meta { display:flex; justify-content:space-between; align-items:center; font-size:12px; color:var(--muted); gap:8px; }
  .pill { padding:2px 10px; border-radius:999px; font-weight:600; font-size:11.5px; }
  .pulse-legend { display:flex; flex-wrap:wrap; justify-content:space-between; gap:12px; font-size:12px; color:var(--muted); margin-top:8px; }
  .sec-bar { display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid var(--border); padding-bottom:10px; }
  .kbtns { display:flex; gap:16px; }
  .kbtn { border:none; background:none; color:var(--muted); font-size:12.5px; cursor:pointer; }
  .kbtn.active { color:var(--fg); font-weight:600; }
  .grid2 { display:grid; grid-template-columns:repeat(2,1fr); gap:16px; }
  .grid3 { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; }
  @media (max-width:780px) { .grid2, .grid3 { grid-template-columns:1fr; } }
  .sum { font-size:12.5px; color:var(--muted); line-height:1.55; margin:0; }
  .more { text-align:center; padding-top:12px; }
  footer { border-top:1px solid var(--border); padding:22px 0 38px; font-size:12px; color:var(--muted); display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; }
</style>
</head>
<body>
<div class="scroll-bar" id="scrollBar"></div>
<header><div class="wrap">
  <div class="topline">
    <span id="topline-date">前沿模型与技术报告</span>
    <span>● 每小时整点巡检 · 自动中文译题</span>
  </div>
  <div class="mast">
    <button class="brand" style="display:flex;align-items:center;gap:14px" onclick="state.tab='home';state.kind='all';state.limit=12;render()">
      <span style="width:40px;height:40px;border-radius:12px;border:1px solid var(--border);background:var(--card);display:inline-flex;align-items:center;justify-content:center">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <circle cx="12" cy="12" r="9" opacity=".25"/><circle cx="12" cy="12" r="5" opacity=".45"/><circle cx="12" cy="12" r="1.5" fill="#10a37f" stroke="none"/>
          <g class="radar-arm"><path d="M12 12L19 6" stroke="#10a37f" stroke-width="1.6" stroke-linecap="round"/><circle cx="19" cy="6" r="1.4" fill="#10a37f" stroke="none"/></g>
        </svg>
      </span>
      <span><div class="brand-title serif">AI Radar</div><div class="brand-sub">前沿模型与技术报告 · 精选刊</div></span>
    </button>
    <div class="controls">
      <input type="search" id="qi" placeholder="检索模型、论文或厂商…" />
      <button class="btn" id="scanBtn">↻ 立即刷新</button>
    </div>
  </div>
  <nav class="tabs" id="tabs"></nav>
</div></header>
<div class="wrap"><main id="main"></main><footer id="footer"></footer></div>
<script>
const V = {
  OpenAI:{ name:'OpenAI', full:'OpenAI', color:'#10a37f', glow:'rgba(16,163,127,.14)', desc:'GPT-6 系列、全双工实时视频模型与系统安全卡。' },
  Anthropic:{ name:'Anthropic', full:'Anthropic', color:'#c96442', glow:'rgba(201,100,66,.14)', desc:'Claude 前沿模型、可验证推理与 AI 经济指数研究。' },
  Google:{ name:'Google', full:'Google DeepMind', color:'#2563eb', glow:'rgba(37,99,235,.14)', desc:'Gemini 4 家族、科学发现与开源模型卡。' },
  DeepSeek:{ name:'DeepSeek', full:'DeepSeek', color:'#4f46e5', glow:'rgba(79,70,229,.14)', desc:'API 模型迭代与 deepseek-ai 开源权重发布。' },
  Qwen:{ name:'Qwen', full:'通义千问 Qwen', color:'#7c3aed', glow:'rgba(124,58,237,.14)', desc:'Qwen4 多模态、代码生成统一表征与开源矩阵。' },
  ByteDance:{ name:'字节', full:'字节跳动 · Seed', color:'#0ea5e9', glow:'rgba(14,165,233,.14)', desc:'Seed3D、Seed Audio、开源基座与技术论文。' }
};
let DATA = null;
const state = { tab:'home', kind:'all', q:'', limit:12 };
const esc = s => String(s||'').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const sdate = it => it.date_short ? it.date_short.slice(5) : '置顶';
const sub = it => it.summary || (it.title_zh && it.title_zh !== it.title ? it.title : it.source);

async function loadData() { DATA = await (await fetch('/api/data')).json(); render(); }
document.getElementById('qi').addEventListener('input', e => { state.q = e.target.value; state.limit = 40; render(); });
document.getElementById('scanBtn').addEventListener('click', async () => {
  const b = document.getElementById('scanBtn'); b.textContent = '扫描中…'; b.disabled = true;
  try { await fetch('/api/check', { method:'POST' }); await window.addEventListener('resize', () => { if (DATA) renderNav(); });
loadData(); b.textContent = '✓ 已刷新'; }
  catch { b.textContent = '失败'; }
  setTimeout(() => { b.textContent = '↻ 立即刷新'; b.disabled = false; }, 1400);
});

function filtered() {
  const q = state.q.trim().toLowerCase();
  return DATA.items.filter(it => {
    if (V[state.tab] && it.vendor !== state.tab) return false;
    if (state.kind !== 'all' && it.kind !== state.kind) return false;
    if (q && !`${it.title_zh||''} ${it.title} ${it.summary} ${V[it.vendor]?.full||''}`.toLowerCase().includes(q)) return false;
    return true;
  });
}

function renderNav() {
  const nav = document.getElementById('tabs');
  const items = [['home','首页'], ...Object.keys(V).map(k=>[k,V[k].name]), ['health','信源']];
  if (!nav.querySelector('button')) {
    nav.innerHTML = `<div class="nav-pill" id="navPill"></div>` + items.map(([id,l]) =>
      `<button class="tab" data-tab="${id}" onclick="state.tab='${id}';state.kind='all';state.limit=12;render()">${V[id]?`<span class="dot" style="background:${V[id].color}"></span>`:''}${l}</button>`
    ).join('');
  }
  const pill = document.getElementById('navPill');
  nav.querySelectorAll('button').forEach(b => {
    const active = b.dataset.tab === state.tab;
    b.classList.toggle('active', active);
    if (active && pill) {
      requestAnimationFrame(() => {
        pill.style.width = b.offsetWidth + 'px';
        pill.style.height = b.offsetHeight + 'px';
        pill.style.transform = `translate(${b.offsetLeft}px, ${b.offsetTop}px)`;
      });
    }
  });
}

function render() {
  document.getElementById('topline-date').textContent = `近 ${DATA.retention_days||30} 天归档 · 上次同步 ${(DATA.last_check||'—').slice(5,16)}`;
  renderNav();
  const m = document.getElementById('main');

  if (state.tab === 'health') {
    m.innerHTML = `<div class="card"><div><div style="font-size:11.5px;color:var(--muted)">MONITORING STATUS</div><h1 class="serif" style="margin:6px 0">16 个信源运行状态</h1><p class="sum">每小时整点扫描六大实验室官方更新；新标题自动译为中文并推送至 ${esc(DATA.email_target)}；超过 ${DATA.retention_days||30} 天自动遗忘。</p></div></div>
      <div class="grid3">${DATA.sources_meta.map(s => {
        const vm = V[s.vendor]; const n = DATA.source_stats[s.name]; const ok = n !== undefined && n >= 0;
        return `<a class="card" style="border-top:2px solid ${vm.color}" href="${esc(s.url)}" target="_blank" rel="noopener">
          <div><div class="meta"><span style="color:${vm.color};font-weight:600">${vm.name}</span><span style="color:${ok?'#10a37f':'#ef4444'}">${ok?'● 正常':'● 异常'}</span></div>
          <div style="font-weight:650;margin-top:8px">${esc(s.name)}</div><p class="sum" style="margin-top:4px">${esc(s.desc)}</p></div>
          <div style="font-size:12px;color:var(--muted)">当前抓取 ${ok?n:0} 条</div></a>`;
      }).join('')}</div>`;
  } else {
    let html = '';
    const skipLead = (state.tab === 'home' && !state.q.trim() && state.kind === 'all');
    if (skipLead && DATA.items.length >= 3) {
      const [lead, s1, s2] = DATA.items.filter(i => i.ts !== null).slice(0, 3);
      const lm = V[lead.vendor];
      html += `<div class="bento">
        <a id="leadCard" class="card lead stagger" style="--spot:${lm.glow};--spot-bd:${lm.color}66;background:radial-gradient(circle at 86% 18%, ${lm.glow}, transparent 52%), var(--card)" href="${esc(lead.url)}" target="_blank" rel="noopener">
          <div class="lead-orb" style="background:${lm.glow}"></div>
          <div class="lead-grid"></div>
          <div style="position:relative;z-index:1"><div class="meta"><span class="pill" style="color:${lm.color};background:${lm.glow}">${lm.name}</span><span>头版最新 · ${esc(lead.date_display||lead.date_short)}</span></div>
          <h2 class="serif" style="font-size:29px;margin:14px 0 10px;line-height:1.25">${esc(lead.title_zh||lead.title)}</h2>
          <p class="sum">${esc(sub(lead))}</p></div>
          <div class="meta" style="position:relative;z-index:1"><span>${esc(lead.source)}</span><span style="color:${lm.color};font-weight:600">阅读全文 →</span></div>
        </a>
        <div class="side-stack">${[s1, s2].map((it, idx) => {
          const vm = V[it.vendor];
          return `<a class="card stagger" style="flex:1;border-left:3px solid ${vm.color};--spot:${vm.glow};--spot-bd:${vm.color}55;animation-delay:${80+idx*60}ms" href="${esc(it.url)}" target="_blank" rel="noopener">
            <div><div class="meta"><span style="color:${vm.color};font-weight:600">${vm.name}</span><span>${sdate(it)}</span></div>
            <h3 class="serif" style="font-size:18px;margin:10px 0 6px;line-height:1.35">${esc(it.title_zh||it.title)}</h3></div>
            <p class="sum">${esc(sub(it))}</p></a>`;
        }).join('')}</div></div>`;
      const total = DATA.items.length;
      const st = Object.keys(V).map(k => ({ ...V[k], n: DATA.items.filter(i=>i.vendor===k).length })).sort((a,b)=>b.n-a.n);
      html += `<div><div class="pulse-bar">${st.map(s => `<div style="width:${(s.n/total*100).toFixed(2)}%;background:${s.color}"></div>`).join('')}</div>
        <div class="pulse-legend"><div>${st.map(s=>`<span style="margin-right:14px"><span class="dot" style="background:${s.color};margin-right:5px"></span>${s.name} ${s.n}</span>`).join('')}</div><span>近 ${DATA.retention_days||30} 天共 ${total} 条</span></div></div>`;
    } else if (V[state.tab]) {
      const vm = V[state.tab]; const cnt = DATA.items.filter(i=>i.vendor===state.tab).length;
      html += `<div class="card" style="flex-direction:row;align-items:flex-end;flex-wrap:wrap;border-left:4px solid ${vm.color};background:radial-gradient(circle at 90% 20%, ${vm.glow}, transparent 50%), var(--card)">
        <div><div style="font-size:12px;color:${vm.color};font-weight:600">厂商专栏</div><h1 class="serif" style="margin:6px 0;font-size:28px">${vm.full}</h1><p class="sum">${vm.desc}</p></div>
        <div style="text-align:right"><div class="serif" style="font-size:30px;font-weight:700">${cnt}</div><div style="font-size:12px;color:var(--muted)">近 30 天条目</div></div></div>`;
    }

    html += `<div class="sec-bar"><strong>${state.tab==='home'?'按时间流':'全部动态'}</strong><div class="kbtns">${[['all','全部'],['model','新模型'],['report','技术报告'],['card','模型卡']].map(([k,l])=>`<button class="kbtn ${state.kind===k?'active':''}" onclick="state.kind='${k}';state.limit=16;render()">${l}</button>`).join('')}</div></div>`;
    let pool = filtered(); if (skipLead) pool = pool.slice(3);
    const shown = pool.slice(0, state.limit);
    html += shown.length ? `<div class="grid2">${shown.map((it, idx) => {
      const vm = V[it.vendor]; const kl = it.kind==='card'?'模型卡':it.kind==='report'?'报告':'发布';
      return `<a class="card stagger" style="--spot:${vm.glow};--spot-bd:${vm.color}55;animation-delay:${Math.min(idx*38,360)}ms" href="${esc(it.url)}" target="_blank" rel="noopener">
        <div><div class="meta"><span style="color:${vm.color};font-weight:600"><span class="dot" style="background:${vm.color};margin-right:6px"></span>${vm.name} · ${kl}</span><span>${sdate(it)}</span></div>
        <div style="font-size:15.5px;font-weight:650;line-height:1.45;margin-top:10px">${esc(it.title_zh||it.title)}</div></div>
        <p class="sum">${esc(sub(it))}</p></a>`;
    }).join('')}</div>` : `<div class="card" style="text-align:center;color:var(--muted);padding:44px">未找到匹配内容</div>`;
    if (pool.length > state.limit) html += `<div class="more"><button class="btn" onclick="state.limit+=16;render()">加载更多（剩余 ${pool.length-state.limit} 条）</button></div>`;
    m.innerHTML = html;
  }
  document.getElementById('footer').innerHTML = `<span>覆盖 OpenAI · Anthropic · Google · DeepSeek · Qwen · 字节跳动</span><span>推送邮箱：${esc(DATA.email_target)}</span>`;
  document.querySelectorAll('.card').forEach(card => {
    card.addEventListener('pointermove', e => {
      const r = card.getBoundingClientRect();
      card.style.setProperty('--mx', (e.clientX - r.left) + 'px');
      card.style.setProperty('--my', (e.clientY - r.top) + 'px');
    });
  });
  const lc = document.getElementById('leadCard');
  if (lc && matchMedia('(pointer:fine)').matches && !matchMedia('(prefers-reduced-motion:reduce)').matches) {
    lc.addEventListener('pointermove', e => {
      const r = lc.getBoundingClientRect();
      const px = (e.clientX - r.left) / r.width - .5, py = (e.clientY - r.top) / r.height - .5;
      lc.style.transform = `perspective(900px) rotateX(${(-py*3).toFixed(2)}deg) rotateY(${(px*3.4).toFixed(2)}deg) translateY(-2px)`;
    });
    lc.addEventListener('pointerleave', () => { lc.style.transform = ''; });
  }
}
window.addEventListener('scroll', () => {
  const s = document.getElementById('scrollBar');
  const max = Math.max(1, document.documentElement.scrollHeight - innerHeight);
  s.style.transform = `scaleX(${Math.min(1, scrollY / max).toFixed(4)})`;
}, { passive:true });
window.addEventListener('resize', () => { if (DATA) renderNav(); });
loadData();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/api/data":
            self._send(200, json.dumps(build_payload(), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        else:
            self._send(200, DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self) -> None:
        if self.path == "/api/check":
            items, errors, stats = watcher.collect_all()
            now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            state = watcher.load_state()
            seen = state.get("seen", {})
            meta = state.get("items_meta", {})
            cutoff_ts = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=watcher.RETENTION_DAYS)).timestamp())
            for it in items:
                prev = meta.get(it["id"], {})
                merged = dict(prev)
                merged.update(it)
                if prev.get("title_zh") and not it.get("title_zh"):
                    merged["title_zh"] = prev["title_zh"]
                merged.setdefault("first_seen", seen.get(it["id"], now_str))
                if watcher.is_expired(merged, cutoff_ts):
                    meta.pop(it["id"], None)
                    continue
                meta[it["id"]] = merged
            for fid in [k for k, v in list(meta.items()) if watcher.is_expired(v, cutoff_ts)]:
                meta.pop(fid, None)
            state["items_meta"] = meta
            state["source_stats"] = stats
            state["last_check"] = now_str
            state["last_errors"] = errors
            watcher.save_state(state)
            self._send(200, json.dumps({"ok": True, "checked_at": now_str, "total": len(meta), "errors": errors}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        else:
            self._send(404, b"Not Found", "text/plain")

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    watcher.setup_logging(verbose=False, stdout_logs=False)
    url = f"http://{HOST}:{PORT}"
    print(f"AI Radar local dashboard running at {url} (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
