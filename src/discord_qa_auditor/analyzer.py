from __future__ import annotations

import math
import random
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import median
from typing import Any

from .config import Settings
from .snowflake import format_local_ts, parse_timestamp_iso

# Curated keywords for 类脑 Odyssey / SillyTavern / AI RP Q&A channels
DOMAIN_KEYWORDS: list[str] = [
    "酒馆", "sillytavern", "反代", "反重力", "api", "密钥", "key", "预设",
    "世界书", "正则", "插件", "扩展", "报错", "429", "403", "404", "500",
    "502", "503", "504", "限速", "额度", "端口", "代理", "节点", "梯子",
    "cloudflare", "github", "termux", "docker", "node", "npm", "git",
    "更新", "回退", "版本", "角色卡", "破甲", "越狱", "截断", "流式",
    "上下文", "token", "gemini", "claude", "gpt", "deepseek", "grok",
    "openai", "vertex", "aistudio", "openrouter", "newapi", "oneapi",
    "酒馆助手", "前端", "美化", "css", "html", "json", "导入", "导出",
    "勾选", "重装", "缓存", "日志", "控制台", "f12", "教程", "置顶",
    "文档", "配置", "部署", "脚本", "安卓", "ios", "本地", "云端",
    "渠道", "中转", "公益", "模型", "渠道", "cookie", "ip", "白名单",
    "并发", "延迟", "超时", "空白", "闪退", "卡死", "乱码", "防截断",
    "记忆", "总结", "向量", "rag", "tts", "生图", "comfyui", "酒馆插件",
]

INSTRUCTION_MARKERS = (
    "因为", "是因为", "原因", "区别", "意思", "建议", "试试", "可以",
    "需要", "步骤", "方法", "改一下", "改成", "换个", "换成", "打开",
    "关掉", "关闭", "开启", "勾选", "取消勾选", "重启", "刷新", "检查",
    "排查", "正常现象", "说明", "代表", "解决", "参考", "设置", "配置",
    "把", "先", "然后", "接着", "直接", "点击", "点", "输入", "填",
    "安装", "卸载", "更新", "回退", "清理", "清空", "删掉", "删除",
)

ASKING_MARKERS = (
    "请问", "求问", "求助", "大佬们", "有没有大佬", "哪位大佬", "求大佬",
    "谁知道", "怎么办", "怎么弄", "怎么解决", "咋办", "咋弄", "为啥会",
    "为什么会", "帮我看看", "求助一下", "同问", "蹲一个", "有办法吗",
    "救救", "救命", "问一下", "问下", "请教",
)

PURE_BANTER_EXACT = {
    "哈哈", "哈哈哈", "哈哈哈哈", "草", "笑死", "确实", "牛逼", "牛",
    "6", "66", "666", "好的", "好耶", "好", "嗯", "嗯嗯", "哦", "哦哦",
    "收到", "懂了", "明白", "ok", "okay", "行", "可以", "谢谢", "感谢",
    "谢了", "谢谢大佬", "感谢大佬", "大佬牛逼", "膜拜", "羡慕", "卧槽",
    "wc", "离谱", "nb", "xd", "qwq", "awa", "?", "？", "??", "？？",
    "...", "。。。", "啊", "啊这", "不是", "真的假的", "乐", "绷", "绷不住",
    "老资历", "老资历我敬你", "典", "急", "寄", "寄了", "麻了", "雀食",
    "对", "对的", "是的", "没错", "没事", "不用谢", "不客气", "客气",
    "加油", "辛苦了", "早", "早安", "晚安", "睡觉", "来了", "润了",
}

AI_STYLE_PHRASES = (
    "总而言之", "综上所述", "希望这能帮到你", "希望能帮到你", "希望以上",
    "您可以尝试以下步骤", "你可以尝试以下步骤", "非常乐意为您", "很高兴为您",
    "具体步骤如下", "如果问题仍然存在", "请随时告诉我", "需要注意以下几点",
    "总结来说", "核心原因如下", "解决方法如下",
)

