"""brief_bridge 单元测试：采集链路 → 智慧情报系统桥接层。无网络。

运行：python -m unittest tests.test_brief_bridge
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from backend.intelligence.brief_bridge import (  # noqa: E402
    classify_source_type,
    normalize_evidence_items,
    run_intelligence_brief_pipeline,
)
from backend.services.intelligence_center_service import (  # noqa: E402
    generate_intelligence_brief,
)

NOW = datetime.now(timezone.utc)


def make_record(url: str, title: str, summary: str, domain: str = "example.com"):
    return {
        "item": {
            "url": url,
            "title": title,
            "summary": summary,
            "published_at": None,
            "source_id": "rss:test",
            "source_tier": "rss",
            "domain": domain,
            "language": "english",
            "extra": {},
        },
        "provenance": {
            "source_tier": "rss",
            "fetch_url": url,
            "robots_decision": "allow",
            "fetched_at": NOW.isoformat(),
        },
    }


class FakePlanner:
    """替代 EvidencePlannerAgent：输出与真实 task_3 同构的 query_plan。"""

    def __init__(self, rss_query="Kazakhstan mining"):
        self.rss_query = rss_query
        self.calls = []

    async def execute_async(self, input_data, org_id):
        self.calls.append(input_data)
        return {
            "country": "Kazakhstan",
            "rss_query": self.rss_query,
            "required_sources": ["government project page"],
            "search_queries": [self.rss_query, f"{self.rss_query} tender"],
            "query_plan": [
                {"text": self.rss_query, "intent": "anchor", "tier": 0},
                {"text": f"{self.rss_query} tender", "intent": "procurement", "tier": 2},
            ],
        }


class FakeCollector:
    """替代 CompliantCollectorAgent：返回预置采集条目，结构同 task_3b。"""

    def __init__(self, items, queries=None):
        self.items = items
        self.queries = queries or ["Kazakhstan mining"]
        self.calls = []

    async def execute_async(self, input_data, org_id):
        self.calls.append(input_data)
        return {
            "status": "collection_ready",
            "items": self.items,
            "item_count": len(self.items),
            "robots_denied": 0,
            "fallback_log": [],
            "collection_budget": {"max_queries": 3, "max_concurrency": 3},
            "executed_queries": self.queries,
            "required_sources": (input_data.get("prev_task_3") or {}).get("required_sources", []),
        }


class ClassifySourceTypeTests(unittest.TestCase):
    def test_gov_domain(self):
        self.assertEqual(classify_source_type("www.gov.kz"), "government")
        self.assertEqual(classify_source_type("primeminister.kz"), "government")

    def test_procurement_domain(self):
        self.assertEqual(classify_source_type("zakup.gov.kz"), "government")  # gov 优先
        self.assertEqual(classify_source_type("tender.example.com"), "procurement")

    def test_other_domain(self):
        self.assertEqual(classify_source_type("news.example.com"), "media")


class NormalizeEvidenceItemsTests(unittest.TestCase):
    def test_flat_item_fields(self):
        items, dropped = normalize_evidence_items(
            [make_record("https://a.gov.kz/p/1", "Port upgrade", "Kazakhstan port project", domain="a.gov.kz")]
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(dropped, [])
        row = items[0]
        self.assertEqual(row["url"], "https://a.gov.kz/p/1")
        self.assertEqual(row["title"], "Port upgrade")
        self.assertEqual(row["source_type"], "government")
        self.assertEqual(row["source_tier"], "rss")
        self.assertTrue(row["fetched_at"])

    def test_missing_url_dropped(self):
        rec = make_record("", "t", "s")
        rec["item"]["url"] = None
        items, dropped = normalize_evidence_items([rec])
        self.assertEqual(items, [])
        self.assertEqual(len(dropped), 1)
        self.assertIn("missing url", dropped[0])

    def test_empty_title_and_summary_dropped(self):
        items, dropped = normalize_evidence_items([make_record("https://x.com/1", "", "")])
        self.assertEqual(items, [])
        self.assertEqual(len(dropped), 1)

    def test_title_falls_back_to_url(self):
        items, _ = normalize_evidence_items([make_record("https://x.com/1", "", "has summary")])
        self.assertEqual(items[0]["title"], "https://x.com/1")

    def test_relevance_computed_from_query_terms(self):
        recs = [
            make_record("https://a.com/1", "Mining machinery expo", "dealers gather"),
            make_record("https://a.com/2", "Kazakhstan cinema", "entertainment news"),
        ]
        items, _ = normalize_evidence_items(recs, query="Kazakhstan mining machinery")
        by_url = {row["url"]: row for row in items}
        self.assertEqual(by_url["https://a.com/1"]["relevance"], 2)   # mining + machinery
        self.assertEqual(by_url["https://a.com/2"]["relevance"], 1)   # 仅 kazakhstan


class PipelineTests(unittest.TestCase):
    def _run(self, records, tmp: Path):
        return _run_pipeline(records, tmp)

    def test_pipeline_generates_brief_with_stats(self):
        records = [
            make_record("https://gov.kz/port", "Port upgrade plan", "tender announced", "gov.kz"),
            make_record("https://news.kz/mine", "Mining expansion", "new mine", "news.kz"),
        ]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old_brief_dir = _use_tmp_brief_dir(tmp)
            try:
                result = _run_pipeline(records, tmp)
            finally:
                _restore_brief_dir(old_brief_dir)
            self.assertTrue(result["ok"])
            self.assertEqual(result["collection"]["raw_count"], 2)
            self.assertEqual(result["collection"]["provenance_accepted"], 2)
            self.assertEqual(result["collection"]["brief_items"], 2)
            self.assertEqual(result["executed_queries"], ["Kazakhstan mining"])
            self.assertEqual(result["collection_budget"]["max_queries"], 3)
            self.assertTrue(Path(result["brief_path"]).exists())

    def test_pipeline_rejects_bad_provenance(self):
        bad = make_record("https://x.com/bad", "Bad", "no provenance")
        bad["provenance"] = {}  # 缺四要素
        records = [make_record("https://x.com/good", "Good", "ok"), bad]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old = _use_tmp_brief_dir(tmp)
            try:
                result = _run_pipeline(records, tmp)
            finally:
                _restore_brief_dir(old)
            self.assertEqual(result["collection"]["provenance_accepted"], 1)
            self.assertEqual(result["collection"]["provenance_rejected"], 1)
            self.assertEqual(result["collection"]["brief_items"], 1)

    def test_pipeline_requires_query(self):
        with self.assertRaises(ValueError):
            # 直接调用：query 为空应在采集前失败
            import asyncio

            asyncio.run(run_intelligence_brief_pipeline(""))

    def test_pipeline_passes_plan_to_collector(self):
        planner = FakePlanner()
        collector = FakeCollector([make_record("https://x.com/1", "T", "S")])
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old = _use_tmp_brief_dir(tmp)
            try:
                import asyncio

                asyncio.run(
                    run_intelligence_brief_pipeline(
                        "Kazakhstan mining", planner=planner, collector=collector
                    )
                )
            finally:
                _restore_brief_dir(old)
        self.assertEqual(len(planner.calls), 1)
        self.assertEqual(len(collector.calls), 1)
        prev = collector.calls[0].get("prev_task_3") or {}
        self.assertEqual(prev.get("rss_query"), "Kazakhstan mining")
        self.assertTrue(prev.get("query_plan"))


class BriefEvidenceDisplayTests(unittest.TestCase):
    """简报在有证据但未达 watchlist 门槛时，必须如实列出证据而不是提示为空。"""

    def test_brief_lists_evidence_below_threshold(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old = _use_tmp_brief_dir(tmp)
            try:
                brief = generate_intelligence_brief(
                    "mining", ["Kazakhstan"], ["mining"],
                    [make_record("https://news.kz/mine", "Mining expansion", "new mine capacity", "news.kz")],
                )
            finally:
                _restore_brief_dir(old)
            self.assertIn("Collected evidence", brief["content"])
            self.assertNotIn("No evidence items attached yet", brief["content"])

    def test_brief_empty_hint_only_when_no_items(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old = _use_tmp_brief_dir(tmp)
            try:
                brief = generate_intelligence_brief("mining", ["Kazakhstan"], ["mining"], [])
            finally:
                _restore_brief_dir(old)
            self.assertIn("No evidence items attached yet", brief["content"])


def _run_pipeline(records, tmp):
    import asyncio

    return asyncio.run(
        run_intelligence_brief_pipeline(
            "Kazakhstan mining",
            topics="mining",
            countries=["Kazakhstan"],
            industries=["mining"],
            planner=FakePlanner(),
            collector=FakeCollector(records),
        )
    )


def _use_tmp_brief_dir(tmp: Path):
    """把简报落盘目录与关键词库指到临时目录，避免污染仓库数据。"""
    import os

    old = (
        os.environ.get("V11_INTELLIGENCE_BRIEF_DIR"),
        os.environ.get("V11_KEYWORD_BANK_PATH"),
    )
    os.environ["V11_INTELLIGENCE_BRIEF_DIR"] = str(tmp / "briefs")
    os.environ["V11_KEYWORD_BANK_PATH"] = str(tmp / "keyword_bank.json")
    return old


def _restore_brief_dir(old):
    import os

    brief_dir, bank = old
    if brief_dir is None:
        os.environ.pop("V11_INTELLIGENCE_BRIEF_DIR", None)
    else:
        os.environ["V11_INTELLIGENCE_BRIEF_DIR"] = brief_dir
    if bank is None:
        os.environ.pop("V11_KEYWORD_BANK_PATH", None)
    else:
        os.environ["V11_KEYWORD_BANK_PATH"] = bank


if __name__ == "__main__":
    unittest.main()
