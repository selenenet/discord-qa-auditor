from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from .config import Settings

ProgressCallback = Callable[[int, int, int | None, str], Awaitable[None] | None]


class GatewayError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass
class SearchBatchResult:
    messages: list[dict[str, Any]] = field(default_factory=list)
    threads: list[dict[str, Any]] = field(default_factory=list)
    total_results: int | None = None
    partial: bool = False
    error_code: str | None = None
    windows_executed: int = 0


def estimate_search_seconds(target_count: int) -> int:
    """Rough ETA based on observed gateway limits: ~1350 initial burst, then ~25 msgs / 6s."""
    if target_count <= 0:
        return 0
    if target_count <= 25:
        return 2
    if target_count <= 1350:
        return max(3, int(math.ceil(target_count / 60.0)))
    overflow = target_count - 1350
    return 25 + int(math.ceil(overflow / 25.0)) * 6


def _extract_search_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw_groups = payload.get("messages") or []
    out: list[dict[str, Any]] = []
    for group in raw_groups:
        if isinstance(group, list) and group:
            chosen = next(
                (m for m in group if isinstance(m, dict) and m.get("hit")),
                group[0],
            )
            if isinstance(chosen, dict):
                out.append(chosen)
        elif isinstance(group, dict):
            out.append(group)
    return out


