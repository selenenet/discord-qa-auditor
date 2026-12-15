from __future__ import annotations

import inspect
import json
import re
import tempfile
import unittest
from pathlib import Path

from discord_qa_auditor.classifier import (
    build_classification_schema,
    summarize_ai_classification,
)
from discord_qa_auditor.config import Settings
from discord_qa_auditor.db import AuditDB
from discord_qa_auditor.gateway import DiscordGatewayClient
from discord_qa_auditor.report import render_report_html
import discord_qa_auditor.server as srv


class AuditorFixesTest(unittest.TestCase):
    def _dummy_settings(self, tmp_dir: Path) -> Settings:
        return Settings(
            project_root=tmp_dir,
            gateway_url="https://example.invalid",
            gateway_token="test-token",
            guild_id="1134557553011998840",
            channels={"1337107956499615744": "类脑答疑区"},
            timezone_offset=8,
        )

    def test_full_history_defaults_everywhere(self) -> None:
        """All tools and gateway methods must default to full-history (50000), never 1350."""
        self.assertEqual(
            inspect.signature(DiscordGatewayClient.fetch_user_messages_batch)
            .parameters["total_limit"]
            .default,
            50000,
        )
        for fn in (
            srv.fetch_applicant_history,
            srv.init_ai_classification,
            srv.get_ai_classification_summary,
            srv.generate_visual_report,
        ):
            self.assertEqual(
                inspect.signature(fn).parameters["max_messages"].default,
                50000,
                f"{fn.__name__} did not default max_messages to 50000",
            )
        self.assertEqual(
            inspect.signature(srv.audit_applicant_prompt)
            .parameters["date_range"]
            .default,
            "默认全量历史记录",
        )

    def test_probe_context_only_does_not_create_watermark_gap(self) -> None:
        """Probing latest message with is_context_only=True must not advance primary newest_id."""
        with tempfile.TemporaryDirectory() as td:
            db = AuditDB(Path(td) / "test.db")
            # Primary history fetched up to message 2000
            db.upsert_messages(
                [
                    {
                        "id": "1000",
                        "channel_id": "1337107956499615744",
                        "timestamp": "2026-12-01T00:00:00+00:00",
                        "content": "older qa",
                        "author": {"id": "42", "username": "alice"},
                    },
                    {
                        "id": "2000",
                        "channel_id": "1337107956499615744",
                        "timestamp": "2026-12-10T00:00:00+00:00",
                        "content": "newer qa",
                        "author": {"id": "42", "username": "alice"},
                    },
                ],
                is_context_only=False,
            )
            # Later probe sees message 3000 (leaving 2001..2999 unfetched)
            db.upsert_messages(
                [
                    {
                        "id": "3000",
                        "channel_id": "1337107956499615744",
                        "timestamp": "2026-12-15T00:00:00+00:00",
                        "content": "latest probed message",
                        "author": {"id": "42", "username": "alice_renamed"},
                    }
                ],
                is_context_only=True,
            )
            summary = db.get_user_cache_summary("42", channel_ids=["1337107956499615744"])
            self.assertEqual(summary["cached_count"], 2)
            self.assertEqual(summary["newest_id"], "2000")
            self.assertEqual(summary["oldest_id"], "1000")
            self.assertEqual(db.get_user_info("42")["username"], "alice_renamed")

    def test_range_note_dedup_and_invalid_priority(self) -> None:
        """Multi-turn range notes must not push invalid items out of notable_or_invalid_messages."""
        with tempfile.TemporaryDirectory() as td:
            settings = self._dummy_settings(Path(td))
            schema = build_classification_schema()
            messages = []
            labels_map = {}
            # 45 messages on the same day sharing a single multi-turn note, with an emoji interleaved
            for i in range(100, 55, -1):
                mid = str(i)
                messages.append(
                    {
                        "id": mid,
                        "timestamp": "2026-12-12T04:00:00+00:00",
                        "content": f"turn {i}",
                    }
                )
                if i == 80:
                    labels_map[mid] = {"code": "water", "is_auto_emoji": True, "note": None}
                else:
                    labels_map[mid] = {
                        "code": "preset",
                        "is_auto_emoji": False,
                        "note": "多轮实测排查",
                    }
            # An older invalid message that used to be pushed past [:40]
            messages.append(
                {
                    "id": "10",
                    "timestamp": "2026-12-01T04:00:00+00:00",
                    "content": "回去看教程",
                }
            )
            labels_map["10"] = {"code": "invalid", "is_auto_emoji": False, "note": "略简短"}

            summary = summarize_ai_classification(messages, schema, labels_map, settings)
            items = summary["notable_or_invalid_messages"]
            self.assertEqual(items[0]["message_id"], "10")
            self.assertEqual(items[0]["category_code"], "invalid")
            # All 44 same-day identical notes collapse to 1 entry -> total 2 items
            self.assertEqual(len(items), 2)

    def test_report_html_escapes_html_comments_as_valid_json(self) -> None:
        """Messages containing <!--</think>--> or </script> must produce valid RFC 8259 JSON."""
        html = render_report_html(
            {
                "applicant": {"user_id": "1", "display_name": "tester"},
                "evaluation": {"verdict": "推荐通过", "overall_score": 98.0},
                "tricky": "</think_nya><!--</think>--></script>&test",
            }
        )
        m = re.search(
            r'<script id="report-data" type="application/json">(.*?)</script>',
            html,
            flags=re.S,
        )
        self.assertIsNotNone(m)
        parsed = json.loads(m.group(1))
        self.assertEqual(parsed["tricky"], "</think_nya><!--</think>--></script>&test")

    def test_strict_single_concurrency_gateway(self) -> None:
        """Gateway client must enforce strict 1 HTTP concurrency and 1 active Batch job lock."""
        import asyncio
        from discord_qa_auditor.gateway import SearchBatchResult

        with tempfile.TemporaryDirectory() as td:
            gw = DiscordGatewayClient(self._dummy_settings(Path(td)))
            self.assertEqual(gw._http_sem._value, 1)

            active = 0
            max_concurrent = 0

            async def fake_locked(**kwargs):
                nonlocal active, max_concurrent
                active += 1
                max_concurrent = max(max_concurrent, active)
                await asyncio.sleep(0.02)
                active -= 1
                return SearchBatchResult()

            gw._fetch_user_messages_batch_locked = fake_locked  # type: ignore[method-assign]

            async def run_two():
                await asyncio.gather(
                    gw.fetch_user_messages_batch(author_id="1", channel_ids=["10"]),
                    gw.fetch_user_messages_batch(author_id="2", channel_ids=["10"]),
                )

            asyncio.run(run_two())
            self.assertEqual(max_concurrent, 1)


if __name__ == "__main__":
    unittest.main()
