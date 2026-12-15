from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from .analyzer import URL_RE, effective_char_len
from .config import Settings
from .snowflake import format_local_ts

DEFAULT_TRUNK_QA_CATEGORIES: list[dict[str, str]] = [
    {
        "code": "api",
        "label": "API与反代渠道",
        "kind": "effective_qa",
        "color": "#6366f1",
        "description": "API密钥、反代/反重力、模型渠道差异、429/403报错、节点与网络限速排查",
    },
    {
        "code": "deploy",
        "label": "酒馆部署与插件",
        "kind": "effective_qa",
        "color": "#38bdf8",
        "description": "SillyTavern安装更新回退、Termux/Docker/云端部署、扩展插件、前端闪退白屏排查",
    },
    {
        "code": "preset",
        "label": "预设/正则/世界书",
        "kind": "effective_qa",
        "color": "#10b981",
        "description": "预设调教、破甲防截断、正则脚本、世界书触发、上下文与记忆总结配置",
    },
    {
        "code": "basic",
        "label": "角色卡与基础指引",
        "kind": "effective_qa",
        "color": "#8b5cf6",
        "description": "角色卡导入导出、基础界面开关设置、萌新入门操作指引及其他常规技术答疑",
    },
]

FIXED_BASE_CATEGORIES: list[dict[str, str]] = [
    {
        "code": "ask",
        "label": "自身提问求助",
        "kind": "question",
        "color": "#94a3b8",
        "description": "申请者自己在向他人提问或求助，不计入答疑产出",
    },
    {
        "code": "invalid",
        "label": "敷衍 / 无效回复",
        "kind": "invalid",
        "color": "#f43f5e",
        "description": "纯甩“看置顶”无具体指引、答非所问、明显未核验盲贴AI套话、嘲讽怼人",
    },
    {
        "code": "water",
        "label": "水群 / 闲聊玩梗",
        "kind": "water",
        "color": "#f59e0b",
        "description": "无技术答疑实质的闲聊、玩梗、表情包、单字附和或日常寒暄",
    },
]

EXTRA_PALETTE = ["#06b6d4", "#ec4899", "#84cc16", "#f97316", "#14b8a6"]


