from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .snowflake import tz_from_offset

DIMENSION_LABELS = [
    ("effective_qa", "有效答疑", "30%"),
    ("technical_accuracy", "技术准确性", "25%"),
    ("problem_closure", "解决问题闭环", "20%"),
    ("attitude_patience", "态度耐心", "15%"),
    ("water_ratio_control", "水群比例控制", "10%"),
]


def _safe_json_for_script(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def build_discord_markdown_summary(payload: dict[str, Any]) -> str:
    app = payload.get("applicant") or {}
    ov = (payload.get("metrics") or {}).get("overview") or {}
    ev = payload.get("evaluation") or {}
    dims = ev.get("dimensions") or {}
    bonuses = ev.get("bonuses") or []
    penalties = ev.get("penalties") or []
    cases = payload.get("evidence_cases") or []

    name = app.get("display_name") or app.get("user_id") or "未知用户"
    uid = app.get("user_id") or ""
    verdict = ev.get("verdict") or "待评估"
    score = ev.get("overall_score")
    score_str = f"{score:.1f}/100" if isinstance(score, (int, float)) else "-"

    lines = [
        f"## 📋 答疑身份组盾构审核报告 — {name} (`{uid}`)",
        f"- **审核结论**：**{verdict}**（综合评分：**{score_str}**）",
        f"- **数据范围**：{ov.get('first_message_local') or '-'} ~ {ov.get('last_message_local') or '-'}（共 **{ov.get('total_messages', 0)}** 条，活跃 **{ov.get('active_days', 0)}** 天）",
        f"- **核心指标**：有效答疑 **{ov.get('effective_qa_count', 0)}** 条（{ov.get('effective_qa_rate_pct', 0)}%），水群占比 **{ov.get('water_ratio_pct', 0)}%**，独立帮助 **{ov.get('unique_helpees', 0)}** 人，回复率 **{ov.get('reply_rate_pct', 0)}%**",
    ]
    pie_dist = payload.get("pie_distribution") or []
    non_zero_pie = [s for s in pie_dist if int(s.get("val", 0) or 0) > 0]
    if non_zero_pie:
        dist_str = " / ".join(
            f"{s['label']} {s['val']}条({s.get('pct', 0)}%)" for s in non_zero_pie
        )
        lines.append(f"- **发言类型分布**（{payload.get('classification_source') or '分类统计'}）：{dist_str}")

    lines.extend([
        "",
        "### 五维评分",
    ])
    for key, label, weight in DIMENSION_LABELS:
        d = dims.get(key) or {}
        ds = d.get("score", "-")
        dr = d.get("reason", "")
        lines.append(f"- **{label}** ({weight})：`{ds}/100` — {dr}")

    if bonuses:
        lines.append("")
        lines.append("### ➕ 加分项")
        for b in bonuses:
            if isinstance(b, dict):
                pts = b.get("points")
                pts_s = f" (+{pts})" if pts is not None else ""
                lines.append(f"- **{b.get('label', '加分')}**{pts_s}：{b.get('detail', '')}")
            else:
                lines.append(f"- {b}")

    if penalties:
        lines.append("")
        lines.append("### ➖ 扣分项 / 风险项")
        for p in penalties:
            if isinstance(p, dict):
                pts = p.get("points")
                pts_s = f" ({pts})" if pts is not None else ""
                lines.append(f"- **{p.get('label', '扣分')}**{pts_s}：{p.get('detail', '')}")
            else:
                lines.append(f"- {p}")

    if ev.get("summary"):
        lines.append("")
        lines.append("### 综合评语")
        lines.append(ev["summary"])

    if cases:
        lines.append("")
        lines.append("### 关键证据链接")
        for c in cases[:6]:
            tag = c.get("case_type") or "案例"
            note = c.get("ai_note") or c.get("title") or ""
            url = c.get("jump_url") or ""
            if url:
                lines.append(f"- [{tag}] {note} — <{url}>")
            else:
                lines.append(f"- [{tag}] {note}")

    return "\n".join(lines)


HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>答疑盾构审核报告</title>
<style>
  :root {
    --bg: #0c0e14;
    --surface: #131620;
    --surface-subtle: #191d2a;
    --border: rgba(148, 163, 184, 0.12);
    --border-strong: rgba(148, 163, 184, 0.22);
    --text: #eef2f7;
    --text-muted: #94a0b8;
    --text-dim: #647089;
    --accent: #6366f1;
    --accent-text: #818cf8;
    --accent-soft: rgba(99, 102, 241, 0.14);
    --green: #22c55e;
    --green-soft: rgba(34, 197, 94, 0.13);
    --amber: #f59e0b;
    --amber-soft: rgba(245, 158, 11, 0.13);
    --rose: #f43f5e;
    --rose-soft: rgba(244, 63, 94, 0.13);
    --sky: #38bdf8;
    --sky-soft: rgba(56, 189, 248, 0.12);
    --radius: 14px;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  [data-theme="light"] {
    --bg: #f5f7fb;
    --surface: #ffffff;
    --surface-subtle: #f1f4f9;
    --border: rgba(15, 23, 42, 0.08);
    --border-strong: rgba(15, 23, 42, 0.16);
    --text: #0f172a;
    --text-muted: #475569;
    --text-dim: #64748b;
    --accent: #4f46e5;
    --accent-text: #4f46e5;
    --accent-soft: rgba(79, 70, 229, 0.09);
    --green: #16a34a;
    --green-soft: rgba(22, 163, 74, 0.10);
    --amber: #d97706;
    --amber-soft: rgba(217, 119, 6, 0.10);
    --rose: #e11d48;
    --rose-soft: rgba(225, 29, 72, 0.09);
    --sky: #0284c7;
    --sky-soft: rgba(2, 132, 199, 0.09);
  }
  *, *::before, *::after { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 28px 16px 56px;
    background: var(--bg);
    color: var(--text);
    font-family: var(--font);
    font-size: 14px;
    line-height: 1.6;
    -webkit-font-smoothing: antialiased;
    font-variant-numeric: tabular-nums;
  }
  a { color: var(--sky); text-decoration: none; }
  a:hover { text-decoration: underline; }
  button:focus-visible, a:focus-visible, input:focus-visible, select:focus-visible, summary:focus-visible {
    outline: 2px solid var(--accent); outline-offset: 2px;
  }

  .sheet {
    max-width: 860px;
    margin: 0 auto;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
  }
  .block { padding: 22px 26px; border-bottom: 1px solid var(--border); }
  .block:last-child { border-bottom: none; }
  @media (max-width: 600px) { .block { padding: 18px 16px; } }

  /* Buttons & Badges */
  .btn {
    display: inline-flex; align-items: center; gap: 6px;
    border: 1px solid var(--border-strong); background: transparent; color: var(--text);
    padding: 6px 12px; border-radius: 8px; font-size: 12.5px; font-weight: 600;
    cursor: pointer; transition: background .15s; white-space: nowrap;
  }
  .btn:hover { background: var(--surface-subtle); }
  .btn-primary { background: var(--accent); border-color: transparent; color: #fff; }
  .btn-primary:hover { opacity: 0.92; background: var(--accent); }
  .btn-icon { padding: 6px 9px; }

  .badge {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 650;
  }
  .badge-green { background: var(--green-soft); color: var(--green); }
  .badge-amber { background: var(--amber-soft); color: var(--amber); }
  .badge-rose { background: var(--rose-soft); color: var(--rose); }
  .badge-accent { background: var(--accent-soft); color: var(--accent-text); }
  .badge-muted { background: var(--surface-subtle); color: var(--text-muted); }

  /* Block 1: Header + Inline Stat Strip */
  .head-top {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: nowrap;
  }
  @media (max-width: 640px) { .head-top { flex-wrap: wrap; } }
  .identity { display: flex; align-items: center; gap: 14px; min-width: 0; }
  .avatar {
    width: 48px; height: 48px; border-radius: 12px;
    background: var(--accent); color: #fff; font-size: 18px; font-weight: 800;
    display: grid; place-items: center; flex-shrink: 0;
  }
  .title-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .title-line h1 { margin: 0; font-size: 20px; font-weight: 800; letter-spacing: -0.02em; }
  .sub-meta {
    margin-top: 4px; font-size: 12.5px; color: var(--text-muted);
    display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center;
  }
  .uid-btn {
    font-family: var(--mono); font-size: 12px; color: var(--text-muted);
    background: none; border: none; padding: 0; cursor: pointer;
  }
  .uid-btn:hover { color: var(--text); text-decoration: underline; }

  .head-right { display: flex; align-items: center; gap: 14px; margin-left: auto; flex-shrink: 0; }
  .score-display { text-align: right; line-height: 1.1; white-space: nowrap; }
  .score-display strong { font-size: 28px; font-weight: 800; letter-spacing: -0.03em; }
  .score-display span { display: block; font-size: 11.5px; color: var(--text-dim); margin-top: 2px; }
  .head-actions { display: flex; align-items: center; gap: 6px; }

  .stat-strip {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 12px;
    margin-top: 18px;
    padding-top: 16px;
    border-top: 1px solid var(--border);
  }
  @media (max-width: 680px) {
    .stat-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
  }
  .stat-item-label { font-size: 12px; color: var(--text-dim); }
  .stat-item-val { font-size: 19px; font-weight: 760; margin-top: 2px; letter-spacing: -0.02em; }
  .stat-item-sub { font-size: 11.5px; color: var(--text-muted); }

  /* Section Headings */
  .sec-head {
    display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
    margin: 0 0 14px; flex-wrap: wrap;
  }
  .sec-head h2 { margin: 0; font-size: 14.5px; font-weight: 750; color: var(--text); letter-spacing: -0.01em; }
  .sec-head small { font-size: 12px; color: var(--text-dim); font-weight: 400; }

  /* Block 2: Summary & Pie Chart Split */
  .overview-split {
    display: grid;
    grid-template-columns: 1.25fr 1fr;
    gap: 28px;
    align-items: center;
  }
  @media (max-width: 720px) { .overview-split { grid-template-columns: 1fr; gap: 20px; } }
  .summary-text {
    font-size: 13.5px; color: var(--text); line-height: 1.7;
    margin: 0 0 14px; white-space: pre-wrap;
  }
  .tags-stack { display: flex; flex-direction: column; gap: 7px; }
  .tag-line {
    font-size: 12.5px; line-height: 1.5; padding: 7px 11px; border-radius: 8px;
    background: var(--surface-subtle);
  }
  .tag-line.bonus { border-left: 3px solid var(--green); }
  .tag-line.penalty { border-left: 3px solid var(--rose); }
  .tag-line b { margin-right: 6px; }
  .quiet-note { font-size: 12.5px; color: var(--text-dim); }

  .pie-card {
    display: flex; align-items: center; gap: 18px;
    background: var(--surface-subtle);
    padding: 16px 18px; border-radius: 12px;
  }
  @media (max-width: 440px) { .pie-card { flex-direction: column; } }
  .pie-svg-wrap { flex-shrink: 0; width: 132px; height: 132px; }
  .pie-legend { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
  .pie-leg-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    font-size: 12.5px;
  }
  .pie-leg-item.zero { opacity: 0.42; }
  .pie-dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block; margin-right: 6px; flex-shrink: 0; }
  .pie-leg-name { display: flex; align-items: center; color: var(--text-muted); white-space: nowrap; }
  .pie-leg-val { font-family: var(--mono); font-size: 12px; color: var(--text); white-space: nowrap; }
  .pie-leg-val span { color: var(--text-dim); }

  /* Block 3: Compact 5-Dimension Rows */
  .dim-table { display: flex; flex-direction: column; gap: 11px; }
  .dim-row {
    display: grid;
    grid-template-columns: 145px 135px 1fr;
    gap: 14px; align-items: center;
    font-size: 13px;
  }
  @media (max-width: 680px) {
    .dim-row { grid-template-columns: 1fr auto; gap: 6px 12px; }
    .dim-reason-cell { grid-column: 1 / -1; }
  }
  .dim-label { font-weight: 650; display: flex; align-items: center; gap: 6px; }
  .dim-weight { font-size: 11px; font-family: var(--mono); color: var(--text-dim); font-weight: 500; }
  .dim-meter { display: flex; align-items: center; gap: 9px; }
  .bar-track { flex: 1; height: 6px; border-radius: 999px; background: var(--surface-subtle); overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 999px; }
  .dim-score { font-family: var(--mono); font-size: 12.5px; font-weight: 700; width: 28px; text-align: right; }
  .dim-reason-cell { font-size: 12.5px; color: var(--text-muted); line-height: 1.45; }

  /* Block 4: Evidence Threads */
  .filter-bar { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }
  .chip {
    border: 1px solid var(--border); background: transparent; color: var(--text-muted);
    padding: 4px 11px; border-radius: 999px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .chip:hover { color: var(--text); border-color: var(--border-strong); }
  .chip.active { background: var(--text); color: var(--bg); border-color: transparent; }

  .case-stack { display: flex; flex-direction: column; gap: 14px; }
  .case-item {
    padding: 14px 16px; border-radius: 10px;
    background: var(--surface-subtle);
  }
  .case-top {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin-bottom: 10px; flex-wrap: wrap;
  }
  .case-top-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .case-title { font-weight: 700; font-size: 13.5px; }
  .case-time { font-size: 11.5px; color: var(--text-dim); font-family: var(--mono); }
  .case-link { font-size: 12px; font-weight: 600; }

  .dialogue { display: flex; flex-direction: column; gap: 7px; }
  .turn {
    font-size: 13px; padding: 7px 11px; border-radius: 8px;
    background: var(--surface); border-left: 2.5px solid var(--border-strong);
  }
  .turn.q { border-left-color: var(--sky); }
  .turn.a { border-left-color: var(--accent); }
  .turn.f { border-left-color: var(--green); }
  .turn-head {
    font-size: 11.5px; color: var(--text-dim); margin-bottom: 2px;
    display: flex; justify-content: space-between; gap: 8px;
  }
  .turn-who { font-weight: 650; color: var(--text-muted); }
  .turn.a .turn-who { color: var(--accent-text); }
  .turn-body { white-space: pre-wrap; word-break: break-word; }

  .ai-comment {
    margin-top: 9px; padding-top: 8px; border-top: 1px dashed var(--border);
    font-size: 12.5px; color: var(--text-muted);
  }
  .ai-comment b { color: var(--text); margin-right: 4px; }

  details.more-ctx { font-size: 12px; color: var(--text-dim); }
  details.more-ctx summary { cursor: pointer; user-select: none; padding: 2px 0; }

  /* Discord inline tokens */
  .dc-emoji {
    display: inline-block; padding: 0 4px; border-radius: 4px;
    font-size: 11px; font-family: var(--mono);
    background: var(--surface-subtle); color: var(--text-muted);
  }
  .dc-mention { color: var(--accent-text); font-weight: 600; }
  .dc-code {
    font-family: var(--mono); font-size: 12px; padding: 1px 5px; border-radius: 4px;
    background: var(--surface-subtle);
  }
  .dc-pre {
    margin: 5px 0; padding: 8px 10px; border-radius: 6px; overflow-x: auto;
    background: var(--bg); font-family: var(--mono); font-size: 12px; white-space: pre;
  }
  .attach-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 5px; }
  .attach-pill {
    font-size: 11px; font-family: var(--mono); color: var(--text-muted);
    background: var(--surface-subtle); padding: 1px 7px; border-radius: 5px;
  }

  /* Block 5: Collapsible Raw Samples Drawer */
  details.raw-drawer > summary {
    cursor: pointer; user-select: none; list-style: none;
    display: flex; align-items: center; justify-content: space-between;
    font-size: 13px; font-weight: 650; color: var(--text-muted);
  }
  details.raw-drawer > summary::-webkit-details-marker { display: none; }
  details.raw-drawer > summary:hover { color: var(--text); }
  .drawer-arrow { transition: transform .15s; display: inline-block; margin-right: 6px; }
  details.raw-drawer[open] .drawer-arrow { transform: rotate(90deg); }
  .drawer-body { margin-top: 14px; }

  .toolbar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
  .input, .select {
    background: var(--surface-subtle); border: 1px solid var(--border); color: var(--text);
    padding: 6px 10px; border-radius: 8px; font-size: 12.5px; outline: none;
  }
  .input { flex: 1; min-width: 180px; }
  .table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 10px; }
  table.msg-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.msg-table th, table.msg-table td {
    text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top;
  }
  table.msg-table th { color: var(--text-dim); font-weight: 650; font-size: 11.5px; background: var(--surface-subtle); white-space: nowrap; }
  table.msg-table tr:last-child td { border-bottom: none; }
  .pager {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin-top: 10px; font-size: 12px; color: var(--text-dim);
  }

  .tooltip {
    position: fixed; pointer-events: none; z-index: 999;
    background: #0b0d14; color: #f8fafc; border: 1px solid rgba(148,163,184,0.25);
    padding: 7px 10px; border-radius: 8px; font-size: 12px;
    box-shadow: 0 8px 20px rgba(0,0,0,0.4); display: none;
  }
  .toast {
    position: fixed; bottom: 20px; right: 20px; z-index: 1000;
    background: var(--text); color: var(--bg);
    padding: 8px 14px; border-radius: 8px; font-size: 12.5px; font-weight: 650;
    opacity: 0; transition: opacity .18s; pointer-events: none;
  }
  .toast.show { opacity: 1; }
  .empty { color: var(--text-dim); font-size: 12.5px; padding: 10px 0; }

  @media print {
    body { background: #fff; padding: 0; }
    .sheet { border: none; max-width: 100%; }
    .head-actions, .filter-bar, details.raw-drawer { display: none !important; }
  }
</style>
</head>
<body>
<main class="sheet" id="app">
  <!-- 1. Header + Single-Line Stat Strip -->
  <section class="block">
    <div class="head-top" id="hero"></div>
    <div class="stat-strip" id="stats"></div>
  </section>

  <!-- 2. Verdict Summary + Q&A Type Pie Chart -->
  <section class="block">
    <div class="overview-split">
      <div>
        <div class="sec-head">
          <h2>审核结论与加减分</h2>
          <small id="role-label"></small>
        </div>
        <p class="summary-text" id="eval-summary"></p>
        <div class="tags-stack" id="bp-stack"></div>
      </div>
      <div>
        <div class="sec-head">
          <h2>答疑 / 发言类型分布</h2>
          <small id="pie-total-label"></small>
        </div>
        <div class="pie-card">
          <div class="pie-svg-wrap" id="pie-chart"></div>
          <div class="pie-legend" id="pie-legend"></div>
        </div>
      </div>
    </div>
  </section>

  <!-- 3. Compact 5-Dimension Score List -->
  <section class="block">
    <div class="sec-head">
      <h2>五维评估明细</h2>
      <small id="formula-text"></small>
    </div>
    <div class="dim-table" id="dim-list"></div>
  </section>

  <!-- 4. Curated Context Evidence -->
  <section class="block">
    <div class="sec-head">
      <h2>精选上下文证据</h2>
      <small>原提问 → 申请者回复 → 后续反馈</small>
    </div>
    <div class="filter-bar" id="case-tabs"></div>
    <div class="case-stack" id="case-list"></div>
  </section>

  <!-- 5. Collapsed Raw Sample Drawer -->
  <section class="block">
    <details class="raw-drawer" id="raw-drawer">
      <summary>
        <span><span class="drawer-arrow">▸</span>查看抽样发言明细 <span id="drawer-count" style="color:var(--text-dim);font-weight:400"></span></span>
        <span style="font-size:12px;color:var(--text-dim);font-weight:400">支持搜索与分类过滤</span>
      </summary>
      <div class="drawer-body">
        <div class="toolbar">
          <input class="input" id="msg-search" placeholder="搜索消息内容..." />
          <select class="select" id="msg-cat">
            <option value="all">全部分类</option>
            <option value="substantive_qa">有效答疑</option>
            <option value="short_help">简短解答</option>
            <option value="asking_question">提问求助</option>
            <option value="banter_water">水群/短句</option>
            <option value="general_chat">普通聊天</option>
          </select>
        </div>
        <div class="table-wrap">
          <table class="msg-table">
            <thead>
              <tr><th>时间</th><th>频道</th><th>类型</th><th>内容</th><th>链接</th></tr>
            </thead>
            <tbody id="sample-tbody"></tbody>
          </table>
        </div>
        <div class="pager" id="sample-pager"></div>
      </div>
    </details>
  </section>
</main>

<div class="tooltip" id="tooltip"></div>
<div class="toast" id="toast">已复制</div>

<script id="report-data" type="application/json">__REPORT_JSON__</script>
<script>
(function() {
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  let DATA = {};
  try { DATA = JSON.parse(document.getElementById('report-data').textContent || '{}'); } catch (e) { console.error(e); }

  const tooltip = document.getElementById('tooltip');
  function showTip(evt, html) {
    tooltip.innerHTML = html;
    tooltip.style.display = 'block';
    tooltip.style.left = Math.min(window.innerWidth - 220, evt.clientX + 12) + 'px';
    tooltip.style.top = Math.min(window.innerHeight - 80, evt.clientY + 12) + 'px';
  }
  function hideTip() { tooltip.style.display = 'none'; }

  function toast(msg) {
    const t = document.getElementById('toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.remove('show'), 2000);
  }

  async function copyText(text, okMsg) {
    try { await navigator.clipboard.writeText(text); }
    catch {
      const ta = document.createElement('textarea');
      ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
    toast(okMsg);
  }

  function formatDiscordText(raw) {
    if (!raw) return '<span style="color:var(--text-dim)">(无文本 / 见附件)</span>';
    let s = esc(raw);
    s = s.replace(/```(?:[a-zA-Z0-9_-]+\n)?([\s\S]*?)```/g, (_, c) => `<pre class="dc-pre">${c.trim()}</pre>`);
    s = s.replace(/`([^`\n]{1,140})`/g, '<code class="dc-code">$1</code>');
    s = s.replace(/&lt;a?:([A-Za-z0-9_~]+):\d+&gt;/g, '<span class="dc-emoji">:$1:</span>');
    s = s.replace(/&lt;@!?(\d+)&gt;/g, (_, id) => `<span class="dc-mention">@${id.slice(-4)}</span>`);
    s = s.replace(/&lt;#(\d+)&gt;/g, (_, id) => `<span class="dc-mention">#${id.slice(-4)}</span>`);
    s = s.replace(/\*\*([^*\n]{1,120})\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(https?:\/\/[^\s<]+)/g, (u) => `<a href="${u}" target="_blank" rel="noopener">${u.length > 50 ? u.slice(0, 47) + '…' : u} ↗</a>`);
    return s;
  }

  function renderAttachments(atts) {
    if (!atts || !atts.length) return '';
    return `<div class="attach-row">${atts.map(a => `<span class="attach-pill">📎 ${esc(a.filename || '附件')}</span>`).join('')}</div>`;
  }

  const DIMS = [
    ['effective_qa', '有效答疑', 0.30, '30%'],
    ['technical_accuracy', '技术准确性', 0.25, '25%'],
    ['problem_closure', '解决问题闭环', 0.20, '20%'],
    ['attitude_patience', '态度耐心', 0.15, '15%'],
    ['water_ratio_control', '水群比例控制', 0.10, '10%'],
  ];

  const CAT_META = {
    substantive_qa: { label: '有效答疑', color: '#6366f1', badge: 'badge-accent' },
    short_help:     { label: '简短解答', color: '#38bdf8', badge: 'badge-accent' },
    asking_question:{ label: '提问求助', color: '#a78bfa', badge: 'badge-muted' },
    banter_water:   { label: '水群 / 短句', color: '#f59e0b', badge: 'badge-amber' },
    general_chat:   { label: '普通闲聊', color: '#64748b', badge: 'badge-muted' },
  };

  function scoreColor(v) {
    if (v >= 80) return 'var(--green)';
    if (v >= 65) return 'var(--amber)';
    return 'var(--rose)';
  }

  function verdictBadge(v) {
    const s = String(v || '待观察');
    if (s.includes('通过') && !s.includes('不')) return `<span class="badge badge-green">✓ ${esc(s)}</span>`;
    if (s.includes('不建议') || s.includes('拒绝') || s.includes('不通过')) return `<span class="badge badge-rose">✕ ${esc(s)}</span>`;
    return `<span class="badge badge-amber">• ${esc(s)}</span>`;
  }

  // True SVG Pie Chart generator (handles 100% single-slice edge case cleanly)
  function buildPieSvg(slices, total) {
    const cx = 66, cy = 66, r = 60;
    const nonZero = slices.filter(s => s.val > 0);
    if (!total || !nonZero.length) {
      return `<svg viewBox="0 0 132 132"><circle cx="${cx}" cy="${cy}" r="${r}" fill="var(--border)"/></svg>`;
    }
    if (nonZero.length === 1) {
      const only = nonZero[0];
      const tip = `<b>${only.label}</b>：${only.val} 条 (100%)`;
      return `<svg viewBox="0 0 132 132"><circle class="pie-hit" data-tip="${esc(tip)}" cx="${cx}" cy="${cy}" r="${r}" fill="${only.color}"/></svg>`;
    }
    let angle = -Math.PI / 2;
    const paths = nonZero.map(s => {
      const frac = s.val / total;
      const sweep = frac * Math.PI * 2;
      const x1 = cx + r * Math.cos(angle);
      const y1 = cy + r * Math.sin(angle);
      const endAngle = angle + sweep;
      const x2 = cx + r * Math.cos(endAngle);
      const y2 = cy + r * Math.sin(endAngle);
      const largeArc = sweep > Math.PI ? 1 : 0;
      angle = endAngle;
      const pct = (frac * 100).toFixed(1);
      const tip = `<b>${s.label}</b><br>${s.val} 条 (${pct}%)`;
      const d = `M ${cx} ${cy} L ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${x2.toFixed(2)} ${y2.toFixed(2)} Z`;
      return `<path class="pie-hit" data-tip="${esc(tip)}" d="${d}" fill="${s.color}" stroke="var(--surface-subtle)" stroke-width="1.5" style="cursor:pointer"/>`;
    }).join('');
    return `<svg viewBox="0 0 132 132" width="132" height="132">${paths}</svg>`;
  }

  function render(data) {
    const app = data.applicant || {};
    const ov = (data.metrics || {}).overview || {};
    const ev = data.evaluation || {};
    const name = app.display_name || app.username || app.user_id || '未知用户';
    const overall = Number(ev.overall_score ?? 0);
    const sColor = scoreColor(overall);

    document.title = `答疑审核报告 · ${name}`;

    // 1. Header
    const dateRange = (ov.first_message_local && ov.last_message_local)
      ? `${ov.first_message_local.slice(0, 10)} ~ ${ov.last_message_local.slice(0, 10)}`
      : '-';
    document.getElementById('hero').innerHTML = `
      <div class="identity">
        <div class="avatar">${esc(name.slice(0, 2).toUpperCase())}</div>
        <div>
          <div class="title-line">
            <h1>${esc(name)}</h1>
            ${verdictBadge(ev.verdict)}
          </div>
          <div class="sub-meta">
            <button class="uid-btn" id="copy-uid" title="点击复制 UID">UID ${esc(app.user_id || '-')}</button>
            ${app.username ? `<span>· @${esc(app.username)}</span>` : ''}
            <span>· 区间 ${esc(dateRange)}</span>
          </div>
        </div>
      </div>
      <div class="head-right">
        <div class="score-display">
          <strong style="color:${sColor}">${isNaN(overall) ? '-' : overall.toFixed(overall % 1 ? 1 : 0)}</strong>
          <span>综合评分 / 100</span>
        </div>
        <div class="head-actions">
          <button class="btn btn-primary" id="btn-copy">复制评语</button>
          <button class="btn btn-icon" id="btn-theme" title="切换暗色 / 亮色主题">🌓</button>
        </div>
      </div>
    `;
    document.getElementById('copy-uid').onclick = () => copyText(String(app.user_id || ''), `已复制 UID: ${app.user_id}`);
    document.getElementById('btn-copy').onclick = () => copyText(data.discord_markdown || '', '已复制 Discord 审核评语');
    document.getElementById('btn-theme').onclick = () => {
      const cur = document.documentElement.getAttribute('data-theme');
      document.documentElement.setAttribute('data-theme', cur === 'dark' ? 'light' : 'dark');
    };

    // Inline Stat Strip
    const waterPct = ov.water_ratio_pct ?? 0;
    const waterCol = waterPct <= 25 ? 'var(--green)' : (waterPct <= 45 ? 'var(--amber)' : 'var(--rose)');
    document.getElementById('stats').innerHTML = [
      { l: '总抓取发言', v: ov.total_messages ?? 0, s: `回复率 ${ov.reply_rate_pct ?? 0}%` },
      { l: '有效答疑', v: ov.effective_qa_count ?? 0, s: `占比 ${ov.effective_qa_rate_pct ?? 0}%`, c: 'var(--accent-text)' },
      { l: '水群比例', v: `${waterPct}%`, s: `水群 ${ov.banter_water_count ?? 0} 条`, c: waterCol },
      { l: '独立帮助人数', v: ov.unique_helpees ?? 0, s: `均长 ${ov.avg_qa_clean_len ?? 0} 字` },
      { l: '活跃天数', v: `${ov.active_days ?? 0} 天`, s: `跨度 ${ov.active_span_days ?? 0} 天` },
    ].map(x => `
      <div>
        <div class="stat-item-label">${esc(x.l)}</div>
        <div class="stat-item-val" style="${x.c ? 'color:' + x.c : ''}">${esc(x.v)}</div>
        <div class="stat-item-sub">${esc(x.s)}</div>
      </div>
    `).join('');

    // 2. Summary + Bonus/Penalty + Pie Chart
    document.getElementById('role-label').textContent = ev.role_target || '类脑答疑身份组';
    document.getElementById('eval-summary').textContent = ev.summary || '（暂无文字总评）';

    const bonuses = ev.bonuses || [];
    const penalties = ev.penalties || [];
    const bpHtml = [];
    bonuses.forEach(b => {
      if (typeof b === 'string') bpHtml.push(`<div class="tag-line bonus"><b style="color:var(--green)">+ 加分</b>${esc(b)}</div>`);
      else bpHtml.push(`<div class="tag-line bonus"><b style="color:var(--green)">+${b.points ?? ''} ${esc(b.label || '加分')}</b>${esc(b.detail || '')}</div>`);
    });
    penalties.forEach(p => {
      if (typeof p === 'string') bpHtml.push(`<div class="tag-line penalty"><b style="color:var(--rose)">- 扣分</b>${esc(p)}</div>`);
      else bpHtml.push(`<div class="tag-line penalty"><b style="color:var(--rose)">${p.points ?? ''} ${esc(p.label || '扣分')}</b>${esc(p.detail || '')}</div>`);
    });
    if (!bpHtml.length) bpHtml.push('<div class="quiet-note">✓ 未发现额外加减分或明显扣分雷区</div>');
    document.getElementById('bp-stack').innerHTML = bpHtml.join('');

    // Q&A Type Pie Chart (prefers AI semantic classification distribution if present!)
    const rawPie = Array.isArray(data.pie_distribution) && data.pie_distribution.length
      ? data.pie_distribution.map(s => ({
          key: s.code || s.label,
          label: s.label,
          val: Number(s.val ?? s.count ?? 0),
          color: s.color || '#6366f1',
          kind: s.kind || 'effective_qa',
        }))
      : [
          { key: 'substantive_qa', label: '有效答疑', val: ov.substantive_qa_count || 0, color: CAT_META.substantive_qa.color },
          { key: 'short_help',     label: '简短解答', val: ov.short_help_count || 0,     color: CAT_META.short_help.color },
          { key: 'asking_question',label: '提问求助', val: ov.asking_question_count || 0,color: CAT_META.asking_question.color },
          { key: 'banter_water',   label: '水群 / 短句', val: ov.banter_water_count || 0,color: CAT_META.banter_water.color },
          { key: 'general_chat',   label: '普通闲聊', val: ov.general_chat_count || 0,   color: CAT_META.general_chat.color },
        ];
    // Keep legend clean: show non-zero slices first; only show zero slices if total categories <= 6
    const pieSlices = rawPie.length > 6 ? rawPie.filter(s => s.val > 0) : rawPie;
    const pieTotal = rawPie.reduce((a, b) => a + b.val, 0);
    const srcLabel = data.classification_source || '分类统计';
    document.getElementById('pie-total-label').textContent = `${srcLabel}`;
    document.getElementById('pie-chart').innerHTML = buildPieSvg(rawPie, pieTotal);
    document.getElementById('pie-legend').innerHTML = pieSlices.map(s => {
      const pct = pieTotal ? (s.val / pieTotal * 100).toFixed(1) : '0.0';
      return `<div class="pie-leg-item ${s.val === 0 ? 'zero' : ''}">
        <span class="pie-leg-name"><i class="pie-dot" style="background:${s.color}"></i>${esc(s.label)}</span>
        <span class="pie-leg-val">${s.val} <span>(${pct}%)</span></span>
      </div>`;
    }).join('');

    document.querySelectorAll('.pie-hit').forEach(el => {
      el.addEventListener('mousemove', e => showTip(e, el.getAttribute('data-tip')));
      el.addEventListener('mouseleave', hideTip);
    });

    // 3. Compact 5-Dimension Score List
    const dims = ev.dimensions || {};
    const dimRows = DIMS.map(([k, label, w, wStr]) => ({
      label, w, wStr,
      score: Math.max(0, Math.min(100, Number((dims[k] || {}).score ?? 0))),
      reason: (dims[k] || {}).reason || '-',
    }));
    const baseScore = dimRows.reduce((a, d) => a + d.score * d.w, 0);
    const bPts = bonuses.reduce((a, b) => a + (typeof b === 'object' && b.points != null ? Number(b.points) : 0), 0);
    const pPts = penalties.reduce((a, p) => a + (typeof p === 'object' && p.points != null ? Number(p.points) : 0), 0);
    document.getElementById('formula-text').textContent =
      `加权基础 ${baseScore.toFixed(1)} ${bPts ? `+ 加分 ${bPts} ` : ''}${pPts ? `扣分 ${pPts} ` : ''}→ 综合 ${overall.toFixed(overall % 1 ? 1 : 0)}`;

    document.getElementById('dim-list').innerHTML = dimRows.map(d => {
      const col = scoreColor(d.score);
      return `<div class="dim-row">
        <div class="dim-label"><span>${esc(d.label)}</span><span class="dim-weight">${d.wStr}</span></div>
        <div class="dim-meter">
          <div class="bar-track"><div class="bar-fill" style="width:${d.score}%;background:${col}"></div></div>
          <span class="dim-score" style="color:${col}">${d.score}</span>
        </div>
        <div class="dim-reason-cell">${esc(d.reason)}</div>
      </div>`;
    }).join('');

    // 4. Evidence Cases (only show filter bar if multiple types exist)
    const cases = data.evidence_cases || [];
    const typeLabel = {
      high_quality: ['优质答疑', 'badge-green'],
      closure: ['闭环排错', 'badge-accent'],
      risk: ['风险核查', 'badge-rose'],
      blind_sample: ['随机盲抽', 'badge-muted'],
    };
    const presentTypes = Array.from(new Set(cases.map(c => (c.case_type || '').toLowerCase()).filter(Boolean)));
    let activeTab = 'all';

    function renderCases() {
      const tabsEl = document.getElementById('case-tabs');
      if (presentTypes.length <= 1) {
        tabsEl.style.display = 'none';
      } else {
        tabsEl.style.display = 'flex';
        const defs = [['all', `全部 (${cases.length})`], ...presentTypes.map(t => [
          t, `${(typeLabel[t] || [t])[0]} (${cases.filter(c => (c.case_type || '').toLowerCase() === t).length})`
        ])];
        tabsEl.innerHTML = defs.map(([k, lbl]) =>
          `<button class="chip ${activeTab === k ? 'active' : ''}" data-tab="${k}">${esc(lbl)}</button>`
        ).join('');
        tabsEl.querySelectorAll('.chip').forEach(b => {
          b.onclick = () => { activeTab = b.getAttribute('data-tab'); renderCases(); };
        });
      }

      const list = activeTab === 'all' ? cases : cases.filter(c => (c.case_type || '').toLowerCase() === activeTab);
      if (!list.length) {
        document.getElementById('case-list').innerHTML = '<div class="empty">暂无精选上下文证据</div>';
        return;
      }
      document.getElementById('case-list').innerHTML = list.map(c => {
        const [bl, bc] = typeLabel[(c.case_type || '').toLowerCase()] || [c.case_type || '案例', 'badge-accent'];
        const q = c.question_message;
        const ans = c.applicant_message || {};
        const befores = c.before_messages || [];
        const followups = (c.followup_messages || []).slice(0, 3);
        return `<article class="case-item">
          <div class="case-top">
            <div class="case-top-left">
              <span class="badge ${bc}">${esc(bl)}</span>
              <span class="case-title">${esc(c.title || '答疑对话记录')}</span>
              <span class="case-time">${esc(ans.channel_name || '')} · ${esc((ans.local_time || '').slice(0, 16))}</span>
            </div>
            ${c.jump_url ? `<a class="case-link" href="${esc(c.jump_url)}" target="_blank" rel="noopener">原消息 ↗</a>` : ''}
          </div>
          <div class="dialogue">
            ${q ? `<div class="turn q">
              <div class="turn-head"><span class="turn-who">提问 · ${esc(q.author_name || q.author_id)}</span><span>${esc((q.local_time || '').slice(11, 16))}</span></div>
              <div class="turn-body">${formatDiscordText(q.content)}</div>
              ${renderAttachments(q.attachments)}
            </div>` : ''}
            ${befores.length ? `<details class="more-ctx"><summary>查看前文 (${befores.length} 条)</summary>
              ${befores.map(m => `<div class="turn" style="margin-top:5px">
                <div class="turn-head"><span class="turn-who">${esc(m.author_name || m.author_id)}</span><span>${esc((m.local_time || '').slice(11, 16))}</span></div>
                <div class="turn-body">${formatDiscordText(m.content)}</div>
              </div>`).join('')}
            </details>` : ''}
            <div class="turn a">
              <div class="turn-head"><span class="turn-who">回答 · ${esc(name)}</span><span>${esc((ans.local_time || '').slice(11, 16))}</span></div>
              <div class="turn-body">${formatDiscordText(ans.content)}</div>
              ${renderAttachments(ans.attachments)}
            </div>
            ${followups.map(m => `<div class="turn f">
              <div class="turn-head"><span class="turn-who">后续 · ${esc(m.author_name || m.author_id)}</span><span>${esc((m.local_time || '').slice(11, 16))}</span></div>
              <div class="turn-body">${formatDiscordText(m.content)}</div>
              ${renderAttachments(m.attachments)}
            </div>`).join('')}
          </div>
          ${c.ai_note ? `<div class="ai-comment"><b>点评：</b>${esc(c.ai_note)}</div>` : ''}
        </article>`;
      }).join('');
    }
    renderCases();

    // 5. Collapsed Raw Samples Drawer (dynamically adapts to AI or heuristic categories)
    const samples = data.sample_messages || [];
    document.getElementById('drawer-count').textContent = `(${samples.length} 条)`;
    const searchEl = document.getElementById('msg-search');
    const catEl = document.getElementById('msg-cat');

    // Rebuild category dropdown dynamically from present categories
    const seenCats = new Map();
    samples.forEach(m => {
      const code = m.category || 'other';
      const lbl = m.category_label || (CAT_META[code] ? CAT_META[code].label : code);
      if (!seenCats.has(code)) seenCats.set(code, lbl);
    });
    catEl.innerHTML = `<option value="all">全部分类 (${samples.length})</option>` +
      Array.from(seenCats.entries()).map(([code, lbl]) => `<option value="${esc(code)}">${esc(lbl)}</option>`).join('');

    let page = 1;
    const pageSize = 20;

    function renderSamples() {
      const q = (searchEl.value || '').trim().toLowerCase();
      const cat = catEl.value;
      const rows = samples.filter(m => {
        if (cat !== 'all' && m.category !== cat) return false;
        if (q && !(m.content || '').toLowerCase().includes(q)) return false;
        return true;
      });
      const totalPages = Math.max(1, Math.ceil(rows.length / pageSize));
      if (page > totalPages) page = totalPages;
      const slice = rows.slice((page - 1) * pageSize, page * pageSize);

      document.getElementById('sample-tbody').innerHTML = slice.length
        ? slice.map(m => {
            const fallback = CAT_META[m.category] || { label: m.category || '-', badge: 'badge-muted', color: '#64748b' };
            const lbl = m.category_label || fallback.label;
            const dotCol = m.category_color || fallback.color || '#6366f1';
            return `<tr>
              <td style="white-space:nowrap;font-family:var(--mono);font-size:11.5px;color:var(--text-dim)">${esc((m.local_time || '').slice(5, 16))}</td>
              <td style="white-space:nowrap;color:var(--text-muted)">${esc(m.channel_name || '')}</td>
              <td style="white-space:nowrap"><span class="badge badge-muted"><i class="pie-dot" style="background:${esc(dotCol)};width:7px;height:7px"></i>${esc(lbl)}</span></td>
              <td style="word-break:break-word">${formatDiscordText(m.content)}${renderAttachments(m.attachments)}${m.ai_note ? `<div style="font-size:11.5px;color:var(--accent-text);margin-top:3px">★ ${esc(m.ai_note)}</div>` : ''}</td>
              <td style="white-space:nowrap">${m.jump_url ? `<a href="${esc(m.jump_url)}" target="_blank" rel="noopener">查看 ↗</a>` : '-'}</td>
            </tr>`;
          }).join('')
        : '<tr><td colspan="5" class="empty">无匹配记录</td></tr>';

      document.getElementById('sample-pager').innerHTML = rows.length > pageSize ? `
        <span>共 ${rows.length} 条 · 第 ${page}/${totalPages} 页</span>
        <div style="display:flex;gap:6px">
          <button class="btn" style="padding:3px 9px;font-size:12px" id="pg-prev" ${page <= 1 ? 'disabled' : ''}>上一页</button>
          <button class="btn" style="padding:3px 9px;font-size:12px" id="pg-next" ${page >= totalPages ? 'disabled' : ''}>下一页</button>
        </div>
      ` : `<span>共 ${rows.length} 条</span><span></span>`;
      const prev = document.getElementById('pg-prev');
      const next = document.getElementById('pg-next');
      if (prev) prev.onclick = () => { if (page > 1) { page--; renderSamples(); } };
      if (next) next.onclick = () => { if (page < totalPages) { page++; renderSamples(); } };
    }
    searchEl.oninput = () => { page = 1; renderSamples(); };
    catEl.onchange = () => { page = 1; renderSamples(); };
    renderSamples();
  }

  render(DATA);
})();
</script>
</body>
</html>
"""


def render_report_html(payload: dict[str, Any]) -> str:
    safe_json = _safe_json_for_script(payload)
    return HTML_TEMPLATE.replace("__REPORT_JSON__", safe_json)


def write_visual_report(
    payload: dict[str, Any],
    settings: Settings,
    *,
    filename: str | None = None,
) -> Path:
    tz = tz_from_offset(settings.timezone_offset)
    now_str = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    payload.setdefault("generated_at", f"{now_str} (UTC+{settings.timezone_offset})")
    payload["discord_markdown"] = build_discord_markdown_summary(payload)

    user_id = str((payload.get("applicant") or {}).get("user_id") or "unknown")
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    if filename:
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", filename)
        if not safe_name.endswith(".html"):
            safe_name += ".html"
    else:
        safe_name = f"audit_{user_id}_{ts_slug}.html"

    out_path = settings.reports_dir / safe_name
    out_path.write_text(render_report_html(payload), encoding="utf-8")
    return out_path
