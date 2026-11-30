"""采集链路 → 智慧情报系统的桥接层。

链路（与 /v1/query 五任务 DAG 同源，不走 orchestration，直接复用两个 agent）：
  EvidencePlannerAgent(task_3) → CompliantCollectorAgent(task_3b)
  → validate_provenance(硬校验 provenance)
  → normalize_evidence_items(扁平化为情报条目)
  → generate_intelligence_brief(智慧情报系统日简报)

用法：
  - 编程调用: run_intelligence_brief_pipeline(query, topics, countries, industries)
  - API:      POST /v1/intelligence/brief/run

设计约束：
  - 条目必须通过 provenance 硬校验（source_tier/fetch_url/robots_decision/fetched_at
    四要素齐全且 robots 非 deny/unreachable），未通过的不进入简报，只在统计里留痕。
  - 情报条目不改动采集侧结构，只做只读扁平化；采集字段（source_tier/domain/language）
    保留在条目里供评分器与后续审计使用。
"""
from __future__ import annotations

import asyncio
from typing import Any

from backend.core.agents import EvidencePlannerAgent
from backend.intelligence.compliant_acquisition import (
    CompliantCollectorAgent,
    validate_provenance,
)
from backend.services.intelligence_center_service import generate_intelligence_brief
from src.acquisition.providers import RssProvider

# 政府与采购类域名的粗分类：影响 score_intelligence_item 的 source_type 加分。
GOV_DOMAIN_HINTS = ("gov", "parliament", "president", "primeminister", "mfa")
PROCUREMENT_DOMAIN_HINTS = ("zakup", "tender", "procurement", "goszakup")


def classify_source_type(domain: str) -> str:
    """按域名粗分条目来源类型，供情报评分器加权。"""
    d = (domain or "").lower()
    if any(h in d for h in GOV_DOMAIN_HINTS):
        return "government"
    if any(h in d for h in PROCUREMENT_DOMAIN_HINTS):
        return "procurement"
    return "media"


def relevance_of(query: str, title: str, summary: str) -> int:
    """条目与查询的相关性：命中的查询实词数（与 RSS 层同一套 token 规则）。"""
    terms = RssProvider._query_terms(str(query or ""))
    if not terms:
        return 0
    text = f"{title} {summary}".lower()
    return sum(1 for t in terms if t in text)


def normalize_evidence_items(
    records: list[dict[str, Any]],
    query: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """把 collector 产出的 {item, provenance} 扁平化为情报条目。

    返回 (items, dropped_reasons)。缺 url 或缺标题+摘要两者的条目丢弃并留痕。
    query 非空时为每条计算 relevance（命中查询实词数），供简报排序。
    """
    items: list[dict[str, Any]] = []
    dropped: list[str] = []
    for rec in records:
        item = rec.get("item") or {}
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        if not url:
            dropped.append("missing url")
            continue
        if not title and not summary:
            dropped.append(f"{url}: empty title and summary")
            continue
        domain = str(item.get("domain") or "").lower()
        items.append(
            {
                "title": title or url,
                "summary": summary,
                "url": url,
                "source_type": classify_source_type(domain),
                "domain": domain,
                "source_tier": item.get("source_tier"),
                "language": item.get("language"),
                "published_at": item.get("published_at"),
                "fetched_at": (rec.get("provenance") or {}).get("fetched_at"),
                "relevance": relevance_of(query, title or url, summary),
            }
        )
    return items, dropped


async def run_intelligence_brief_pipeline(
    query: str,
    topics: list[str] | str | None = None,
    countries: list[str] | str | None = None,
    industries: list[str] | str | None = None,
    planner: Any | None = None,
    collector: Any | None = None,
) -> dict[str, Any]:
    """端到端：规划查询 → 合规采集 → 硬校验 → 生成智慧情报日简报。

    planner/collector 可注入替身（测试用）；默认用真实 agent 与 config/sources.json 预算。
    """
    query = str(query or "").strip()
    if not query:
        raise ValueError("query is required")

    planner = planner or EvidencePlannerAgent()
    collector = collector or CompliantCollectorAgent()

    # task_3：产出 query_plan / rss_query / required_sources
    plan = await planner.execute_async({"query": query, "metadata": {}}, "owner")

    # task_3b：按预算执行采集（collector 读取 prev_task_3）
    collected = await collector.execute_async(
        {"query": query, "prev_task_3": plan}, "owner"
    )

    raw_items = collected.get("items") or []
    accepted, provenance_rejected = validate_provenance(raw_items)
    items, normalize_dropped = normalize_evidence_items(accepted, query=query)

    # 智慧情报系统：分类评分 + 关键词库更新 + 日简报落盘（内部草稿，外发被系统规则阻止）
    brief = generate_intelligence_brief(
        topics if topics is not None else query,
        countries,
        industries,
        items,
    )

    return {
        "ok": True,
        "query": query,
        "executed_queries": collected.get("executed_queries") or [],
        "collection_budget": collected.get("collection_budget") or {},
        "collection": {
            "raw_count": len(raw_items),
            "provenance_accepted": len(accepted),
            "provenance_rejected": len(provenance_rejected),
            "brief_items": len(items),
            "robots_denied": collected.get("robots_denied", 0),
        },
        "dropped": normalize_dropped[:20],
        "provenance_rejected_samples": provenance_rejected[:10],
        "brief_path": brief["path"],
        "brief_generated_by": brief.get("generated_by"),
        "watchlist_size": len(brief.get("classified", {}).get("buckets", {}).get("watchlist", [])),
        "audit_hint": "Brief is an internal draft; external sending stays blocked by intelligence rules.",
    }


def run_pipeline_sync(**kwargs: Any) -> dict[str, Any]:
    """同步包装，供 to_thread/offload 调用。"""
    return asyncio.run(run_intelligence_brief_pipeline(**kwargs))
