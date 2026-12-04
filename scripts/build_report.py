# -*- coding: utf-8 -*-
"""生成 Excel 明细周报 + Markdown 摘要。"""
from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from common import (CATEGORIES, FIELDS, MARKET_LABELS, OUTPUT_DIR,
                    health_row, utcnow_iso)

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(color="FFFFFF", bold=True)
WIDTHS = {
    "市场": 12, "类别": 16, "名称（原文）": 46, "中文说明": 30,
    "代码/Ticker": 14, "编制机构/管理人": 28, "类型": 8,
    "发布或上市日期": 16, "跟踪标的/基准": 22, "币种": 10, "费率": 10,
    "来源机构": 24, "来源链接": 46, "抓取时间(UTC)": 22,
    "置信度": 10, "备注": 60, "指纹": 22, "首见日": 14, "本周新增": 12,
}


def _write_table(ws, headers: list[str], rows: list[list], *, widths: dict | None = None,
                 link_col: str | None = None) -> None:
    ws.append(headers)
    for c in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 26
    for row in rows:
        ws.append(row)
    for idx, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = (widths or WIDTHS).get(h, 18)
    ws.freeze_panes = "A2"
    if link_col and link_col in headers:
        col = headers.index(link_col) + 1
        for r in range(2, ws.max_row + 1):
            cell = ws.cell(row=r, column=col)
            if isinstance(cell.value, str) and cell.value.startswith(("http://", "https://")):
                cell.hyperlink = cell.value
                cell.font = Font(color="0563C1", underline="single")
    for r in range(2, ws.max_row + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).alignment = Alignment(vertical="top", wrap_text=False)


def _record_row(rec: dict) -> list:
    return [rec.get(k, "") for k, _ in FIELDS]


def _safe_sheet_name(name: str) -> str:
    return name.replace("/", "／")[:31]


