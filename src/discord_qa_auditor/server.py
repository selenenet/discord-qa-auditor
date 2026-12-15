from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from mcp.server.mcpserver import MCPServer

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

from .analyzer import (
    annotate_messages,
    compact_message_view,
    compute_applicant_metrics,
    sample_messages,
)
from .classifier import (
    build_classification_schema,
    format_compact_batch_lines,
    is_pure_zero_text_emoji,
    parse_compact_labels,
    summarize_ai_classification,
)
from .config import load_settings
from .db import AuditDB
from .gateway import DiscordGatewayClient, GatewayError, estimate_search_seconds
from .report import build_discord_markdown_summary, write_visual_report
from .snowflake import format_local_ts, parse_date_bound

mcp = MCPServer(
    "discord-qa-auditor",
    title="类脑答疑区盾构审核 MCP",
    instructions=(
        "类脑答疑区 Discord 个人答疑记录盾构与身份组审核 MCP 工具。"
        "支持按用户 ID 抓取白名单答疑频道记录并本地缓存，提供量化指标画像、"
        "分层盲抽与风险标记检索、高速上下文回填（还原原提问与后续闭环），"
        "以及生成离线交互式 HTML 可视化审核报告。"
    ),
)

_settings = load_settings()
_db = AuditDB(_settings.db_path)
_gateway = DiscordGatewayClient(_settings)
_running_tasks: dict[str, asyncio.Task[None]] = {}


def _resolve_channels(channel_ids: list[str] | None) -> list[str]:
    if channel_ids:
        cleaned = [str(c).strip() for c in channel_ids if str(c).strip()]
        if cleaned:
            return cleaned
    if not _settings.default_channel_ids:
        raise GatewayError("未配置默认答疑频道（DISCORD_CHANNELS），请在 .env 或参数 channel_ids 中提供频道 ID。")
    return _settings.default_channel_ids


def _resolve_time_bounds(
    start_date: str | None, end_date: str | None
) -> tuple[str | None, str | None, str | None, str | None]:
    sdt, min_id = parse_date_bound(
        start_date, is_end=False, tz_offset=_settings.timezone_offset
    )
    edt, max_id = parse_date_bound(
        end_date, is_end=True, tz_offset=_settings.timezone_offset
    )
    return (
        min_id,
        max_id,
        sdt.strftime("%Y-%m-%d %H:%M:%S") if sdt else None,
        edt.strftime("%Y-%m-%d %H:%M:%S") if edt else None,
    )


def _format_context_msg(m: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": m["id"],
        "author_id": m["author_id"],
        "author_name": m.get("author_name") or m["author_id"],
        "local_time": format_local_ts(m.get("timestamp", ""), _settings.timezone_offset),
        "content": m.get("content") or "",
        "attachments": [
            {"filename": a.get("filename"), "content_type": a.get("content_type")}
            for a in (m.get("attachments") or [])
        ],
        "reactions_count": m.get("reactions_count", 0),
        "reply_to_message_id": m.get("reply_to_message_id"),
        "channel_name": _settings.channel_name(m["channel_id"]),
        "jump_url": _settings.discord_jump_url(m["channel_id"], m["id"]),
    }


@mcp.tool()
async def list_configured_channels() -> dict[str, Any]:
    """查看当前配置的服务器 ID、白名单答疑频道映射、本地缓存位置及最近抓取/报告记录。"""
    return {
        "guild_id": _settings.guild_id,
        "gateway_url": _settings.gateway_url,
        "token_configured": bool(_settings.gateway_token),
        "timezone": f"UTC+{_settings.timezone_offset}",
        "channels": [
            {"channel_id": cid, "name": name}
            for cid, name in _settings.channels.items()
        ],
        "db_path": str(_settings.db_path),
        "reports_dir": str(_settings.reports_dir),
        "recent_fetch_jobs": _db.list_recent_jobs(limit=5),
        "recent_reports": _db.list_audit_reports(limit=5),
    }


@mcp.tool()
async def probe_applicant(
    user_id: str,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
) -> dict[str, Any]:
    """快速探测目标用户在白名单答疑频道中的发言总量（limit=1），同时返回本地缓存状态与预计抓取耗时。

    Args:
        user_id: Discord 用户 Snowflake ID（纯数字字符串）。
        start_date: 可选起始时间，如 '30d'、'90d'、'2026-10-01' 或 Snowflake ID。
        end_date: 可选结束时间，如 '2026-12-13' 或 Snowflake ID。
        channel_ids: 可选频道 ID 列表；默认查询所有已配置的白名单频道。
    """
    uid = str(user_id).strip()
    cids = _resolve_channels(channel_ids)
    min_id, max_id, start_local, end_local = _resolve_time_bounds(start_date, end_date)

    combined = await _gateway.probe_user_search(
        author_id=uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )
    per_channel: list[dict[str, Any]] = []
    if len(cids) == 1:
        per_channel.append(
            {
                "channel_id": cids[0],
                "channel_name": _settings.channel_name(cids[0]),
                "total_results": combined["total_results"],
            }
        )
    else:
        for cid in cids:
            try:
                sub = await _gateway.probe_user_search(
                    author_id=uid, channel_ids=[cid], min_id=min_id, max_id=max_id
                )
                per_channel.append(
                    {
                        "channel_id": cid,
                        "channel_name": _settings.channel_name(cid),
                        "total_results": sub["total_results"],
                    }
                )
            except GatewayError as exc:
                per_channel.append(
                    {
                        "channel_id": cid,
                        "channel_name": _settings.channel_name(cid),
                        "error": str(exc),
                    }
                )

    latest = combined.get("latest_message")
    applicant_preview: dict[str, Any] = {"user_id": uid}
    if isinstance(latest, dict):
        author = latest.get("author") or {}
        applicant_preview.update(
            {
                "username": author.get("username"),
                "display_name": author.get("global_name") or author.get("username"),
                "latest_message_local": format_local_ts(
                    latest.get("timestamp", ""), _settings.timezone_offset
                ),
                "latest_message_snippet": (latest.get("content") or "")[:120],
            }
        )
        # Save user profile metadata without polluting primary fetched history watermarks
        _db.upsert_messages([latest], is_context_only=True)

    cache_summary = _db.get_user_cache_summary(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )
    total = combined["total_results"]
    recommendation = (
        "总量在 1350 条突发配额内，可直接一次性全量拉取（通常 5~30 秒完成）。"
        if total <= 1350
        else (
            f"总量约 {total} 条（超出单次 1350 条突发窗口），默认全量拉取预计约 {combined['estimated_seconds_all']} 秒（自动后台流式续拉，也可通过 mode='dig_older' 增量深挖）。"
        )
    )

    return {
        "applicant": applicant_preview,
        "scope": {
            "channel_ids": cids,
            "start_local": start_local,
            "end_local": end_local,
            "min_id": min_id,
            "max_id": max_id,
        },
        "remote_total_results": total,
        "doing_deep_historical_index": combined["doing_deep_historical_index"],
        "per_channel": per_channel,
        "estimated_seconds_all": combined["estimated_seconds_all"],
        "estimated_seconds_burst_1350": combined["estimated_seconds_burst_1350"],
        "local_cache": cache_summary,
        "recommendation": recommendation,
    }


