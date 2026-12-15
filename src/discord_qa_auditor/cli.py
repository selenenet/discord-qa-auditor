from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from .analyzer import annotate_messages, compute_applicant_metrics, sample_messages
from .config import load_settings
from .db import AuditDB
from .gateway import DiscordGatewayClient
from .report import write_visual_report
from .snowflake import parse_date_bound


async def _run(args: argparse.Namespace) -> None:
    settings = load_settings()
    db = AuditDB(settings.db_path)
    gw = DiscordGatewayClient(settings)
    cids = args.channels.split(",") if args.channels else settings.default_channel_ids
    _, min_id = parse_date_bound(args.start, is_end=False, tz_offset=settings.timezone_offset)
    _, max_id = parse_date_bound(args.end, is_end=True, tz_offset=settings.timezone_offset)

    try:
        if args.cmd == "probe":
            res = await gw.probe_user_search(
                author_id=args.user_id, channel_ids=cids, min_id=min_id, max_id=max_id
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "fetch":
            async def cb(ret: int, req: int, eta: int | None, note: str) -> None:
                print(f"[progress] {ret}/{req} eta={eta}s | {note}", file=sys.stderr)

            res = await gw.fetch_user_messages_batch(
                author_id=args.user_id,
                channel_ids=cids,
                total_limit=args.limit,
                min_id=min_id,
                max_id=max_id,
                progress_cb=cb,
            )
            if res.threads:
                db.upsert_channels(res.threads)
            tmap = {
                str(t["id"]): str(t["parent_id"])
                for t in res.threads
                if t.get("id") and t.get("parent_id")
            }
            n = db.upsert_messages(res.messages, is_context_only=False, thread_parent_map=tmap)
            print(
                json.dumps(
                    {
                        "stored": n,
                        "total_results": res.total_results,
                        "partial": res.partial,
                        "error_code": res.error_code,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        elif args.cmd == "metrics":
            msgs = db.get_user_messages(args.user_id, channel_ids=cids, min_id=min_id, max_id=max_id)
            ann = annotate_messages(msgs, settings, db.get_channel_map())
            m = compute_applicant_metrics(ann, settings, db.get_user_info(args.user_id))
            print(json.dumps(m, ensure_ascii=False, indent=2))
        elif args.cmd == "sample":
            msgs = db.get_user_messages(args.user_id, channel_ids=cids, min_id=min_id, max_id=max_id)
            ann = annotate_messages(msgs, settings, db.get_channel_map())
            s = sample_messages(ann, mode=args.mode, limit=args.limit)
            print(json.dumps(s, ensure_ascii=False, indent=2))
    finally:
        await gw.close()


def main() -> None:
    p = argparse.ArgumentParser(prog="discord-qa-cli")
    sub = p.add_subparsers(dest="cmd", required=True)

    for name in ("probe", "fetch", "metrics", "sample"):
        sp = sub.add_parser(name)
        sp.add_argument("user_id")
        sp.add_argument("--channels", default=None)
        sp.add_argument("--start", default=None)
        sp.add_argument("--end", default=None)
        if name == "fetch":
            sp.add_argument("--limit", type=int, default=50000)
        if name == "sample":
            sp.add_argument("--mode", default="balanced_audit")
            sp.add_argument("--limit", type=int, default=20)

    args = p.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
