# -*- coding: utf-8 -*-
"""7 类归类、置信度调整与跨周幂等去重。"""
from __future__ import annotations

import re
from datetime import date

from common import CATEGORIES, fingerprint, norm_name

BOND = re.compile(
    r"债|国债|信用债|利率债|短融|中票|票据|bond|treasury|credit|fixed[ -]?income|municipal|sovereign",
    re.I,
)
MULTI = re.compile(
    r"多资产|股债|平衡|资产配置|目标风险|multi[- ]?asset|balanced|allocation|target[ -]?risk|fof",
    re.I,
)
COMMODITY = re.compile(
    r"黄金|商品|原油|豆粕|白银|期货|commodity|gold|crude|silver|reit|reits",
    re.I,
)

_LEVELS = {"高": 3, "中": 2, "待复核": 1}


def _downgrade(conf: str) -> str:
    return {"高": "中", "中": "待复核", "待复核": "待复核"}.get(conf, "待复核")


def classify_record(rec: dict) -> dict:
    """按名称关键词 + 来源提示 + 类型判定 7 类；不确定的降级为待复核。"""
    text = f"{rec.get('name','')} {rec.get('name_cn','')} {rec.get('note','')}"
    hint = rec.get("category_hint", "")
    kind = rec.get("kind", "")
    conf = rec.get("confidence", "中")
    category = ""
    reason = ""

    if kind == "ETF":
        if COMMODITY.search(text):
            category, reason = "商品及其他ETF", "商品/REITs 关键词"
        elif BOND.search(text):
            category, reason = "固收ETF", "债券关键词"
        elif MULTI.search(text):
            category, reason = "多资产ETF", "多资产/配置关键词"
        elif "ETF" in text.upper():
            category, reason = "股票ETF", "默认：名称含 ETF 且无固收/商品/多资产特征"
            conf = _downgrade(conf)
        else:
            category, reason = "股票ETF", "默认归类，待人工确认"
            conf = "待复核"
    else:
        if BOND.search(text):
            category, reason = "固收指数", "债券关键词"
        elif MULTI.search(text):
            category, reason = "多资产指数", "多资产/配置关键词"
        elif COMMODITY.search(text):
            category, reason = "多资产指数", "商品/主题类，7 类中无对应，暂归多资产指数"
            conf = "待复核"
        elif hint in CATEGORIES:
            category, reason = hint, "来源栏目提示"
        else:
            category, reason = "股票指数", "默认：权益/主题类指数"
            conf = _downgrade(conf)

    # 解析器给出的高置信提示与规则冲突时，保留规则结果但在备注里留痕
    if hint and hint in CATEGORIES and hint != category:
        reason += f"；来源提示为「{hint}」，需复核"
        conf = _downgrade(conf)

    rec["category"] = category
    rec["confidence"] = conf
    rec["note"] = (rec.get("note", "") + f"｜归类依据：{reason}").strip("｜")
    return rec


def dedupe(records: list[dict], seen: dict, report_date: date) -> tuple[list[dict], int, dict]:
    """同批次 + seen.json 双重去重；重叠条目保留在明细但标 is_new=否。"""
    updated = dict(seen)
    out, batch_seen, new_count = [], set(), 0
    for rec in records:
        fp = rec.get("fingerprint") or fingerprint(
            rec.get("market", ""), rec.get("name", ""),
            rec.get("code", ""), rec.get("event_date", ""),
        )
        key = fp
        if key in batch_seen:
            continue
        batch_seen.add(key)

        first = updated.get(key)
        if first:
            rec["first_seen"] = first
            rec["is_new"] = "否"
            rec["note"] = (rec.get("note", "") + f"｜首见 {first}，滚动窗口重叠，不计入本周新增").strip("｜")
        else:
            updated[key] = report_date.isoformat()
            rec["first_seen"] = report_date.isoformat()
            rec["is_new"] = "是"
            new_count += 1
        out.append(rec)
    return out, new_count, updated


def sort_records(records: list[dict]) -> list[dict]:
    order = {c: i for i, c in enumerate(CATEGORIES)}
    return sorted(
        records,
        key=lambda r: (
            r.get("market", ""), order.get(r.get("category", ""), 99),
            r.get("event_date", ""), norm_name(r.get("name", "")),
        ),
    )