class DiscordGatewayClient:
    """Async client for Discord v10 read-only message gateway."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Strict 1-concurrency policy: at most 1 HTTP request in flight & 1 active Batch job at a time
        self._http_sem = asyncio.Semaphore(1)
        self._batch_job_lock = asyncio.Lock()
        self._client: httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        if not self.settings.gateway_url:
            raise GatewayError("DISCORD_GATEWAY_URL 未配置，请在 .env 或 MCP 环境变量中设置网关地址。")
        if not self.settings.gateway_token:
            raise GatewayError("DISCORD_GATEWAY_TOKEN 未配置，请在 .env 或 MCP 环境变量中设置。")
        if not self.settings.guild_id:
            raise GatewayError("DISCORD_GUILD_ID 未配置，请在 .env 或 MCP 环境变量中设置服务器 Guild ID。")
        return {
            "Authorization": f"Bot {self.settings.gateway_token}",
            "Accept": "application/json",
            "User-Agent": "discord-qa-auditor/0.1",
        }

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.settings.gateway_url,
                headers=self._headers(),
                timeout=httpx.Timeout(connect=15.0, read=95.0, write=15.0, pool=30.0),
                follow_redirects=False,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def _request_with_retry(
        self,
        url: str,
        params: list[tuple[str, str]] | None = None,
        *,
        is_batch: bool = False,
        max_retries: int = 5,
    ) -> httpx.Response:
        client = await self._get_client()

        for attempt in range(max_retries):
            async with self._http_sem:
                resp = await client.get(url, params=params)

            if resp.status_code == 429:
                retry_after = 2.0
                if "retry-after" in resp.headers:
                    try:
                        retry_after = float(resp.headers["retry-after"])
                    except ValueError:
                        pass
                else:
                    try:
                        body = resp.json()
                        if isinstance(body, dict) and "retry_after" in body:
                            retry_after = float(body["retry_after"])
                    except Exception:
                        pass
                await asyncio.sleep(min(max(retry_after, 0.5), 30.0))
                continue

            if resp.status_code == 202 and not is_batch:
                # Upstream deep index pending
                retry_after = 3.0
                try:
                    body = resp.json()
                    if isinstance(body, dict) and "retry_after" in body:
                        retry_after = float(body["retry_after"])
                except Exception:
                    pass
                await asyncio.sleep(min(max(retry_after, 1.0), 15.0))
                continue

            if resp.status_code in (502, 503, 504) and attempt < max_retries - 1:
                await asyncio.sleep(2.0 * (attempt + 1))
                continue

            return resp

        return resp

    def _build_search_params(
        self,
        *,
        author_id: str,
        channel_ids: list[str],
        limit: int | None = None,
        total_limit: int | None = None,
        min_id: str | None = None,
        max_id: str | None = None,
        content: str | None = None,
        sort_by: str = "timestamp",
        sort_order: str = "desc",
    ) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = []
        for cid in channel_ids:
            params.append(("channel_id", str(cid)))
        params.append(("author_id", str(author_id)))
        # Mandatory for age-restricted Q&A channels to avoid 403 / 50001
        params.append(("include_nsfw", "true"))
        params.append(("sort_by", sort_by))
        params.append(("sort_order", sort_order))
        if limit is not None:
            params.append(("limit", str(limit)))
        if total_limit is not None:
            params.append(("total_limit", str(total_limit)))
        if min_id:
            params.append(("min_id", str(min_id)))
        if max_id:
            params.append(("max_id", str(max_id)))
        if content:
            params.append(("content", content))
        return params

    async def probe_user_search(
        self,
        *,
        author_id: str,
        channel_ids: list[str],
        min_id: str | None = None,
        max_id: str | None = None,
    ) -> dict[str, Any]:
        """Fast limit=1 probe to inspect total_results and latest message."""
        url = f"/api/v10/guilds/{self.settings.guild_id}/messages/search"
        params = self._build_search_params(
            author_id=author_id,
            channel_ids=channel_ids,
            limit=1,
            min_id=min_id,
            max_id=max_id,
        )
        resp = await self._request_with_retry(url, params=params, is_batch=False)
        if resp.status_code != 200:
            raise GatewayError(
                f"Search probe failed ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
                code=resp.headers.get("X-Proxy-Error-Code"),
            )
        data = resp.json()
        msgs = _extract_search_messages(data)
        total = int(data.get("total_results", 0) or 0)
        latest = msgs[0] if msgs else None
        return {
            "total_results": total,
            "doing_deep_historical_index": bool(data.get("doing_deep_historical_index")),
            "latest_message": latest,
            "threads": data.get("threads") or [],
            "estimated_seconds_all": estimate_search_seconds(total),
            "estimated_seconds_burst_1350": estimate_search_seconds(min(total, 1350)),
        }

    async def _run_single_search_batch_window(
        self,
        *,
        author_id: str,
        channel_ids: list[str],
        window_limit: int,
        min_id: str | None,
        max_id: str | None,
        already_retrieved: int,
        overall_requested: int,
        progress_cb: ProgressCallback | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int | None, bool, str | None]:
        url = f"/api/v10/guilds/{self.settings.guild_id}/messages/search"
        params = self._build_search_params(
            author_id=author_id,
            channel_ids=channel_ids,
            total_limit=window_limit,
            min_id=min_id,
            max_id=max_id,
        )
        resp = await self._request_with_retry(url, params=params, is_batch=True)
        if resp.status_code not in (200, 202):
            raise GatewayError(
                f"Search batch failed ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
                code=resp.headers.get("X-Proxy-Error-Code"),
            )

        location = resp.headers.get("Location") or resp.headers.get("location")
        if location and "/batch/" in location:
            batch_path = location.strip()
            # Poll until finished
            while True:
                if progress_cb:
                    eta_hdr = resp.headers.get("X-Proxy-ETA")
                    ret_hdr = resp.headers.get("X-Proxy-Retrieved")
                    eta_val = int(eta_hdr) if eta_hdr and eta_hdr.isdigit() else None
                    ret_val = int(ret_hdr) if ret_hdr and ret_hdr.isdigit() else 0
                    maybe = progress_cb(
                        already_retrieved + ret_val,
                        overall_requested,
                        eta_val,
                        f"远端 Batch 抓取中 ({batch_path.rsplit('/', 1)[-1][:8]})",
                    )
                    if asyncio.iscoroutine(maybe):
                        await maybe

                # Adaptive poll sleep
                sleep_s = 2.5
                eta_hdr = resp.headers.get("X-Proxy-ETA")
                if eta_hdr and eta_hdr.isdigit():
                    eta_i = int(eta_hdr)
                    if eta_i > 60:
                        sleep_s = 5.0
                    elif eta_i > 20:
                        sleep_s = 3.5
                await asyncio.sleep(sleep_s)

                poll_resp = await self._request_with_retry(batch_path, is_batch=True)
                if poll_resp.status_code == 202:
                    resp = poll_resp
                    try:
                        pjson = poll_resp.json()
                    except Exception:
                        pjson = {}
                    if progress_cb:
                        maybe = progress_cb(
                            already_retrieved + int(pjson.get("retrieved", 0) or 0),
                            overall_requested,
                            pjson.get("eta_seconds"),
                            "远端 Batch 执行中",
                        )
                        if asyncio.iscoroutine(maybe):
                            await maybe
                    continue

                if poll_resp.status_code == 200:
                    resp = poll_resp
                    break

                raise GatewayError(
                    f"Batch poll failed ({poll_resp.status_code}): {poll_resp.text[:300]}",
                    status_code=poll_resp.status_code,
                    code=poll_resp.headers.get("X-Proxy-Error-Code"),
                )

        # Completed (either sync or after polling)
        partial = (resp.headers.get("X-Proxy-Partial") or "").lower() == "true"
        err_code = resp.headers.get("X-Proxy-Error-Code")
        data = resp.json()
        if not isinstance(data, dict):
            raise GatewayError(f"Unexpected batch result shape: {str(data)[:200]}")

        msgs = _extract_search_messages(data)
        threads = data.get("threads") or []
        total_results = data.get("total_results")
        return msgs, threads, total_results, partial, err_code

    async def fetch_user_messages_batch(
        self,
        *,
        author_id: str,
        channel_ids: list[str],
        total_limit: int = 50000,
        min_id: str | None = None,
        max_id: str | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> SearchBatchResult:
        """Fetch applicant messages via Search Batch (strict 1-job concurrency), auto-chaining past 9975 offset cap."""
        if self._batch_job_lock.locked() and progress_cb:
            maybe = progress_cb(
                0,
                total_limit,
                None,
                "排队等待前序抓取任务完成（严格 1 并发）...",
            )
            if asyncio.iscoroutine(maybe):
                await maybe

        async with self._batch_job_lock:
            return await self._fetch_user_messages_batch_locked(
                author_id=author_id,
                channel_ids=channel_ids,
                total_limit=total_limit,
                min_id=min_id,
                max_id=max_id,
                progress_cb=progress_cb,
            )

    async def _fetch_user_messages_batch_locked(
        self,
        *,
        author_id: str,
        channel_ids: list[str],
        total_limit: int,
        min_id: str | None,
        max_id: str | None,
        progress_cb: ProgressCallback | None,
    ) -> SearchBatchResult:
        result = SearchBatchResult()
        seen_ids: set[str] = set()
        thread_by_id: dict[str, dict[str, Any]] = {}
        current_max_id = max_id

        # Discord search offset max is 9975 (+25 = 10000); keep each window <= 9500 for clean paging
        max_window = 9500
        remaining = max(1, int(total_limit))

        while remaining > 0:
            window_req = min(remaining, max_window)
            msgs, threads, total_res, partial, err_code = (
                await self._run_single_search_batch_window(
                    author_id=author_id,
                    channel_ids=channel_ids,
                    window_limit=window_req,
                    min_id=min_id,
                    max_id=current_max_id,
                    already_retrieved=len(result.messages),
                    overall_requested=total_limit,
                    progress_cb=progress_cb,
                )
            )
            result.windows_executed += 1
            if result.total_results is None and total_res is not None:
                result.total_results = int(total_res)

            for th in threads:
                if isinstance(th, dict) and th.get("id"):
                    thread_by_id[str(th["id"])] = th

            added_in_window = 0
            oldest_int: int | None = None
            for m in msgs:
                mid = str(m.get("id", ""))
                if not mid or mid in seen_ids:
                    continue
                seen_ids.add(mid)
                result.messages.append(m)
                added_in_window += 1
                try:
                    mi = int(mid)
                    if oldest_int is None or mi < oldest_int:
                        oldest_int = mi
                except ValueError:
                    pass

            if progress_cb:
                maybe = progress_cb(
                    len(result.messages),
                    total_limit,
                    0 if len(result.messages) >= total_limit else None,
                    f"第 {result.windows_executed} 窗口完成，已落盘 {len(result.messages)} 条",
                )
                if asyncio.iscoroutine(maybe):
                    await maybe

            remaining = total_limit - len(result.messages)

            if partial and err_code != "batch_search_offset_limit":
                result.partial = True
                result.error_code = err_code
                break

            if added_in_window == 0 or oldest_int is None:
                break

            # If we got fewer than requested and didn't hit offset cap, history ended
            if len(msgs) < window_req and err_code != "batch_search_offset_limit":
                break

            # Advance window backward past oldest seen snowflake
            next_max = oldest_int - 1
            if min_id and next_max < int(min_id):
                break
            current_max_id = str(next_max)

        result.threads = list(thread_by_id.values())
        return result

    async def fetch_single_message(
        self, channel_id: str, message_id: str
    ) -> dict[str, Any] | None:
        url = f"/api/v10/channels/{channel_id}/messages/{message_id}"
        resp = await self._request_with_retry(url, is_batch=False)
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, dict) else None
        if resp.status_code in (403, 404):
            return None
        raise GatewayError(
            f"Fetch message failed ({resp.status_code}): {resp.text[:200]}",
            status_code=resp.status_code,
            code=resp.headers.get("X-Proxy-Error-Code"),
        )

    async def fetch_messages_around(
        self, channel_id: str, message_id: str, limit: int = 12
    ) -> list[dict[str, Any]]:
        clamped = max(1, min(int(limit), 50))
        url = f"/api/v10/channels/{channel_id}/messages"
        params = [("around", str(message_id)), ("limit", str(clamped))]
        resp = await self._request_with_retry(url, params=params, is_batch=False)
        if resp.status_code == 200:
            data = resp.json()
            return [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []
        if resp.status_code in (403, 404):
            return []
        raise GatewayError(
            f"Fetch around messages failed ({resp.status_code}): {resp.text[:200]}",
            status_code=resp.status_code,
            code=resp.headers.get("X-Proxy-Error-Code"),
        )
