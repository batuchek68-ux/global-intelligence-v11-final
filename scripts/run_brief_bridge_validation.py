"""brief_bridge 真实端到端验证：真实采集 → provenance 硬校验 → 情报简报落盘。

运行：python scripts/run_brief_bridge_validation.py
结果留档：data/intelligence_bridge_run.json
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asyncio

from backend.intelligence.brief_bridge import run_intelligence_brief_pipeline

QUERY = "Kazakhstan mining machinery"
OUT = ROOT / "data" / "intelligence_bridge_run.json"


def main() -> None:
    started = time.time()
    result = asyncio.run(
        run_intelligence_brief_pipeline(
            QUERY,
            topics="mining machinery trade",
            countries=["Kazakhstan", "Central Asia"],
            industries=["mining", "infrastructure"],
        )
    )
    wall = round(time.time() - started, 1)
    result["wall_seconds"] = wall
    result["validated_query"] = QUERY
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    c = result["collection"]
    print(f"query                : {QUERY}")
    print(f"executed_queries     : {result['executed_queries']}")
    print(f"raw_count            : {c['raw_count']}")
    print(f"provenance_accepted  : {c['provenance_accepted']}")
    print(f"provenance_rejected  : {c['provenance_rejected']}")
    print(f"brief_items          : {c['brief_items']}")
    print(f"robots_denied        : {c['robots_denied']}")
    print(f"watchlist_size       : {result['watchlist_size']}")
    print(f"brief_path           : {result['brief_path']}")
    print(f"brief_generated_by   : {result['brief_generated_by']}")
    print(f"wall_seconds         : {wall}")
    print(f"saved                : {OUT}")

    ok = c["brief_items"] > 0 and Path(result["brief_path"]).exists()
    print("VERDICT              :", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