def build_excel(records: list[dict], health: list[dict], start: date, end: date,
                new_count: int, path: Path) -> None:
    wb = Workbook()
    headers = [cn for _, cn in FIELDS]

    ws = wb.active
    ws.title = "明细"
    _write_table(ws, headers, [_record_row(r) for r in records], link_col="来源链接")

    for cat in CATEGORIES:
        sub = [r for r in records if r.get("category") == cat]
        s = wb.create_sheet(_safe_sheet_name(cat))
        if sub:
            _write_table(s, headers, [_record_row(r) for r in sub], link_col="来源链接")
        else:
            _write_table(s, headers, [])
            s.cell(row=2, column=1, value=f"本周（{start} ~ {end}）无「{cat}」新发记录")

    # 透视：市场 × 类别
    pv = wb.create_sheet("透视")
    markets = ["US", "HK", "CN"]
    counter = Counter((r.get("market"), r.get("category")) for r in records)
    pv_headers = ["市场"] + CATEGORIES + ["合计"]
    pv_rows = []
    for m in markets:
        vals = [counter.get((m, c), 0) for c in CATEGORIES]
        pv_rows.append([MARKET_LABELS.get(m, m)] + vals + [sum(vals)])
    totals = [sum(counter.get((m, c), 0) for m in markets) for c in CATEGORIES]
    pv_rows.append(["合计"] + totals + [sum(totals)])
    _write_table(pv, pv_headers, pv_rows,
                 widths={"市场": 14, **{c: 16 for c in CATEGORIES}, "合计": 12},
                 link_col=None)

    hs = wb.create_sheet("来源健康表")
    h_headers = ["源ID", "市场", "机构", "层级", "状态", "条数", "错误", "说明", "URL"]
    h_rows = [[h["source_id"], MARKET_LABELS.get(h["market"], h["market"]),
               h["org"], h["layer"], h["status"], h["count"],
               h["error"], h["note"], h["url"]] for h in health]
    _write_table(hs, h_headers, h_rows,
                 widths={"源ID": 26, "市场": 12, "机构": 24, "层级": 10,
                         "状态": 10, "条数": 8, "错误": 42, "说明": 70, "URL": 50},
                 link_col="URL")

    rv = wb.create_sheet("待复核清单")
    review = [r for r in records if r.get("confidence") == "待复核"]
    if review:
        _write_table(rv, headers, [_record_row(r) for r in review], link_col="来源链接")
    else:
        _write_table(rv, headers, [])
        rv.cell(row=2, column=1, value="本周无待复核条目")

    info = wb.create_sheet("口径说明")
    info_rows = [
        ["项目", "说明"],
        ["统计窗口", f"{start.isoformat()} ~ {end.isoformat()}（近 7 个自然日，含首尾）"],
        ["生成时间(UTC)", utcnow_iso()],
        ["本周记录数", len(records)],
        ["本周新增数", new_count],
        ["收录口径", "仅已正式发布的指数、已成立/已上市的 ETF；不含拟发、获批待发、申报稿"],
        ["分类", "、".join(CATEGORIES)],
        ["去重", "sha256(市场 + 归一名称 + 代码 + 发布日) 前 20 位；滚动窗口重叠条目保留但标「本周新增=否」"],
        ["日期口径", "发布/上市日按机构当地日期；抓取时间统一 UTC"],
        ["数据真实性", "所有明细均带来源链接；抓取失败的源在「来源健康表」中标注，不填充推测数据"],
        ["已知局限", "SFC 为月度认可口径（认可≠上市）；SEC 申报稿按口径不收录；部分境外站点反爬"],
    ]
    _write_table(info, ["项目", "说明"], info_rows[1:],
                 widths={"项目": 20, "说明": 110}, link_col=None)

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def build_markdown(records: list[dict], health: list[dict], start: date, end: date,
                   new_count: int, path: Path) -> None:
    markets = ["US", "HK", "CN"]
    counter = Counter((r.get("market"), r.get("category")) for r in records)
    ok = [h for h in health if h["status"] == "ok"]
    failed = [h for h in health if h["status"] == "failed"]
    skipped = [h for h in health if h["status"] == "skipped"]
    review = [r for r in records if r.get("confidence") == "待复核"]
    mid = [r for r in records if r.get("confidence") == "中"]

    lines = [
        f"# 新发指数与 ETF 周报｜{start.isoformat()} ~ {end.isoformat()}",
        "",
        f"> 生成时间（UTC）：{utcnow_iso()}　｜　口径：仅已正式发布 / 已成立·已上市",
        "",
        "## 一、本周概览",
        "",
        f"- 明细 **{len(records)}** 条，其中本周新增 **{new_count}** 条；待复核 **{len(review)}** 条。",
        f"- 按名称默认归类（置信度「中」）**{len(mid)}** 条，建议对策略型产品做人工复核。",
        f"- 来源健康：成功 **{len(ok)}** 个、失败 **{len(failed)}** 个、按约定未采集 **{len(skipped)}** 个。",
        "",
        "| 市场 | 本周记录 | 本周新增 |",
        "|---|---:|---:|",
    ]
    for m in markets:
        sub = [r for r in records if r.get("market") == m]
        lines.append(f"| {MARKET_LABELS.get(m, m)} | {len(sub)} | {sum(1 for r in sub if r.get('is_new') == '是')} |")
    lines += ["", "## 二、分类分布", "", "| 类别 | 美国 | 中国香港 | 中国境内 | 合计 |", "|---|---:|---:|---:|---:|"]
    for c in CATEGORIES:
        vals = [counter.get((m, c), 0) for m in markets]
        lines.append(f"| {c} | {vals[0]} | {vals[1]} | {vals[2]} | {sum(vals)} |")
    lines.append(f"| **合计** | **{sum(counter.get(('US', c), 0) for c in CATEGORIES)}** | "
                 f"**{sum(counter.get(('HK', c), 0) for c in CATEGORIES)}** | "
                 f"**{sum(counter.get(('CN', c), 0) for c in CATEGORIES)}** | **{len(records)}** |")

    lines += ["", "## 三、重点新发", ""]
    highlights = [r for r in records if r.get("confidence") in ("高", "中")][:10]
    if highlights:
        lines += ["| 市场 | 类别 | 名称 | 代码 | 日期 | 来源 |", "|---|---|---|---|---|---|"]
        for r in highlights:
            src = f"[{r.get('source','')}]({r.get('source_url','')})" if r.get("source_url") else r.get("source", "")
            lines.append(
                f"| {MARKET_LABELS.get(r.get('market'), r.get('market',''))} | {r.get('category','')} | "
                f"{r.get('name','')} | {r.get('code','') or '—'} | {r.get('event_date','')} | {src} |"
            )
    else:
        lines.append("本周无高/中置信度的新发记录。")
    if mid:
        lines += ["", f"> 提示：{len(mid)} 条为按名称默认归类（置信度「中」）。"
                  "ETFIQ 等源的 Category 字段常缺失，策略型 / 收益增强型 ETF 可能并非纯股票类，"
                  "正式统计前建议对照基金招募说明书复核资产类别。"]

    lines += ["", "## 四、待复核条目", ""]
    if review:
        for r in review[:10]:
            lines.append(f"- **{r.get('name','')}**（{r.get('event_date','')}，{r.get('source','')}）：{r.get('note','')}")
    else:
        lines.append("本周无需人工复核的条目。")

    lines += ["", "## 五、来源健康与未覆盖", ""]
    if failed:
        lines += ["| 失败源 | 层级 | 原因 |", "|---|---|---|"]
        for h in failed:
            lines.append(f"| {h['org']}（`{h['source_id']}`） | {h['layer']} | {h['error'][:160]} |")
        lines.append("")
    for h in ok:
        if h["count"]:
            lines.append(f"- ✅ {h['org']}：{h['count']} 条 — {h['note']}")
    if skipped:
        lines.append("")
        names = sorted({h["org"] for h in skipped})
        lines.append(f"按约定未采集（{len(names)} 个源，需登录 / 付费墙 / 待验证 / 反爬）："
                     + "、".join(names) + "。")

    lines += [
        "", "## 六、口径说明", "",
        f"- 统计窗口：{start.isoformat()} ~ {end.isoformat()}（近 7 个自然日，含首尾）；每周五 18:00 运行。",
        "- 收录对象：仅已正式发布的指数、已成立 / 已上市的 ETF；拟发、获批待发、SEC 申报稿一律不收录。",
        "- 去重指纹：`sha256(市场 + 归一名称 + 代码 + 发布日)` 前 20 位；滚动窗口与上周重叠的条目保留在明细中，但标注「本周新增 = 否」。",
        "- 日期口径：发布 / 上市日按机构当地日期，抓取时间统一记 UTC；带 `*` 的港交所未来上市日期已排除。",
        "- 分类：股票指数、固收指数、多资产指数、股票ETF、多资产ETF、固收ETF、商品及其他ETF；低置信度条目进入「待复核清单」。",
        "- 数据真实性：每条明细均附来源链接；抓取失败的源只出现在健康表，不填充推测数据。",
        "- 已知局限：SFC 认可产品名录为月度口径（认可 ≠ 上市）；SEC EDGAR 命中多为申报稿，按口径仅作交叉确认；部分境外站点有反爬。",
        "",
        "---",
        "",
        f"配套文件：`周报_{end.isoformat()}.xlsx`（明细 / 分类分表 / 透视 / 来源健康表 / 待复核清单 / 口径说明）。",
    ]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build(records: list[dict], health: list[dict], start: date, end: date,
          new_count: int) -> tuple[Path, Path]:
    xlsx = OUTPUT_DIR / f"周报_{end.isoformat()}.xlsx"
    md = OUTPUT_DIR / f"摘要_{end.isoformat()}.md"
    build_excel(records, health, start, end, new_count, xlsx)
    build_markdown(records, health, start, end, new_count, md)
    return xlsx, md
