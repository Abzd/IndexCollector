# -*- coding: utf-8 -*-
"""周度编排入口：采集 -> 分类 -> 去重 -> Excel/Markdown 周报。

用法：
  python scripts/run_week.py --window 7
  python scripts/run_week.py --date 2026-12-04 --window 7
  python scripts/run_week.py --only cn_cbpc_announcements cn_csindex_launch

L2 浏览器快照需先由 `node scripts/fetch_browser.mjs` 生成（可按源分批）。
"""
from __future__ import annotations

import argparse
import json
from datetime import date

from build_report import build
from classify import classify_record, dedupe, sort_records
from common import (WEEKLY_DIR, ensure_dirs, load_registry, load_seen,
                    parse_date, save_json, save_seen, utcnow_iso, window_of)
from fetch_http import collect


def main() -> int:
    ap = argparse.ArgumentParser(description="IndexCollector 周度采集")
    ap.add_argument("--window", type=int, default=7, help="回溯天数，默认 7")
    ap.add_argument("--date", default=None, help="窗口结束日 YYYY-MM-DD，默认今天")
    ap.add_argument("--only", nargs="*", default=None, help="仅采集指定 source_id")
    args = ap.parse_args()

    end = parse_date(args.date)
    start, end = window_of(end, args.window)
    ensure_dirs()

    registry = load_registry()
    sources = registry["sources"]
    if args.only:
        wanted = set(args.only)
        sources = [s for s in sources if s["id"] in wanted]

    print(f"[window] {start.isoformat()} ~ {end.isoformat()} ({args.window}d)")
    print(f"[sources] {len(sources)} configured, "
          f"{sum(1 for s in sources if s.get('enabled'))} enabled")

    raw_records, health = [], []
    for s in sources:
        recs, h = collect(s, start, end)
        raw_records.extend(recs)
        health.append(h)
        flag = {"ok": "OK", "failed": "FAIL", "skipped": "SKIP"}.get(h["status"], "?")
        print(f"  [{flag:4s}] {s['id']:28s} {h['count']:3d} 条"
              + (f"  {h['error'][:100]}" if h["error"] else ""))

    records = [classify_record(r) for r in raw_records]
    seen = load_seen()
    records, new_count, seen_updated = dedupe(records, seen, end)
    records = sort_records(records)
    save_seen(seen_updated)

    payload = {
        "meta": {
            "generated_at": utcnow_iso(), "start": start.isoformat(),
            "end": end.isoformat(), "window_days": args.window,
            "scope": registry.get("scope", ""), "categories": registry.get("categories", []),
            "total": len(records), "new_count": new_count,
        },
        "records": records,
        "health": health,
    }
    save_json(WEEKLY_DIR / f"{end.isoformat()}.json", payload)

    xlsx, md = build(records, health, start, end, new_count)
    print(f"\n[result] {len(records)} 条明细 / {new_count} 条本周新增")
    print(f"[output] {xlsx}")
    print(f"[output] {md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