async def _execute_fetch_job(
    *,
    job_id: str,
    user_id: str,
    channel_ids: list[str],
    total_limit: int,
    min_id: str | None,
    max_id: str | None,
    catchup_min_id: str | None = None,
) -> None:
    started_at = datetime.now(timezone.utc).isoformat()
    job_state: dict[str, Any] = {
        "job_id": job_id,
        "user_id": user_id,
        "status": "running",
        "requested": total_limit,
        "retrieved": 0,
        "total_results": None,
        "eta_seconds": estimate_search_seconds(total_limit),
        "partial": False,
        "error_code": None,
        "channels": channel_ids,
        "min_id": min_id,
        "max_id": max_id,
        "note": "正在向网关提交 Search Batch 请求...",
        "started_at": started_at,
        "finished_at": None,
    }
    _db.save_fetch_job(job_state)

    async def on_progress(
        retrieved: int, requested: int, eta: int | None, note: str
    ) -> None:
        job_state["retrieved"] = retrieved
        job_state["requested"] = requested
        job_state["eta_seconds"] = eta
        job_state["note"] = note
        _db.save_fetch_job(job_state)

    try:
        inserted_total = 0
        if catchup_min_id:
            newer_res = await _gateway.fetch_user_messages_batch(
                author_id=user_id,
                channel_ids=channel_ids,
                total_limit=min(1350, total_limit),
                min_id=catchup_min_id,
                max_id=None,
                progress_cb=on_progress,
            )
            if newer_res.threads:
                _db.upsert_channels(newer_res.threads)
            newer_tmap = {
                str(t["id"]): str(t["parent_id"])
                for t in newer_res.threads
                if isinstance(t, dict) and t.get("id") and t.get("parent_id")
            }
            inserted_total += _db.upsert_messages(
                newer_res.messages,
                is_context_only=False,
                thread_parent_map=newer_tmap,
            )

        res = await _gateway.fetch_user_messages_batch(
            author_id=user_id,
            channel_ids=channel_ids,
            total_limit=total_limit,
            min_id=min_id,
            max_id=max_id,
            progress_cb=on_progress,
        )
        if res.threads:
            _db.upsert_channels(res.threads)
        thread_parent_map = {
            str(t["id"]): str(t["parent_id"])
            for t in res.threads
            if isinstance(t, dict) and t.get("id") and t.get("parent_id")
        }
        inserted = inserted_total + _db.upsert_messages(
            res.messages,
            is_context_only=False,
            thread_parent_map=thread_parent_map,
        )
        job_state["status"] = "completed_partial" if res.partial else "completed"
        job_state["retrieved"] = inserted
        job_state["total_results"] = res.total_results
        job_state["eta_seconds"] = 0
        job_state["partial"] = res.partial
        job_state["error_code"] = res.error_code
        job_state["note"] = (
            f"部分完成（{res.error_code}），已落盘 {inserted} 条，可按 oldest_id 续传。"
            if res.partial
            else f"抓取完成，本次写入/更新 {inserted} 条消息到本地缓存。"
        )
        job_state["finished_at"] = datetime.now(timezone.utc).isoformat()
        _db.save_fetch_job(job_state)
    except Exception as exc:
        job_state["status"] = "failed"
        job_state["eta_seconds"] = None
        job_state["error_code"] = getattr(exc, "code", None) or type(exc).__name__
        job_state["note"] = str(exc)
        job_state["finished_at"] = datetime.now(timezone.utc).isoformat()
        _db.save_fetch_job(job_state)
    finally:
        _running_tasks.pop(job_id, None)