HARSH_OR_BRUSHOFF_PATTERNS = [
    re.compile(r"(自己看置顶|看置顶去|置顶写着呢|不会看置顶|自己去看公告|看公告去)"),
    re.compile(r"(不会百度|不会谷歌|自己百度|自己搜去|伸手党|连这都不会)"),
    re.compile(r"(弱智|傻逼|脑瘫|逆天|纯唐|唐氏|眼瞎|滚出去|闭嘴|妈的|cnm|nmsl|\bsb\b)", re.I),
    re.compile(r"(烦不烦|别问了|懒得说|不想教|问个屁|看不懂人话)"),
]

CUSTOM_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_~]+:\d+>")
MENTION_RE = re.compile(r"<@!?\d+>|<#\d+>|<@&\d+>")
URL_RE = re.compile(r"https?://\S+", re.I)
CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```|`[^`\n]{2,}`")
NUMBERED_STEP_RE = re.compile(r"(?:^|\n)\s*(?:\d+[.、)）]|[①②③④⑤]|[-*]\s+)", re.M)
MD_BOLD_COLON_RE = re.compile(r"\*\*[^*\n]{2,24}\*\*\s*[:：]")
MD_HEADING_RE = re.compile(r"(?:^|\n)#{1,4}\s+\S+")
CJK_OR_ALNUM_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


def strip_discord_markup(text: str) -> str:
    s = CUSTOM_EMOJI_RE.sub("", text or "")
    s = MENTION_RE.sub("", s)
    return s.strip()


def effective_char_len(text: str) -> int:
    cleaned = strip_discord_markup(text)
    cleaned_no_url = URL_RE.sub("", cleaned)
    return len(CJK_OR_ALNUM_RE.findall(cleaned_no_url))


def normalize_for_dedup(text: str) -> str:
    s = strip_discord_markup(text).lower()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_domain_keywords(text: str) -> list[str]:
    low = (text or "").lower()
    found: list[str] = []
    for kw in DOMAIN_KEYWORDS:
        if kw in low:
            found.append(kw)
    return found


def classify_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Classify a single Discord message and extract quantitative Q&A & risk signals."""
    content = msg.get("content") or ""
    stripped = strip_discord_markup(content)
    low = stripped.lower()
    clean_len = effective_char_len(content)

    is_reply = int(msg.get("msg_type", 0) or 0) == 19 or bool(msg.get("reply_to_message_id"))
    author_id = str(msg.get("author_id", ""))
    reply_to_author = msg.get("reply_to_author_id")
    is_self_reply = bool(reply_to_author and str(reply_to_author) == author_id)
    mentions = msg.get("mentions") or []
    mentions_others = any(str(u.get("id", "")) != author_id for u in mentions)
    directing_other = (is_reply and not is_self_reply) or mentions_others

    attachments = msg.get("attachments") or []
    has_media = len(attachments) > 0
    urls = URL_RE.findall(content)
    has_url = len(urls) > 0
    has_code = bool(CODE_BLOCK_RE.search(content))
    has_steps = len(NUMBERED_STEP_RE.findall(content)) >= 2
    keywords = extract_domain_keywords(stripped)
    has_tech = len(keywords) > 0
    has_instr = any(m in stripped for m in INSTRUCTION_MARKERS)
    reactions_count = int(msg.get("reactions_count", 0) or 0)

    # Check if user is ASKING a question
    has_ask_phrase = any(m in stripped for m in ASKING_MARKERS)
    ends_question = stripped.endswith(("?", "？"))
    is_asking = (
        (has_ask_phrase and not (has_instr and clean_len >= 28))
        or (
            ends_question
            and not directing_other
            and clean_len <= 60
            and not has_steps
            and not has_code
            and not (has_instr and clean_len >= 25)
        )
    )

    # Pure banter check
    norm_simple = re.sub(r"[\s!！。.~～,，]+", "", low)
    is_pure_banter = (
        norm_simple in PURE_BANTER_EXACT
        or (clean_len == 0 and not has_url and not has_media)
        or (clean_len <= 4 and not has_tech and not has_url and not has_media)
    )

    # Determine category
    if is_asking:
        category = "asking_question"
    elif is_pure_banter:
        category = "banter_water"
    elif (
        (directing_other and clean_len >= 15)
        or (directing_other and (has_tech or has_url or has_code or has_steps) and clean_len >= 10)
        or (clean_len >= 25 and (has_tech or has_instr or has_code or has_steps or has_url))
        or (has_media and clean_len >= 10 and (directing_other or has_tech or has_instr))
    ):
        category = "substantive_qa"
    elif (
        directing_other
        and clean_len >= 5
        and (has_tech or has_instr or has_url or has_code or has_media or clean_len >= 8)
    ) or (has_tech and has_instr and clean_len >= 8):
        category = "short_help"
    elif clean_len <= 10 and not has_tech and not has_url:
        category = "banter_water"
    else:
        category = "general_chat"

    # Risk & Bonus signals (heuristics to guide Agent deep inspection, NOT final verdict)
    signals: list[str] = []

    if has_media and (clean_len >= 8 or directing_other) and category in ("substantive_qa", "short_help"):
        signals.append("tutorial_media")

    if (has_code or has_steps or (has_url and clean_len >= 15)) and category == "substantive_qa":
        signals.append("structured_guide")

    if reactions_count >= 2:
        signals.append("high_reaction")

    # AI copy-paste style detector
    ai_phrase_hits = sum(1 for p in AI_STYLE_PHRASES if p in content)
    bold_colon_hits = len(MD_BOLD_COLON_RE.findall(content))
    heading_hits = len(MD_HEADING_RE.findall(content))
    if (
        (len(content) >= 180 and (ai_phrase_hits >= 1 and (bold_colon_hits >= 2 or has_steps or heading_hits >= 1)))
        or (len(content) >= 280 and bold_colon_hits >= 4 and has_steps)
        or ai_phrase_hits >= 2
    ):
        signals.append("ai_copy_paste_suspect")

    # Brush-off / harsh tone detector
    if any(pat.search(stripped) for pat in HARSH_OR_BRUSHOFF_PATTERNS):
        signals.append("tone_or_brushoff_suspect")

    # Compute heuristic helpfulness priority score for ranking top samples
    qa_score = 0.0
    if category == "substantive_qa":
        qa_score += 40.0
    elif category == "short_help":
        qa_score += 20.0
    if directing_other:
        qa_score += 12.0
    qa_score += min(clean_len, 240) * 0.12
    qa_score += min(len(keywords), 6) * 4.0
    if has_code:
        qa_score += 8.0
    if has_steps:
        qa_score += 10.0
    if has_url:
        qa_score += 5.0
    if "tutorial_media" in signals:
        qa_score += 10.0
    qa_score += min(reactions_count, 10) * 3.0

    # Target user being helped (if identifiable)
    helpee_id: str | None = None
    if reply_to_author and str(reply_to_author) != author_id:
        helpee_id = str(reply_to_author)
    elif mentions:
        for u in mentions:
            uid = str(u.get("id", ""))
            if uid and uid != author_id:
                helpee_id = uid
                break

    return {
        "category": category,
        "clean_len": clean_len,
        "is_reply": is_reply,
        "directing_other": directing_other,
        "helpee_id": helpee_id,
        "keywords": keywords,
        "has_media": has_media,
        "has_url": has_url,
        "has_code": has_code,
        "has_steps": has_steps,
        "signals": signals,
        "qa_priority_score": round(qa_score, 2),
    }


def annotate_messages(
    messages: list[dict[str, Any]],
    settings: Settings,
    channel_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Annotate every message with classification, signals, local timestamps, and repeat/multi-turn tags."""
    channel_map = channel_map or {}
    annotated: list[dict[str, Any]] = []
    norm_counter: Counter[str] = Counter()

    for m in messages:
        info = classify_message(m)
        norm = normalize_for_dedup(m.get("content") or "")
        if len(norm) >= 18:
            norm_counter[norm] += 1

        cid = str(m.get("channel_id", ""))
        parent_cid = m.get("parent_channel_id")
        ch_meta = channel_map.get(cid) or {}
        if cid in settings.channels:
            ch_display = settings.channels[cid]
        elif parent_cid and parent_cid in settings.channels:
            thread_title = ch_meta.get("name") or f"子区-{cid[-4:]}"
            ch_display = f"{settings.channels[parent_cid]} / {thread_title}"
        else:
            ch_display = settings.channel_name(cid, fallback=ch_meta.get("name"))

        item = dict(m)
        item.update(info)
        item["local_time"] = format_local_ts(m.get("timestamp", ""), settings.timezone_offset)
        item["channel_name"] = ch_display
        item["jump_url"] = settings.discord_jump_url(cid, str(m["id"]))
        item["_norm"] = norm
        annotated.append(item)

    # Mark repetitive templates (>= 3 identical normalized substantive strings)
    for item in annotated:
        if item["_norm"] and norm_counter[item["_norm"]] >= 3:
            if "repetitive_template" not in item["signals"]:
                item["signals"].append("repetitive_template")

    # Detect multi-turn troubleshooting sessions (same helpee within 30 min)
    # Sort chronologically ascending to scan sessions
    chrono = sorted(annotated, key=lambda x: x["id_int"])
    last_by_helpee: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in chrono:
        hid = item.get("helpee_id")
        if not hid or item["category"] not in ("substantive_qa", "short_help"):
            continue
        try:
            dt = parse_timestamp_iso(item["timestamp"], settings.timezone_offset)
        except Exception:
            continue
        bucket = last_by_helpee[hid]
        if bucket:
            prev_dt = bucket[-1]["_dt"]
            if (dt - prev_dt).total_seconds() <= 1800:
                bucket.append({"item": item, "_dt": dt})
            else:
                if len(bucket) >= 2:
                    for b in bucket:
                        if "multi_turn_session" not in b["item"]["signals"]:
                            b["item"]["signals"].append("multi_turn_session")
                last_by_helpee[hid] = [{"item": item, "_dt": dt}]
        else:
            last_by_helpee[hid] = [{"item": item, "_dt": dt}]

    for bucket in last_by_helpee.values():
        if len(bucket) >= 2:
            for b in bucket:
                if "multi_turn_session" not in b["item"]["signals"]:
                    b["item"]["signals"].append("multi_turn_session")

    for item in annotated:
        item.pop("_norm", None)

    return annotated


def _longest_streak(dates_sorted: list[date]) -> int:
    if not dates_sorted:
        return 0
    best = 1
    cur = 1
    for i in range(1, len(dates_sorted)):
        if dates_sorted[i] - dates_sorted[i - 1] == timedelta(days=1):
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 1
    return best


def compute_applicant_metrics(
    annotated: list[dict[str, Any]],
    settings: Settings,
    user_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute comprehensive quantitative metrics for role-application review & charts."""
    total = len(annotated)
    if total == 0:
        return {
            "total_messages": 0,
            "applicant": user_info or {},
            "note": "本地缓存中暂无该用户在指定范围内的消息，请先调用 fetch_applicant_history 抓取。",
        }

    cat_counts = Counter(m["category"] for m in annotated)
    substantive_cnt = cat_counts["substantive_qa"]
    short_help_cnt = cat_counts["short_help"]
    effective_cnt = substantive_cnt + short_help_cnt
    asking_cnt = cat_counts["asking_question"]
    water_cnt = cat_counts["banter_water"]
    general_cnt = cat_counts["general_chat"]

    reply_cnt = sum(1 for m in annotated if m["is_reply"])
    directing_cnt = sum(1 for m in annotated if m["directing_other"])
    total_reactions = sum(int(m.get("reactions_count", 0) or 0) for m in annotated)

    qa_lengths = [
        m["clean_len"]
        for m in annotated
        if m["category"] in ("substantive_qa", "short_help")
    ]
    avg_qa_len = round(sum(qa_lengths) / len(qa_lengths), 1) if qa_lengths else 0.0
    med_qa_len = round(float(median(qa_lengths)), 1) if qa_lengths else 0.0

    # Helpees
    helpee_counter: Counter[str] = Counter()
    helpee_names: dict[str, str] = {}
    for m in annotated:
        if m["category"] in ("substantive_qa", "short_help") and m.get("helpee_id"):
            hid = m["helpee_id"]
            helpee_counter[hid] += 1
            for u in m.get("mentions") or []:
                if str(u.get("id")) == hid:
                    helpee_names[hid] = u.get("global_name") or u.get("username") or hid

    # Time series & 24h distribution
    daily_map: dict[str, Counter[str]] = defaultdict(Counter)
    hour_counts = [0] * 24
    hour_qa_counts = [0] * 24
    dates_set: set[date] = set()
    timestamps_local: list[str] = []

    channel_stats: dict[str, dict[str, Any]] = {}
    keyword_counter: Counter[str] = Counter()
    signal_counter: Counter[str] = Counter()

    for m in annotated:
        try:
            dt = parse_timestamp_iso(m["timestamp"], settings.timezone_offset)
            day_str = dt.strftime("%Y-%m-%d")
            dates_set.add(dt.date())
            hour_counts[dt.hour] += 1
            if m["category"] in ("substantive_qa", "short_help"):
                hour_qa_counts[dt.hour] += 1
            daily_map[day_str][m["category"]] += 1
            timestamps_local.append(dt.strftime("%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass

        # Channel stats (group threads under parent if parent configured, while preserving channel display)
        parent_or_cid = m.get("parent_channel_id") or m["channel_id"]
        ch_label = settings.channel_name(parent_or_cid, fallback=m.get("channel_name"))
        if parent_or_cid not in channel_stats:
            channel_stats[parent_or_cid] = {
                "channel_id": parent_or_cid,
                "channel_name": ch_label,
                "total": 0,
                "effective_qa": 0,
                "substantive_qa": 0,
                "banter_water": 0,
            }
        cs = channel_stats[parent_or_cid]
        cs["total"] += 1
        if m["category"] in ("substantive_qa", "short_help"):
            cs["effective_qa"] += 1
        if m["category"] == "substantive_qa":
            cs["substantive_qa"] += 1
        if m["category"] == "banter_water":
            cs["banter_water"] += 1

        if m["category"] in ("substantive_qa", "short_help", "general_chat"):
            for kw in m.get("keywords") or []:
                keyword_counter[kw] += 1

        for sig in m.get("signals") or []:
            signal_counter[sig] += 1

    dates_sorted = sorted(dates_set)
    active_days = len(dates_sorted)
    span_days = (
        (dates_sorted[-1] - dates_sorted[0]).days + 1 if len(dates_sorted) >= 2 else active_days
    )
    streak = _longest_streak(dates_sorted)

    daily_series = []
    for d_str in sorted(daily_map.keys()):
        c = daily_map[d_str]
        daily_series.append(
            {
                "date": d_str,
                "total": sum(c.values()),
                "substantive_qa": c["substantive_qa"],
                "short_help": c["short_help"],
                "asking_question": c["asking_question"],
                "banter_water": c["banter_water"],
                "general_chat": c["general_chat"],
            }
        )

    # Multi-turn sessions approximate count (distinct helpees with multi_turn_session or transitions)
    multi_turn_msgs = signal_counter["multi_turn_session"]

    # Length distribution buckets for effective Q&A
    len_buckets = {"<15字": 0, "15-40字": 0, "40-100字": 0, "100-250字": 0, "250字+": 0}
    for l in qa_lengths:
        if l < 15:
            len_buckets["<15字"] += 1
        elif l < 40:
            len_buckets["15-40字"] += 1
        elif l < 100:
            len_buckets["40-100字"] += 1
        elif l < 250:
            len_buckets["100-250字"] += 1
        else:
            len_buckets["250字+"] += 1

    # Heuristic baseline metrics (strictly reference for Agent, NOT final judgment)
    effective_rate = round(effective_cnt / total * 100, 1)
    water_ratio = round(water_cnt / total * 100, 1)
    reply_rate = round(reply_cnt / total * 100, 1)

    applicant_summary = {
        "user_id": annotated[0]["author_id"],
        "display_name": (
            (user_info or {}).get("global_name")
            or (user_info or {}).get("username")
            or annotated[0].get("author_name")
            or annotated[0]["author_id"]
        ),
        "username": (user_info or {}).get("username"),
        "clan_tag": (user_info or {}).get("clan_tag"),
    }

    return {
        "applicant": applicant_summary,
        "overview": {
            "total_messages": total,
            "effective_qa_count": effective_cnt,
            "effective_qa_rate_pct": effective_rate,
            "substantive_qa_count": substantive_cnt,
            "short_help_count": short_help_cnt,
            "asking_question_count": asking_cnt,
            "banter_water_count": water_cnt,
            "water_ratio_pct": water_ratio,
            "general_chat_count": general_cnt,
            "reply_count": reply_cnt,
            "reply_rate_pct": reply_rate,
            "directing_other_count": directing_cnt,
            "unique_helpees": len(helpee_counter),
            "avg_qa_clean_len": avg_qa_len,
            "median_qa_clean_len": med_qa_len,
            "total_reactions": total_reactions,
            "active_days": active_days,
            "active_span_days": span_days,
            "longest_streak_days": streak,
            "first_message_local": min(timestamps_local) if timestamps_local else None,
            "last_message_local": max(timestamps_local) if timestamps_local else None,
            "timezone": f"UTC+{settings.timezone_offset}",
        },
        "signals": {
            "tutorial_media_count": signal_counter["tutorial_media"],
            "structured_guide_count": signal_counter["structured_guide"],
            "high_reaction_count": signal_counter["high_reaction"],
            "multi_turn_session_msgs": multi_turn_msgs,
            "ai_copy_paste_suspect_count": signal_counter["ai_copy_paste_suspect"],
            "tone_or_brushoff_suspect_count": signal_counter["tone_or_brushoff_suspect"],
            "repetitive_template_count": signal_counter["repetitive_template"],
        },
        "channel_breakdown": sorted(
            channel_stats.values(), key=lambda x: x["total"], reverse=True
        ),
        "daily_series": daily_series,
        "hour_distribution": [
            {"hour": h, "total": hour_counts[h], "effective_qa": hour_qa_counts[h]}
            for h in range(24)
        ],
        "length_distribution": [
            {"bucket": k, "count": v} for k, v in len_buckets.items()
        ],
        "top_keywords": [
            {"keyword": kw, "count": cnt} for kw, cnt in keyword_counter.most_common(18)
        ],
        "top_helpees": [
            {
                "user_id": uid,
                "display_name": helpee_names.get(uid, uid),
                "interactions": cnt,
            }
            for uid, cnt in helpee_counter.most_common(10)
        ],
    }


def compact_message_view(m: dict[str, Any], max_chars: int = 380) -> dict[str, Any]:
    content = m.get("content") or ""
    clipped = content if len(content) <= max_chars else (content[:max_chars] + "…(已截断)")
    return {
        "id": m["id"],
        "channel_id": m["channel_id"],
        "channel_name": m.get("channel_name", m["channel_id"]),
        "local_time": m.get("local_time", m.get("timestamp")),
        "category": m.get("category"),
        "signals": m.get("signals") or [],
        "qa_priority_score": m.get("qa_priority_score"),
        "clean_len": m.get("clean_len"),
        "is_reply": m.get("is_reply"),
        "reply_to_message_id": m.get("reply_to_message_id"),
        "helpee_id": m.get("helpee_id"),
        "reactions_count": m.get("reactions_count", 0),
        "attachments": [
            {"filename": a.get("filename"), "content_type": a.get("content_type")}
            for a in (m.get("attachments") or [])
        ],
        "content": clipped,
        "jump_url": m.get("jump_url"),
    }


def sample_messages(
    annotated: list[dict[str, Any]],
    *,
    mode: str = "balanced_audit",
    limit: int = 20,
    offset: int = 0,
    seed: int = 42,
) -> dict[str, Any]:
    """Return stratified or filtered message samples for Agent inspection."""
    limit = max(1, min(int(limit), 60))
    offset = max(0, int(offset))

    if mode == "balanced_audit":
        # Balanced pack: top high-value + multi-turn + risk flags + blind random + banter check
        chosen: list[dict[str, Any]] = []
        used: set[str] = set()

        def pick(pool: list[dict[str, Any]], k: int, tag: str) -> None:
            taken = 0
            for item in pool:
                if item["id"] in used:
                    continue
                used.add(item["id"])
                view = compact_message_view(item)
                view["sample_bucket"] = tag
                chosen.append(view)
                taken += 1
                if taken >= k:
                    break

        qa_pool = [m for m in annotated if m["category"] == "substantive_qa"]
        qa_by_score = sorted(qa_pool, key=lambda x: x["qa_priority_score"], reverse=True)
        multi_turn_pool = sorted(
            [m for m in annotated if "multi_turn_session" in (m.get("signals") or [])],
            key=lambda x: x["qa_priority_score"],
            reverse=True,
        )
        tone_pool = [
            m for m in annotated if "tone_or_brushoff_suspect" in (m.get("signals") or [])
        ]
        ai_pool = [
            m for m in annotated if "ai_copy_paste_suspect" in (m.get("signals") or [])
        ]
        rep_pool = [
            m for m in annotated if "repetitive_template" in (m.get("signals") or [])
        ]
        eff_pool = [m for m in annotated if m["category"] in ("substantive_qa", "short_help")]
        rng = random.Random(seed)
        blind_pool = list(eff_pool)
        rng.shuffle(blind_pool)
        water_pool = [m for m in annotated if m["category"] == "banter_water"]
        rng.shuffle(water_pool)

        # Allocate slots proportionally up to limit
        k_top = max(3, int(math.ceil(limit * 0.30)))
        k_multi = max(2, int(math.ceil(limit * 0.15)))
        k_tone = min(len(tone_pool), max(2, int(math.ceil(limit * 0.15))))
        k_ai = min(len(ai_pool), max(2, int(math.ceil(limit * 0.10))))
        k_rep = min(len(rep_pool), 2)
        k_water = min(len(water_pool), max(1, int(math.ceil(limit * 0.10))))

        pick(qa_by_score, k_top, "high_value_qa")
        pick(multi_turn_pool, k_multi, "multi_turn_closure")
        pick(tone_pool, k_tone, "risk_tone_or_brushoff")
        pick(ai_pool, k_ai, "risk_ai_copy_paste")
        pick(rep_pool, k_rep, "risk_repetitive")
        rem = max(0, limit - len(chosen) - k_water)
        pick(blind_pool, max(2, rem), "random_blind_qa")
        pick(water_pool, k_water, "banter_water_check")

        return {
            "mode": mode,
            "total_in_pool": len(annotated),
            "returned": len(chosen[:limit]),
            "items": chosen[:limit],
        }

    # Filtered modes
    if mode == "substantive_qa":
        pool = sorted(
            [m for m in annotated if m["category"] == "substantive_qa"],
            key=lambda x: x["qa_priority_score"],
            reverse=True,
        )
    elif mode == "short_help":
        pool = [m for m in annotated if m["category"] == "short_help"]
    elif mode == "effective_qa_recent":
        pool = [m for m in annotated if m["category"] in ("substantive_qa", "short_help")]
    elif mode == "asking_question":
        pool = [m for m in annotated if m["category"] == "asking_question"]
    elif mode == "banter_water":
        pool = [m for m in annotated if m["category"] == "banter_water"]
    elif mode == "risk_flags":
        risk_set = {"tone_or_brushoff_suspect", "ai_copy_paste_suspect", "repetitive_template"}
        pool = [m for m in annotated if risk_set.intersection(m.get("signals") or [])]
    elif mode == "tone_suspect":
        pool = [m for m in annotated if "tone_or_brushoff_suspect" in (m.get("signals") or [])]
    elif mode == "ai_suspect":
        pool = [m for m in annotated if "ai_copy_paste_suspect" in (m.get("signals") or [])]
    elif mode == "tutorial_media":
        pool = [m for m in annotated if "tutorial_media" in (m.get("signals") or [])]
    elif mode == "multi_turn":
        pool = [m for m in annotated if "multi_turn_session" in (m.get("signals") or [])]
    elif mode == "random_blind":
        pool = [m for m in annotated if m["category"] in ("substantive_qa", "short_help")]
        rng = random.Random(seed)
        rng.shuffle(pool)
    else:
        pool = annotated

    sliced = pool[offset : offset + limit]
    return {
        "mode": mode,
        "total_in_pool": len(pool),
        "offset": offset,
        "returned": len(sliced),
        "items": [compact_message_view(m) for m in sliced],
    }