def build_classification_schema(
    extra_categories: list[dict[str, Any]] | None = None,
    custom_qa_categories: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Build locked category schema: Trunk/Custom QA categories + AI Extra Specialty + Fixed Base."""
    trunk = (
        custom_qa_categories
        if custom_qa_categories
        else [dict(c) for c in DEFAULT_TRUNK_QA_CATEGORIES]
    )
    fixed_codes = {c["code"] for c in FIXED_BASE_CATEGORIES}
    seen_codes: set[str] = set()
    schema: list[dict[str, str]] = []

    for idx, item in enumerate(trunk):
        code = re.sub(r"[^a-zA-Z0-9_]", "", str(item.get("code", "")).lower())
        if not code or code in fixed_codes or code in seen_codes:
            continue
        seen_codes.add(code)
        schema.append(
            {
                "code": code,
                "label": str(item.get("label") or code).strip(),
                "kind": str(item.get("kind") or "effective_qa").strip(),
                "color": str(
                    item.get("color") or EXTRA_PALETTE[idx % len(EXTRA_PALETTE)]
                ).strip(),
                "description": str(item.get("description") or "有效技术答疑").strip(),
            }
        )

    for idx, item in enumerate(extra_categories or []):
        code = re.sub(r"[^a-zA-Z0-9_]", "", str(item.get("code", "")).lower())
        if not code or code in fixed_codes or code in seen_codes:
            continue
        seen_codes.add(code)
        schema.append(
            {
                "code": code,
                "label": str(item.get("label") or code).strip(),
                "kind": str(item.get("kind") or "effective_qa").strip(),
                "color": str(
                    item.get("color") or EXTRA_PALETTE[idx % len(EXTRA_PALETTE)]
                ).strip(),
                "description": str(item.get("description") or "个人专长技术答疑").strip(),
            }
        )

    for base in FIXED_BASE_CATEGORIES:
        schema.append(dict(base))

    return schema


def is_pure_zero_text_emoji(msg: dict[str, Any]) -> bool:
    """True ONLY when message has zero CJK/alphanumeric text, zero links, zero attachments, and zero embeds."""
    content = msg.get("content") or ""
    if effective_char_len(content) > 0:
        return False
    if URL_RE.search(content):
        return False
    if msg.get("attachments"):
        return False
    if int(msg.get("embeds_count", 0) or 0) > 0:
        return False
    return True


def format_compact_batch_lines(
    messages: list[dict[str, Any]],
    seq_start: int,
    settings: Settings,
    max_chars_per_line: int = 240,
) -> list[dict[str, Any]]:
    """Format a slice of messages into compact single-line entries with short #seq numbers."""
    entries: list[dict[str, Any]] = []
    for offset, m in enumerate(messages):
        seq = seq_start + offset
        ts = format_local_ts(m.get("timestamp", ""), settings.timezone_offset)
        short_ts = ts[5:16] if len(ts) >= 16 else ts
        ch_short = settings.channel_name(str(m.get("channel_id", "")))

        is_reply = int(m.get("msg_type", 0) or 0) == 19 or bool(m.get("reply_to_message_id"))
        mentions = m.get("mentions") or []
        target_name = ""
        if mentions:
            u0 = mentions[0]
            target_name = u0.get("global_name") or u0.get("username") or str(u0.get("id", ""))[-4:]
        if is_reply:
            rel_tag = f"↩回复@{target_name[:10]}" if target_name else "↩回复"
        elif target_name:
            rel_tag = f"@{target_name[:10]}"
        else:
            rel_tag = "💬发言"

        atts = m.get("attachments") or []
        att_tag = f" | 📎{len(atts)}附件" if atts else ""

        raw_text = (m.get("content") or "").strip()
        one_line = re.sub(r"\s*\n+\s*", " ⏎ ", raw_text)
        one_line = re.sub(r"\s{2,}", " ", one_line)
        if len(one_line) > max_chars_per_line:
            one_line = f"{one_line[:max_chars_per_line]}…(共{len(raw_text)}字)"
        if not one_line:
            one_line = "(无文字，仅附件/表情)"

        line = f"#{seq} [{short_ts} | {ch_short} | {rel_tag}{att_tag}] {one_line}"
        entries.append(
            {
                "seq": seq,
                "message_id": str(m["id"]),
                "line": line,
            }
        )
    return entries


_TOKEN_RE = re.compile(
    r"^#?(\d+)(?:\s*[-~]\s*#?(\d+))?\s*[:=]\s*([A-Za-z0-9_]+)(?:[*!|](.+))?$"
)


def parse_compact_labels(
    labels: str | dict[str, Any],
    valid_codes: set[str],
) -> tuple[dict[int, tuple[str, str | None]], list[str]]:
    """Parse AI batch output into {seq_int: (category_code, optional_note)} + error list.

    Supports:
      - Compact string: "1:api, 2:deploy, 3-6:water, 7:preset*高光, 8:invalid!甩置顶"
      - Dict mapping: {"1": "api", "3-5": "water", "8": "invalid!甩置顶"}
    """
    parsed: dict[int, tuple[str, str | None]] = {}
    errors: list[str] = []

    tokens: list[str] = []
    if isinstance(labels, dict):
        for k, v in labels.items():
            tokens.append(f"{str(k).strip()}:{str(v).strip()}")
    elif isinstance(labels, str):
        # Split on commas, semicolons, or newlines; also split space-separated pairs if no notes with spaces
        raw_parts = re.split(r"[,;\n\r]+", labels.strip())
        for part in raw_parts:
            p = part.strip()
            if not p:
                continue
            # If someone space-separated multiple items like "1:api 2:water 3:ask"
            sub_parts = re.split(r"\s+(?=#?\d+(?:\s*[-~]\s*#?\d+)?\s*[:=])", p)
            for sp in sub_parts:
                if sp.strip():
                    tokens.append(sp.strip())
    else:
        errors.append("labels 必须是紧凑字符串（如 '1:api, 2:water'）或字典。")
        return parsed, errors

    for tok in tokens:
        m = _TOKEN_RE.match(tok)
        if not m:
            errors.append(f"无法解析条目 '{tok}'（格式示例: '12:api' 或 '15-18:water'）")
            continue
        start_i = int(m.group(1))
        end_i = int(m.group(2)) if m.group(2) else start_i
        code = m.group(3).lower()
        note = m.group(4).strip() if m.group(4) else None

        if code not in valid_codes:
            errors.append(f"序号 {start_i} 使用了未知分类码 '{code}'（合法码: {sorted(valid_codes)}）")
            continue
        if end_i < start_i or (end_i - start_i) > 300:
            errors.append(f"序号区间 {start_i}-{end_i} 不合法")
            continue

        for seq in range(start_i, end_i + 1):
            parsed[seq] = (code, note)

    return parsed, errors


def summarize_ai_classification(
    messages: list[dict[str, Any]],
    schema: list[dict[str, Any]],
    labels_map: dict[str, dict[str, Any]],
    settings: Settings,
) -> dict[str, Any]:
    """Deterministically tally AI labels across messages in Python (zero LLM counting error)."""
    total = len(messages)
    schema_by_code = {c["code"]: c for c in schema}
    counts: Counter[str] = Counter()
    unlabeled_ids: list[str] = []
    auto_emoji_cnt = 0
    ai_cnt = 0
    invalid_items: list[dict[str, Any]] = []
    notable_items: list[dict[str, Any]] = []
    prev_note_key: tuple[str, str] | None = None

    for m in messages:
        mid = str(m["id"])
        lbl = labels_map.get(mid)
        if not lbl or lbl["code"] not in schema_by_code:
            unlabeled_ids.append(mid)
            continue
        code = lbl["code"]
        counts[code] += 1
        if lbl.get("is_auto_emoji"):
            auto_emoji_cnt += 1
        else:
            ai_cnt += 1

        cat_meta = schema_by_code[code]
        note_str = (lbl.get("note") or "").strip() or None
        if cat_meta.get("kind") == "invalid":
            invalid_items.append(
                {
                    "message_id": mid,
                    "category_code": code,
                    "category_label": cat_meta["label"],
                    "note": note_str,
                    "local_time": format_local_ts(
                        m.get("timestamp", ""), settings.timezone_offset
                    ),
                    "content_snippet": (m.get("content") or "")[:140],
                }
            )
            prev_note_key = None
        elif note_str:
            cur_key = (code, note_str)
            if cur_key != prev_note_key:
                notable_items.append(
                    {
                        "message_id": mid,
                        "category_code": code,
                        "category_label": cat_meta["label"],
                        "note": note_str,
                        "local_time": format_local_ts(
                            m.get("timestamp", ""), settings.timezone_offset
                        ),
                        "content_snippet": (m.get("content") or "")[:140],
                    }
                )
            prev_note_key = cur_key
        else:
            prev_note_key = None

    labeled_total = total - len(unlabeled_ids)
    denom = max(1, labeled_total)

    effective_cnt = 0
    water_cnt = 0
    question_cnt = 0
    invalid_cnt = 0

    pie_slices: list[dict[str, Any]] = []
    for cat in schema:
        code = cat["code"]
        cnt = counts[code]
        kind = cat.get("kind", "effective_qa")
        if kind == "effective_qa":
            effective_cnt += cnt
        elif kind == "water":
            water_cnt += cnt
        elif kind == "question":
            question_cnt += cnt
        elif kind == "invalid":
            invalid_cnt += cnt

        pie_slices.append(
            {
                "code": code,
                "label": cat["label"],
                "kind": kind,
                "color": cat["color"],
                "val": cnt,
                "pct": round(cnt / denom * 100, 1) if labeled_total > 0 else 0.0,
            }
        )

    # Order pie slices cleanly: effective_qa (by count desc) -> question -> invalid -> water
    kind_order = {"effective_qa": 0, "question": 1, "invalid": 2, "water": 3}
    pie_slices.sort(key=lambda s: (kind_order.get(s["kind"], 9), -s["val"]))

    return {
        "total_in_scope": total,
        "labeled_count": labeled_total,
        "unlabeled_count": len(unlabeled_ids),
        "coverage_pct": round(labeled_total / max(1, total) * 100, 1),
        "ai_labeled_count": ai_cnt,
        "auto_emoji_water_count": auto_emoji_cnt,
        "effective_qa_count": effective_cnt,
        "effective_qa_rate_pct": round(effective_cnt / denom * 100, 1) if labeled_total else 0.0,
        "water_count": water_cnt,
        "water_ratio_pct": round(water_cnt / denom * 100, 1) if labeled_total else 0.0,
        "question_count": question_cnt,
        "invalid_count": invalid_cnt,
        "pie_distribution": pie_slices,
        "notable_or_invalid_messages": (invalid_items + notable_items)[:60],
        "batches_recommended_200": int(math.ceil(len(unlabeled_ids) / 200.0)),
    }