@mcp.tool()
async def fetch_applicant_history(
    user_id: str,
    max_messages: int = 50000,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
    mode: str = "auto",
    wait_seconds: int = 25,
) -> dict[str, Any]:
    """抓取目标用户在白名单答疑频道的历史发言并落盘到本地 SQLite 缓存。

    自动走网关 Search Batch + include_nsfw=true。若耗时超过 wait_seconds，会在后台继续执行并返回 job_id，
    防止 MCP 超时；随后调用 check_fetch_status(job_id) 查看进度。

    Args:
        user_id: Discord 用户 Snowflake ID。
        max_messages: 本次最多抓取条数（默认 50000 即全量拉取全部历史；传 <=0 同样代表全量；超过 9975 条自动按时间分段续拉）。
        start_date: 可选起始时间，如 '30d'、'90d'、'2026-10-01' 或 Snowflake ID。
        end_date: 可选结束时间，如 '2026-12-13' 或 Snowflake ID。
        channel_ids: 可选频道 ID 列表，默认抓取全部白名单频道。
        mode: 抓取模式：
              - 'auto'（默认）：本地无缓存则全量拉取；已有部分连续缓存时自动“增量补最新 + 向早期历史深挖”，零重复消耗慢速 search 配额。
              - 'fresh'：强制按当前条件从远端重新拉取。
              - 'incremental'：仅拉取比本地最新消息更新的记录（min_id = newest_id）。
              - 'dig_older'：继续向更早历史深挖（max_id = oldest_id - 1）。
        wait_seconds: 本次调用最多同步等待秒数（默认 25，范围 1~75）。
    """
    uid = str(user_id).strip()
    cids = _resolve_channels(channel_ids)
    min_id, max_id, start_local, end_local = _resolve_time_bounds(start_date, end_date)
    limit = 50000 if int(max_messages) <= 0 else min(int(max_messages), 50000)
    wait_s = max(1, min(int(wait_seconds), 75))

    cache_before = _db.get_user_cache_summary(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )

    eff_min_id = min_id
    eff_max_id = max_id
    catchup_min_id: str | None = None
    eff_limit = limit
    mode_norm = (mode or "auto").strip().lower()

    if mode_norm == "incremental" and cache_before["newest_id"]:
        eff_min_id = cache_before["newest_id"]
    elif mode_norm == "dig_older" and cache_before["oldest_id"]:
        eff_max_id = str(int(cache_before["oldest_id"]) - 1)
    elif mode_norm == "auto" and cache_before["cached_count"] >= limit:
        # Local cache already covers requested volume; perform quick incremental catch-up only
        eff_min_id = cache_before["newest_id"]
    elif (
        mode_norm == "auto"
        and 1 <= cache_before["cached_count"] < limit
        and cache_before["oldest_id"]
        and cache_before["newest_id"]
        and max_id is None
    ):
        # Reuse existing contiguous cache block: catch up newer + dig older remaining
        catchup_min_id = cache_before["newest_id"]
        eff_max_id = str(int(cache_before["oldest_id"]) - 1)
        eff_limit = max(50, limit - cache_before["cached_count"])

    job_id = uuid.uuid4().hex[:12]
    task = asyncio.create_task(
        _execute_fetch_job(
            job_id=job_id,
            user_id=uid,
            channel_ids=cids,
            total_limit=eff_limit,
            min_id=eff_min_id,
            max_id=eff_max_id,
            catchup_min_id=catchup_min_id,
        )
    )
    _running_tasks[job_id] = task

    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=float(wait_s))
    except asyncio.TimeoutError:
        pass

    job = _db.get_fetch_job(job_id) or {"job_id": job_id, "status": "running"}
    cache_after = _db.get_user_cache_summary(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )
    return {
        "job": job,
        "scope": {
            "mode": mode_norm,
            "channel_ids": cids,
            "start_local": start_local,
            "end_local": end_local,
            "effective_min_id": eff_min_id,
            "effective_max_id": eff_max_id,
        },
        "local_cache": cache_after,
        "next_step": (
            f"任务仍在后台抓取，请稍后调用 check_fetch_status(job_id='{job_id}')。"
            if job.get("status") == "running"
            else "抓取已结束，可立即调用 get_applicant_metrics 和 query_applicant_messages 开始分析。"
        ),
    }


@mcp.tool()
async def check_fetch_status(
    job_id: str,
    wait_seconds: int = 25,
) -> dict[str, Any]:
    """查询后台盾构抓取任务的实时进度，可选等待最多 wait_seconds 秒直到完成。"""
    jid = str(job_id).strip()
    wait_s = max(0, min(int(wait_seconds), 75))
    task = _running_tasks.get(jid)
    if task and not task.done() and wait_s > 0:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=float(wait_s))
        except asyncio.TimeoutError:
            pass

    job = _db.get_fetch_job(jid)
    if not job:
        return {"error": f"未找到任务 {jid}", "recent_jobs": _db.list_recent_jobs(5)}

    cache_summary = _db.get_user_cache_summary(
        job["user_id"], channel_ids=job.get("channels") or None
    )
    return {
        "job": job,
        "local_cache": cache_summary,
    }


@mcp.tool()
async def get_applicant_metrics(
    user_id: str,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
) -> dict[str, Any]:
    """基于本地缓存秒算目标用户的全方位答疑量化画像（零远端请求开销）。

    包含：总发言量、有效答疑候选数/占比、水群比例、独立帮助人数、回复率、活跃天数/跨度/连续性、
    24h 活跃分布、频道占比、高频技术关键词，以及加分/风险自动初筛信号计数。
    """
    uid = str(user_id).strip()
    cids = _resolve_channels(channel_ids)
    min_id, max_id, start_local, end_local = _resolve_time_bounds(start_date, end_date)

    raw_msgs = _db.get_user_messages(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )
    ch_map = _db.get_channel_map()
    annotated = annotate_messages(raw_msgs, _settings, ch_map)
    user_info = _db.get_user_info(uid)
    metrics = compute_applicant_metrics(annotated, _settings, user_info)
    schema = _db.get_classification_schema(uid)
    if schema and raw_msgs:
        labels_map = _db.get_ai_labels_map(uid, [m["id"] for m in raw_msgs])
        if labels_map:
            metrics["ai_classification"] = summarize_ai_classification(
                raw_msgs, schema, labels_map, _settings
            )
    metrics["query_scope"] = {
        "channel_ids": cids,
        "start_local": start_local,
        "end_local": end_local,
    }
    return metrics


@mcp.tool()
async def query_applicant_messages(
    user_id: str,
    mode: str = "balanced_audit",
    limit: int = 20,
    offset: int = 0,
    keyword: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """对目标用户的本地缓存消息执行分层抽样、风险筛查或关键词全文检索。

    Args:
        user_id: Discord 用户 Snowflake ID。
        mode: 抽样/筛选模式：
              - 'balanced_audit'（推荐首选）：自动混合返回高价值答疑 + 多轮跟进 + 疑似态度/AI搬运风险 + 随机盲抽 + 水群抽查。
              - 'substantive_qa'：按答疑价值得分排序的长/实质答疑。
              - 'short_help'：简短解答。
              - 'effective_qa_recent'：按时间倒序的全部有效答疑候选。
              - 'multi_turn'：同一提问者 30 分钟内多轮跟进消息（重点核查“解决问题闭环”）。
              - 'tutorial_media'：带截图/视频附件的图文答疑。
              - 'risk_flags'：全部命中风险信号（疑似语气差/敷衍、疑似AI直接复制、重复模板）的消息。
              - 'tone_suspect'：仅疑似脾气差/敷衍甩置顶消息。
              - 'ai_suspect'：仅疑似直接复制粘贴 AI 长文消息。
              - 'asking_question'：申请者自己提问求助的消息。
              - 'banter_water'：水群/短句抽查。
              - 'random_blind'：有效答疑随机盲抽（防止幸存者偏差，改 seed 可换一批）。
              - 'all'：按时间倒序浏览全部消息。
        limit: 返回条数（默认 20，上限 60）。
        offset: 分页偏移量（非 balanced_audit 模式生效）。
        keyword: 可选中文/英文关键词过滤（基于本地 SQLite FTS5 trigram / 子串匹配）。
        start_date: 可选起始时间。
        end_date: 可选结束时间。
        channel_ids: 可选频道 ID 列表。
        seed: 随机盲抽种子（默认 42）。
    """
    uid = str(user_id).strip()
    cids = _resolve_channels(channel_ids)
    min_id, max_id, _, _ = _resolve_time_bounds(start_date, end_date)

    raw_msgs = _db.get_user_messages(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id, keyword=keyword
    )
    ch_map = _db.get_channel_map()
    annotated = annotate_messages(raw_msgs, _settings, ch_map)
    return sample_messages(annotated, mode=mode, limit=limit, offset=offset, seed=seed)


@mcp.tool()
async def hydrate_qa_context(
    message_ids: list[str],
    around_limit: int = 10,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """为选中的答疑消息回填完整对话上下文（原提问 + 前后对话），用于核查技术准确度、态度与解决问题闭环。

    走高速 /channels/{id}/messages 接口（5 req/s，不占用慢速 search 额度），并自动缓存到本地 SQLite。

    Args:
        message_ids: 要回填上下文的申请者消息 ID 列表（单次最多 15 条）。
        around_limit: 以目标消息为中心拉取的周边消息条数（默认 10，约前 5 条 + 后 5 条，上限 24）。
        force_refresh: 若本地已缓存上下文，是否强制重新从远端拉取。
    """
    ids = [str(x).strip() for x in message_ids if str(x).strip()][:15]
    if not ids:
        return {"error": "请至少提供一个 message_id。"}
    around_n = max(4, min(int(around_limit), 24))

    existing_msgs = _db.get_messages_by_ids(ids)
    bundles: list[dict[str, Any]] = []
    fetched_remote = 0
    cache_hits = 0

    for mid in ids:
        target = existing_msgs.get(mid)
        if not target:
            bundles.append({"message_id": mid, "error": "本地缓存中不存在该消息 ID，请先抓取用户记录。"})
            continue

        cached_bundle = None if force_refresh else _db.get_hydrated_context_bundle(mid)
        if cached_bundle:
            cache_hits += 1
            bundle = cached_bundle
        else:
            cid = target["channel_id"]
            around_raw = await _gateway.fetch_messages_around(cid, mid, limit=around_n)
            fetched_remote += 1

            ref_mid = target.get("reply_to_message_id")
            ref_cid = target.get("reply_to_channel_id") or cid
            ref_raw = None
            around_by_id = {str(m["id"]): m for m in around_raw if m.get("id")}

            if ref_mid:
                if ref_mid in around_by_id:
                    ref_raw = around_by_id[ref_mid]
                else:
                    ref_raw = await _gateway.fetch_single_message(ref_cid, ref_mid)
                    fetched_remote += 1

            to_store = [m for m in around_raw if str(m.get("id")) != mid]
            if ref_raw and str(ref_raw.get("id")) not in around_by_id:
                to_store.append(ref_raw)
            if to_store:
                _db.upsert_messages(to_store, is_context_only=True)

            # Also update target's reply_to_author_id if we just learned it
            if ref_raw and isinstance(ref_raw.get("author"), dict):
                ref_aid = str(ref_raw["author"].get("id", ""))
                if ref_aid and not target.get("reply_to_author_id"):
                    raw_target = around_by_id.get(mid)
                    if raw_target:
                        raw_target = dict(raw_target)
                        raw_target["referenced_message"] = ref_raw
                        _db.upsert_messages([raw_target], is_context_only=False)

            around_ids = [str(m["id"]) for m in around_raw if m.get("id")]
            _db.save_context_link(mid, cid, ref_mid, around_ids)
            bundle = _db.get_hydrated_context_bundle(mid)

        if not bundle:
            bundles.append({"message_id": mid, "error": "回填上下文失败。"})
            continue

        target_int = bundle["target"]["id_int"]
        ref_msg = bundle.get("referenced_message")
        ref_id = ref_msg["id"] if ref_msg else None

        before_msgs = [
            _format_context_msg(m)
            for m in bundle["around_messages"]
            if m["id_int"] < target_int and m["id"] != ref_id
        ]
        after_msgs = [
            _format_context_msg(m)
            for m in bundle["around_messages"]
            if m["id_int"] > target_int
        ]

        bundles.append(
            {
                "message_id": mid,
                "channel_name": _settings.channel_name(bundle["target"]["channel_id"]),
                "jump_url": _settings.discord_jump_url(
                    bundle["target"]["channel_id"], mid
                ),
                "referenced_question": _format_context_msg(ref_msg) if ref_msg else None,
                "before_messages": before_msgs[-4:],
                "applicant_message": _format_context_msg(bundle["target"]),
                "followup_messages": after_msgs[:6],
            }
        )

    return {
        "hydrated_count": len(bundles),
        "cache_hits": cache_hits,
        "remote_calls": fetched_remote,
        "contexts": bundles,
    }


@mcp.tool()
async def init_ai_classification(
    user_id: str,
    max_messages: int = 50000,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
    extra_categories: list[dict[str, Any]] | None = None,
    custom_qa_categories: list[dict[str, Any]] | None = None,
    batch_size: int = 200,
    auto_tag_pure_emoji: bool = True,
    reset_existing_labels: bool = False,
) -> dict[str, Any]:
    """第 1 步（锁表 + 分批规划）：为目标用户锁定 AI 语义分类表，并生成 200 条/批的分类会话。

    采用「统一主干 + 可选个人特长动态扩展 + 固定非答疑底盘」结构：
    - 默认有效答疑主干：api(API与反代渠道)、deploy(酒馆部署与插件)、preset(预设/正则/世界书)、basic(角色卡与基础指引)
    - 可选动态特长类（extra_categories）：AI 先扫样本后若发现该用户专精冷门领域（如生图/TTS/前端美化），可传 1~3 个自定义类，形如 [{"code": "tts", "label": "语音与生图扩展", "description": "..."}]
    - 固定底盘：ask(自身提问求助)、invalid(敷衍/无效回复)、water(水群/闲聊玩梗)

    Args:
        user_id: Discord 用户 Snowflake ID。
        max_messages: 纳入本次 AI 精标的消息条数上限（默认 50000 即覆盖全部已抓取历史；传 <=0 同样代表全量）。
        start_date: 可选起始时间（如 '60d'、'2026-10-01'）。
        end_date: 可选结束时间。
        channel_ids: 可选频道列表。
        extra_categories: 可选 1~3 个 AI 动态补充的专属有效答疑类别（[{"code": "...", "label": "..."}]）。
        custom_qa_categories: 可选完全替换默认的 4 个主干有效答疑类别。
        batch_size: 单批送给 AI 打标的条数（默认 200，范围 50~300）。
        auto_tag_pure_emoji: 是否先将 0 文字纯自定义表情包（无字/无链接/无附件）自动归入 water 省批次（默认 True）。
        reset_existing_labels: 是否清空该用户已有历史 AI 标签重头再标（默认 False，增量复用已标记录）。
    """
    import math as _math

    uid = str(user_id).strip()
    cids = _resolve_channels(channel_ids)
    min_id, max_id, start_local, end_local = _resolve_time_bounds(start_date, end_date)
    bsize = max(50, min(int(batch_size), 300))
    cap = 50000 if int(max_messages) <= 0 else min(int(max_messages), 50000)

    # Fetch newest `cap` messages from local DB, then sort chronologically OLD -> NEW for natural reading
    newest_msgs = _db.get_user_messages(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )[:cap]
    if not newest_msgs:
        return {"error": f"本地缓存中暂无用户 {uid} 的消息，请先调用 fetch_applicant_history。"}

    chrono_msgs = sorted(newest_msgs, key=lambda m: m["id_int"])
    all_ids = [str(m["id"]) for m in chrono_msgs]

    schema = build_classification_schema(
        extra_categories=extra_categories,
        custom_qa_categories=custom_qa_categories,
    )
    valid_codes = {c["code"] for c in schema}
    _db.save_classification_schema(uid, schema)

    if reset_existing_labels:
        _db.clear_ai_labels(uid, all_ids)

    existing_labels = _db.get_ai_labels_map(uid, all_ids)

    auto_emoji_rows: list[tuple[str, str, bool, str | None]] = []
    pending_ids: list[str] = []
    reused_count = 0

    for m in chrono_msgs:
        mid = str(m["id"])
        ex = existing_labels.get(mid)
        if ex and ex["code"] in valid_codes:
            reused_count += 1
            continue
        if auto_tag_pure_emoji and is_pure_zero_text_emoji(m):
            auto_emoji_rows.append((mid, "water", True, None))
        else:
            pending_ids.append(mid)

    if auto_emoji_rows:
        _db.upsert_ai_labels(uid, auto_emoji_rows)

    session_id = uuid.uuid4().hex[:10]
    total_batches = int(_math.ceil(len(pending_ids) / float(bsize))) if pending_ids else 0
    scope_info = {
        "max_messages": cap,
        "channel_ids": cids,
        "min_id": min_id,
        "max_id": max_id,
        "start_local": start_local,
        "end_local": end_local,
    }
    _db.save_classification_session(
        session_id=session_id,
        user_id=uid,
        batch_size=bsize,
        categories=schema,
        all_ids=all_ids,
        pending_ids=pending_ids,
        auto_emoji_count=len(auto_emoji_rows),
        scope=scope_info,
    )

    batch_plan = []
    for bi in range(total_batches):
        s_idx = bi * bsize + 1
        e_idx = min(len(pending_ids), (bi + 1) * bsize)
        batch_plan.append(
            {
                "batch_index": bi,
                "seq_range": f"#{s_idx}..#{e_idx}",
                "count": e_idx - s_idx + 1,
            }
        )

    return {
        "session_id": session_id,
        "user_id": uid,
        "locked_schema": schema,
        "total_in_scope": len(all_ids),
        "reused_cached_labels": reused_count,
        "auto_tagged_pure_emoji": len(auto_emoji_rows),
        "pending_ai_count": len(pending_ids),
        "batch_size": bsize,
        "total_batches": total_batches,
        "batch_plan": batch_plan,
        "next_step": (
            "所有消息均已完成标签覆盖，可直接调用 get_ai_classification_summary 查看精确统计！"
            if total_batches == 0
            else f"请依次（或派子 Agent 并行）调用 get_classification_batch(session_id='{session_id}', batch_index=0..{total_batches - 1}) 读取每批文本并调用 submit_classification_batch 提交。"
        ),
    }


@mcp.tool()
async def get_classification_batch(
    session_id: str,
    batch_index: int = 0,
) -> dict[str, Any]:
    """读取指定批次（默认 200 条）的极简纯文本消息流（带连续短序号 #seq），供 AI 逐条语义分类。"""
    sess = _db.get_classification_session(session_id)
    if not sess:
        return {"error": f"未找到分类会话 {session_id}，请先调用 init_ai_classification。"}

    pending_ids: list[str] = sess["pending_ids"]
    bsize: int = sess["batch_size"]
    if not pending_ids:
        return {
            "session_id": session_id,
            "message": "没有待分类的消息，已 100% 完成。",
        }

    import math as _math

    total_batches = int(_math.ceil(len(pending_ids) / float(bsize)))
    bi = int(batch_index)
    if bi < 0 or bi >= total_batches:
        return {"error": f"batch_index 超出范围（有效范围: 0 ~ {total_batches - 1}）。"}

    start_pos = bi * bsize
    end_pos = min(len(pending_ids), (bi + 1) * bsize)
    slice_ids = pending_ids[start_pos:end_pos]
    msgs_by_id = _db.get_messages_by_ids(slice_ids)
    ordered_msgs = [msgs_by_id[mid] for mid in slice_ids if mid in msgs_by_id]

    seq_start = start_pos + 1
    entries = format_compact_batch_lines(ordered_msgs, seq_start, _settings)
    seq_end = seq_start + len(entries) - 1

    legend = " | ".join(f"{c['code']}={c['label']}" for c in sess["categories"])
    return {
        "session_id": session_id,
        "user_id": sess["user_id"],
        "batch_index": bi,
        "total_batches": total_batches,
        "seq_start": seq_start,
        "seq_end": seq_end,
        "count": len(entries),
        "valid_codes_legend": legend,
        "submit_instruction": (
            f"请对 #{seq_start}~#{seq_end} 全部消息分类，调用 submit_classification_batch(session_id='{session_id}', batch_index={bi}, labels='...')。"
            "支持紧凑写法如 '1:api, 2:deploy, 3-6:water, 7:preset*高光, 8:invalid!甩置顶'（可用 *备注 顺手标出值得回填上下文的高光/闭环/风险消息）。"
        ),
        "messages_digest": "\n".join(e["line"] for e in entries),
    }


@mcp.tool()
async def submit_classification_batch(
    session_id: str,
    labels: str | dict[str, str],
    batch_index: int | None = None,
) -> dict[str, Any]:
    """提交 AI 对某一批短序号消息的语义分类结果，由服务端自动校验是否漏标并精确汇总落库。

    Args:
        session_id: init_ai_classification 返回的会话 ID。
        labels: 紧凑标签字符串（如 "1:api, 2:basic, 3-5:water, 6:invalid!敷衍甩置顶"）或字典。
        batch_index: 可选当前批次号；传入后会自动检查该批次内是否有遗漏未标的短序号！
    """
    sess = _db.get_classification_session(session_id)
    if not sess:
        return {"error": f"未找到分类会话 {session_id}。"}

    schema = sess["categories"]
    valid_codes = {c["code"] for c in schema}
    pending_ids: list[str] = sess["pending_ids"]
    bsize: int = sess["batch_size"]

    parsed_map, parse_errors = parse_compact_labels(labels, valid_codes)
    to_save: list[tuple[str, str, bool, str | None]] = []
    out_of_range: list[int] = []

    for seq, (code, note) in parsed_map.items():
        idx = seq - 1
        if 0 <= idx < len(pending_ids):
            to_save.append((pending_ids[idx], code, False, note))
        else:
            out_of_range.append(seq)

    saved_cnt = _db.upsert_ai_labels(sess["user_id"], to_save)

    # Check missing seqs in specified batch
    missing_lines: list[str] = []
    if batch_index is not None and pending_ids:
        bi = int(batch_index)
        s_pos = bi * bsize
        e_pos = min(len(pending_ids), (bi + 1) * bsize)
        expected_seqs = list(range(s_pos + 1, e_pos + 1))
        current_labels = _db.get_ai_labels_map(
            sess["user_id"], [pending_ids[s - 1] for s in expected_seqs]
        )
        missing_seqs = [
            s for s in expected_seqs if pending_ids[s - 1] not in current_labels
        ]
        if missing_seqs:
            miss_ids = [pending_ids[s - 1] for s in missing_seqs[:30]]
            miss_msgs = _db.get_messages_by_ids(miss_ids)
            for s in missing_seqs[:30]:
                mid = pending_ids[s - 1]
                if mid in miss_msgs:
                    line_obj = format_compact_batch_lines([miss_msgs[mid]], s, _settings)[0]
                    missing_lines.append(line_obj["line"])

    # Compute live overall summary across all_ids in session
    all_ids: list[str] = sess["all_ids"]
    all_msgs_map = _db.get_messages_by_ids(all_ids)
    ordered_all = [all_msgs_map[mid] for mid in all_ids if mid in all_msgs_map]
    all_labels_map = _db.get_ai_labels_map(sess["user_id"], all_ids)
    summary = summarize_ai_classification(ordered_all, schema, all_labels_map, _settings)

    return {
        "session_id": session_id,
        "saved_in_this_call": saved_cnt,
        "parse_errors": parse_errors,
        "out_of_range_seqs": out_of_range,
        "missing_in_batch_count": len(missing_lines),
        "missing_in_batch_preview": missing_lines,
        "overall_progress": {
            "total_in_scope": summary["total_in_scope"],
            "labeled_count": summary["labeled_count"],
            "unlabeled_count": summary["unlabeled_count"],
            "coverage_pct": summary["coverage_pct"],
            "effective_qa_count": summary["effective_qa_count"],
            "effective_qa_rate_pct": summary["effective_qa_rate_pct"],
            "water_ratio_pct": summary["water_ratio_pct"],
        },
        "live_pie_distribution": summary["pie_distribution"],
    }


@mcp.tool()
async def get_ai_classification_summary(
    user_id: str,
    max_messages: int = 50000,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
) -> dict[str, Any]:
    """读取 Python 精确汇总的 AI 语义分类统计表、饼图切片数据，以及打标过程中标记的高光/敷衍消息列表。"""
    uid = str(user_id).strip()
    schema = _db.get_classification_schema(uid)
    if not schema:
        return {"error": f"用户 {uid} 尚未初始化 AI 分类表，请先调用 init_ai_classification。"}

    cids = _resolve_channels(channel_ids)
    min_id, max_id, _, _ = _resolve_time_bounds(start_date, end_date)
    cap = 50000 if int(max_messages) <= 0 else min(int(max_messages), 50000)
    msgs = _db.get_user_messages(uid, channel_ids=cids, min_id=min_id, max_id=max_id)[:cap]
    labels_map = _db.get_ai_labels_map(uid, [m["id"] for m in msgs])
    summary = summarize_ai_classification(msgs, schema, labels_map, _settings)
    summary["schema"] = schema
    return summary


@mcp.tool()
async def generate_visual_report(
    user_id: str,
    verdict: str,
    overall_score: float,
    dimensions: dict[str, dict[str, Any]],
    summary: str,
    bonuses: list[dict[str, Any]] | None = None,
    penalties: list[dict[str, Any]] | None = None,
    evidence_cases: list[dict[str, Any]] | None = None,
    role_target: str = "类脑答疑身份组",
    max_messages: int = 50000,
    custom_pie_slices: list[dict[str, Any]] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    channel_ids: list[str] | None = None,
    filename: str | None = None,
) -> dict[str, Any]:
    """结合本地量化统计、已回填的上下文证据链与 Agent 评审打分，生成单文件交互式 HTML 可视化审核报告。

    Args:
        user_id: 申请者 Discord User ID。
        verdict: 最终建议结论，如 '推荐通过'、'待观察'、'暂不建议通过'。
        overall_score: 综合得分（0~100）。
        dimensions: 五维评分字典，键名必须包含：
            - effective_qa: {"score": 0-100, "reason": "..."}  (有效答疑)
            - technical_accuracy: {"score": 0-100, "reason": "..."}  (技术准确性)
            - attitude_patience: {"score": 0-100, "reason": "..."}  (态度耐心)
            - problem_closure: {"score": 0-100, "reason": "..."}  (解决问题闭环)
            - water_ratio_control: {"score": 0-100, "reason": "..."}  (水群比例控制)
        summary: 综合文字评语（2~5 句话，客观有据）。
        bonuses: 加分项列表，每项形如 {"label": "图文耐心教学", "points": 5, "detail": "..."}。
        penalties: 扣分项/风险项列表，每项形如 {"label": "疑似纯复制AI未核验", "points": -5, "detail": "..."}。
        evidence_cases: 精选证据链列表，每项只需提供：
            {"message_id": "...", "case_type": "high_quality|closure|risk|blind_sample", "title": "...", "ai_note": "..."}。
            服务端会自动从本地数据库填充原提问、申请者原文、后续跟进和 Discord 跳转链接，确保 100% 真实无幻觉！
        role_target: 申请的目标身份组名称（默认 '类脑答疑身份组'）。
        start_date: 可选统计起始时间（需与审核范围一致）。
        end_date: 可选统计结束时间。
        channel_ids: 可选频道 ID 列表。
        filename: 可选自定义导出 HTML 文件名。
    """
    uid = str(user_id).strip()
    cids = _resolve_channels(channel_ids)
    min_id, max_id, _, _ = _resolve_time_bounds(start_date, end_date)
    raw_msgs = _db.get_user_messages(
        uid, channel_ids=cids, min_id=min_id, max_id=max_id
    )[: (50000 if int(max_messages) <= 0 else min(int(max_messages), 50000))]
    if not raw_msgs:
        return {"error": f"本地缓存中暂无用户 {uid} 的记录，请先调用 fetch_applicant_history。"}

    ch_map = _db.get_channel_map()
    annotated = annotate_messages(raw_msgs, _settings, ch_map)
    annotated_by_id = {m["id"]: m for m in annotated}
    user_info = _db.get_user_info(uid)
    metrics = compute_applicant_metrics(annotated, _settings, user_info)

    # Check if AI semantic classification exists in SQLite for these messages
    schema = _db.get_classification_schema(uid)
    ai_labels_map = _db.get_ai_labels_map(uid, [m["id"] for m in raw_msgs]) if schema else {}
    schema_by_code = {c["code"]: c for c in (schema or [])}
    ai_summary: dict[str, Any] | None = None
    pie_distribution: list[dict[str, Any]] | None = None
    classification_source = "本地启发式初筛"

    if schema and ai_labels_map:
        ai_summary = summarize_ai_classification(raw_msgs, schema, ai_labels_map, _settings)
        if ai_summary["labeled_count"] > 0:
            pie_distribution = ai_summary["pie_distribution"]
            classification_source = f"AI 语义精标 ({ai_summary['labeled_count']}/{ai_summary['total_in_scope']})"
            # Override overview headline KPIs with AI-verified exact counts!
            ov = metrics["overview"]
            ov["effective_qa_count"] = ai_summary["effective_qa_count"]
            ov["effective_qa_rate_pct"] = ai_summary["effective_qa_rate_pct"]
            ov["banter_water_count"] = ai_summary["water_count"]
            ov["water_ratio_pct"] = ai_summary["water_ratio_pct"]
            ov["asking_question_count"] = ai_summary["question_count"]
            ov["invalid_reply_count"] = ai_summary["invalid_count"]
            metrics["ai_classification"] = ai_summary

    if custom_pie_slices:
        total_custom = max(1, sum(int(s.get("val", s.get("count", 0)) or 0) for s in custom_pie_slices))
        palette = ["#6366f1", "#38bdf8", "#10b981", "#8b5cf6", "#06b6d4", "#a78bfa", "#f43f5e", "#f59e0b"]
        pie_distribution = []
        for idx, s in enumerate(custom_pie_slices):
            v = int(s.get("val", s.get("count", 0)) or 0)
            pie_distribution.append(
                {
                    "code": str(s.get("code") or f"c{idx}"),
                    "label": str(s.get("label") or f"分类{idx+1}"),
                    "kind": str(s.get("kind") or "effective_qa"),
                    "color": str(s.get("color") or palette[idx % len(palette)]),
                    "val": v,
                    "pct": round(v / total_custom * 100, 1),
                }
            )
        classification_source = "AI 自定义分布"

    # Enrich evidence cases automatically from SQLite & hydrated contexts
    enriched_cases: list[dict[str, Any]] = []
    for c in evidence_cases or []:
        mid = str(c.get("message_id") or "").strip()
        bundle = _db.get_hydrated_context_bundle(mid) if mid else None
        ann_msg = annotated_by_id.get(mid)

        q_msg = None
        before_msgs: list[dict[str, Any]] = []
        followup_msgs: list[dict[str, Any]] = []
        app_msg: dict[str, Any] = {}
        jump_url = c.get("jump_url")

        if bundle:
            target = bundle["target"]
            target_int = target["id_int"]
            ref_msg = bundle.get("referenced_message")
            ref_id = ref_msg["id"] if ref_msg else None
            q_msg = _format_context_msg(ref_msg) if ref_msg else None
            before_msgs = [
                _format_context_msg(m)
                for m in bundle["around_messages"]
                if m["id_int"] < target_int and m["id"] != ref_id
            ][-3:]
            followup_msgs = [
                _format_context_msg(m)
                for m in bundle["around_messages"]
                if m["id_int"] > target_int
            ][:4]
            app_msg = _format_context_msg(target)
            jump_url = app_msg["jump_url"]
        elif ann_msg:
            app_msg = _format_context_msg(ann_msg)
            jump_url = ann_msg.get("jump_url")

        enriched_cases.append(
            {
                "message_id": mid,
                "case_type": c.get("case_type") or "high_quality",
                "title": c.get("title") or "答疑证据案例",
                "ai_note": c.get("ai_note") or "",
                "jump_url": jump_url,
                "question_message": q_msg,
                "before_messages": before_msgs,
                "applicant_message": app_msg,
                "followup_messages": followup_msgs,
            }
        )

    # Export up to 180 diverse sample messages into the interactive browser table
    # Combine top substantive, risk-flagged, and recent messages without duplicates
    browser_samples: list[dict[str, Any]] = []
    seen_s: set[str] = set()
    for pool in (
        [m for m in annotated if m.get("signals")],
        sorted(
            [m for m in annotated if m["category"] == "substantive_qa"],
            key=lambda x: x["qa_priority_score"],
            reverse=True,
        )[:90],
        annotated[:90],
    ):
        for m in pool:
            if m["id"] in seen_s:
                continue
            seen_s.add(m["id"])
            view = compact_message_view(m, max_chars=500)
            ai_lbl = ai_labels_map.get(m["id"])
            if ai_lbl and ai_lbl["code"] in schema_by_code:
                cmeta = schema_by_code[ai_lbl["code"]]
                view["category"] = cmeta["code"]
                view["category_label"] = cmeta["label"]
                view["category_color"] = cmeta["color"]
                view["category_kind"] = cmeta["kind"]
                if ai_lbl.get("note"):
                    view["ai_note"] = ai_lbl["note"]
            browser_samples.append(view)
            if len(browser_samples) >= 180:
                break
        if len(browser_samples) >= 180:
            break

    payload: dict[str, Any] = {
        "applicant": metrics["applicant"],
        "metrics": metrics,
        "classification_source": classification_source,
        "pie_distribution": pie_distribution,
        "evaluation": {
            "role_target": role_target,
            "verdict": verdict,
            "overall_score": round(float(overall_score), 1),
            "dimensions": dimensions,
            "bonuses": bonuses or [],
            "penalties": penalties or [],
            "summary": summary,
        },
        "evidence_cases": enriched_cases,
        "sample_messages": browser_samples,
    }

    report_path = write_visual_report(payload, _settings, filename=filename)
    report_id = report_path.stem
    _db.save_audit_report(
        report_id=report_id,
        user_id=uid,
        applicant_name=metrics["applicant"].get("display_name") or uid,
        verdict=verdict,
        overall_score=float(overall_score),
        report_path=str(report_path),
        payload=payload,
    )

    file_uri = report_path.resolve().as_uri()
    return {
        "report_id": report_id,
        "report_path": str(report_path.resolve()),
        "report_uri": file_uri,
        "verdict": verdict,
        "overall_score": round(float(overall_score), 1),
        "evidence_cases_included": len(enriched_cases),
        "sample_messages_embedded": len(browser_samples),
        "discord_markdown": build_discord_markdown_summary(payload),
    }


@mcp.resource("rubric://default", name="答疑身份组审核评分标准", mime_type="text/markdown")
def read_default_rubric() -> str:
    """读取项目内置或用户自定义的身份组审核评分细则（rubric.md）。"""
    from pathlib import Path as _Path

    candidates = [
        _settings.project_root / "skills" / "discord-qa-auditor" / "references" / "rubric.md",
        _Path(__file__).resolve().parent / "default_rubric.md",
    ]
    for p in candidates:
        if p.exists():
            return p.read_text(encoding="utf-8")
    return "未找到 rubric.md，请检查 skills/discord-qa-auditor/references/rubric.md。"


@mcp.prompt(name="audit_applicant", title="盾构审核指定用户的答疑身份组申请")
def audit_applicant_prompt(
    user_id: str,
    date_range: str = "默认全量历史记录",
    role_target: str = "类脑答疑身份组",
) -> str:
    """生成可直接发给 Agent 的标准答疑盾构审核提示词。"""
    return (
        f"请对 Discord 用户 `{user_id}` 执行一次完整的「{role_target}」答疑盾构审核（范围：{date_range}）。\n"
        "请严格按以下流程执行：\n"
        "1. 调用 `probe_applicant` 探测发言规模，再调用 `fetch_applicant_history` 抓取入库（后台运行时轮询 `check_fetch_status`）。\n"
        "2. 速览样本判断是否需补充 1~2 个专属特长类，调用 `init_ai_classification(batch_size=200, auto_tag_pure_emoji=True)` 锁定分类表。\n"
        "3. 按 200 条/批调用 `get_classification_batch` + `submit_classification_batch` 完成 100% AI 语义分类（确保 missing_in_batch_count=0），再调用 `get_ai_classification_summary` 读取 Python 精确汇总与高光/风险样本。\n"
        "4. 挑选 8~12 条覆盖核心技术、多轮闭环、风险/敷衍嫌疑、随机日常的消息，调用 `hydrate_qa_context` 回填原提问与后续反馈。\n"
        "5. 对照五维标准（有效答疑30%、技术准确性25%、解决问题闭环20%、态度耐心15%、水群比例控制10%）与加减分项（核查纯复制AI/机械搬运/脾气差）打分。\n"
        "6. 调用 `generate_visual_report` 生成含 AI 语义分类饼状图的单页极简 HTML 报告，并输出结论与 Discord 审核评语。"
    )


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
