# -*- coding: utf-8 -*-
"""L1 HTTP 采集 + L2 浏览器快照解析。

设计原则：
1. 只输出有明确来源链接与日期的记录，抓不到就如实报 0 条 / 失败，绝不编造。
2. parser 只负责提取事实字段，类别统一由 classify.py 判定。
3. 每个源返回 (records, health_dict)，失败原因写进健康表。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from common import (BROWSER_DIR, UA, health_row, http_get, http_post,
                    in_window, new_record, response_text)

LAUNCH_KEYWORDS = re.compile(
    r"launch|introduc|debut|new index|new etf|newly list|unveil|发布|推出|新发|上市",
    re.I,
)
EXCLUDE_TITLE = re.compile(r"调整|终止|征求意见|变更|更名|检讨|rebalance|discontinu|consultation", re.I)
DATE_PATTERNS = [
    re.compile(r"(20\d{2}-\d{2}-\d{2})"),
    re.compile(r"(20\d{2}/\d{2}/\d{2})"),
    re.compile(r"(20\d{2}\.\d{2}\.\d{2})"),
]
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}


def _iso(value: str) -> str:
    return value.replace("/", "-").replace(".", "-")


def _find_date(text: str) -> str:
    for pat in DATE_PATTERNS:
        m = pat.search(text or "")
        if m:
            return _iso(m.group(1))
    return ""


def _title_to_index_name(title: str) -> str:
    s = re.sub(r"^关于发布", "", title.strip())
    s = re.sub(r"(等\d+条指数)?的公告$", "", s)
    s = re.sub(r"的公告$", "", s)
    return s.strip(" 。;；")


# ---------------------------------------------------------------------------
# L2 浏览器快照通用解析
# ---------------------------------------------------------------------------

def snapshot_rows(text: str) -> list[list[str]]:
    """把 agent-browser snapshot 的树形文本按 - row 切分成 cell 文本列表。"""
    rows: list[list[str]] = []
    cur: list[str] | None = None
    for line in text.splitlines():
        if re.match(r"^\s*- row(?:\s|$)", line):
            if cur is not None:
                rows.append(cur)
            cur = []
            continue
        if cur is None:
            continue
        m = re.search(r'- (?:cell|LayoutTableCell)\s+"([^"]*)"', line)
        if m:
            cur.append(m.group(1).strip())
    if cur is not None:
        rows.append(cur)
    return rows


def _snapshot_text(source_id: str) -> str:
    path = BROWSER_DIR / f"{source_id}.txt"
    if not path.exists():
        raise FileNotFoundError(f"浏览器快照缺失: {path.name}（请先运行 fetch_browser.mjs）")
    return path.read_text(encoding="utf-8", errors="replace")


def parse_csindex(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """中证指数「新指数发布」表格：标题 / 主题 / 发布时间。"""
    text = _snapshot_text(source["id"])
    rows = snapshot_rows(text)
    out = []
    for cells in rows:
        if len(cells) < 3:
            continue
        title, topic, d = cells[0], cells[1], cells[2]
        if "新指数发布" not in topic or "关于发布" not in title:
            continue
        if EXCLUDE_TITLE.search(title):
            continue
        if not in_window(d, start, end):
            continue
        name = _title_to_index_name(title)
        out.append(new_record(
            market="CN", name=name, name_cn=name, org="中证指数有限公司",
            kind="指数", event_date=d, source="中证指数·新指数发布",
            source_url=source["url"], confidence="高",
            category_hint="", note=f"公告：{title}",
        ))
    return out, f"快照解析到 {len(rows)} 行，窗口内新发指数 {len(out)} 条"


def parse_sse_etf(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """上交所 ETF 之家「近期上市基金」：代码 / 简称 / 管理人 / 上市日期。"""
    text = _snapshot_text(source["id"])
    marker = "近期上市基金"
    idx = text.find(marker)
    if idx < 0:
        return [], "页面未出现「近期上市基金」栏目"
    section = text[idx:]
    rows = snapshot_rows(section)
    out, seen_dates = [], []
    for cells in rows:
        if len(cells) < 4 or cells[0] == "基金代码":
            continue
        code, name, manager, d = cells[0], cells[1], cells[2], cells[3]
        if not re.fullmatch(r"\d{6}", code) or not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", d):
            continue
        seen_dates.append(d)
        if not in_window(d, start, end):
            continue
        note = "上交所「近期上市基金」表格，以表格上市日期为准"
        if "REIT" in name.upper():
            note += "；REITs 非传统 ETF，分类待复核"
        out.append(new_record(
            market="CN", name=name, name_cn=name, code=code, org=manager,
            kind="ETF", event_date=d, currency="CNY",
            source="上交所 ETF 之家·近期上市基金", source_url=source["url"],
            confidence="高", category_hint="", note=note,
        ))
    return out, f"表格共 {len(seen_dates)} 只近期上市基金，窗口内 {len(out)} 只"


HK_ETF_CODE_RANGES = [(2800, 2899), (3000, 3199), (7200, 7599),
                      (9000, 9199), (82800, 82899), (83000, 83999)]


def _is_hk_etf(code: str, name: str) -> bool:
    if re.search(r"ETF|L&I|杠杆|反向|Exchange Traded", name, re.I):
        return True
    try:
        n = int(re.sub(r"\D", "", code))
    except ValueError:
        return False
    return any(lo <= n <= hi for lo, hi in HK_ETF_CODE_RANGES)


def parse_hkex_listings(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """港交所 Newly Listed Securities：排除带 * 的未来日期，仅收 New Listing 且判定为 ETF 的行。"""
    text = _snapshot_text(source["id"])
    rows = snapshot_rows(text)
    out, listed = [], 0
    for cells in rows:
        if len(cells) < 3:
            continue
        raw_date = cells[0].strip()
        m = re.match(r"^(\d{2})/(\d{2})/(20\d{2})(\*?)$", raw_date)
        if not m:
            continue
        if m.group(4) == "*":      # 未来/待上市，按口径排除
            continue
        d = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
        listed += 1
        if not in_window(d, start, end):
            continue
        name, code = cells[1].strip(), cells[2].strip()
        if not any("New Listing" in c for c in cells):
            continue
        if not _is_hk_etf(code, name):
            continue
        out.append(new_record(
            market="HK", name=name, name_cn=name, code=code, org="香港交易所",
            kind="ETF", event_date=d, currency="HKD",
            source="HKEX Newly Listed Securities", source_url=source["url"],
            confidence="中", category_hint="",
            note="按 ETF 代码段/名称关键词判定；带 * 的待上市日期已排除",
        ))
    return out, f"表格内已上市日期 {listed} 行，窗口内新上市 ETF {len(out)} 只"


def parse_generic_snapshot(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """通用快照：提取含新发关键词且能定位到日期的链接，标为待复核。"""
    text = _snapshot_text(source["id"])
    out = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.search(r'- link "([^"]{10,120})"', line)
        if not m:
            continue
        title = m.group(1).strip()
        if not LAUNCH_KEYWORDS.search(title) or EXCLUDE_TITLE.search(title):
            continue
        context = " ".join(lines[max(0, i - 3): i + 6])
        d = _find_date(context)
        if not d or not in_window(d, start, end):
            continue
        out.append(new_record(
            market=source["market"], name=title, name_cn=title,
            org=source.get("org_cn") or source["org"], kind="指数",
            event_date=d, source=source.get("org_cn") or source["org"],
            source_url=source["url"], confidence="待复核",
            category_hint=source.get("category_hint", ""),
            note="浏览器快照通用提取，需人工确认是否为新发指数/ETF",
        ))
    return out, f"通用提取候选 {len(out)} 条（均为待复核）"


BROWSER_PARSERS = {
    "cn_csindex_launch": parse_csindex,
    "cn_sse_etf": parse_sse_etf,
    "hk_hkex_new_listings": parse_hkex_listings,
}


# ---------------------------------------------------------------------------
# L1 HTTP 解析
# ---------------------------------------------------------------------------

def parse_ccdc(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """中债估值中心产品公告：标题『关于发布…指数的公告』+ href 内 tYYYYMMDD 日期。"""
    r = http_get(source["url"], source_id=source["id"], qps=source.get("rate_qps", 0.5))
    soup = BeautifulSoup(response_text(r), "html.parser")
    out, candidates = [], 0
    for a in soup.find_all("a", href=True):
        title = a.get_text(" ", strip=True)
        if "关于发布" not in title or "指数" not in title or EXCLUDE_TITLE.search(title):
            continue
        m = re.search(r"/(20\d{4})/t(20\d{6})_", a["href"])
        if not m:
            continue
        try:
            d = datetime.strptime(m.group(2), "%Y%m%d").date().isoformat()
        except ValueError:
            continue
        candidates += 1
        if not in_window(d, start, end):
            continue
        name = _title_to_index_name(title)
        out.append(new_record(
            market="CN", name=name, name_cn=name, org="中债金融估值中心",
            kind="指数", event_date=d, source="中债估值中心·产品公告",
            source_url=urljoin(source["url"], a["href"]), confidence="高",
            category_hint="固收指数", note=f"公告：{title}",
        ))
    return out, f"页面新发指数公告 {candidates} 条，窗口内 {len(out)} 条"


def parse_cnindex(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    r = http_get(source["url"], source_id=source["id"], qps=source.get("rate_qps", 0.5))
    soup = BeautifulSoup(response_text(r), "html.parser")
    out, candidates = [], 0
    for a in soup.find_all("a", href=True):
        title = a.get_text(" ", strip=True)
        if "关于发布" not in title or "指数" not in title or EXCLUDE_TITLE.search(title):
            continue
        m = re.search(r"P0(20\d{6})", a["href"])
        if not m:
            continue
        try:
            d = datetime.strptime(m.group(1), "%Y%m%d").date().isoformat()
        except ValueError:
            continue
        candidates += 1
        if not in_window(d, start, end):
            continue
        name = _title_to_index_name(title)
        out.append(new_record(
            market="CN", name=name, name_cn=name, org="国证指数",
            kind="指数", event_date=d, source="国证指数·新闻公告",
            source_url=urljoin(source["url"], a["href"]), confidence="高",
            category_hint="", note=f"公告：{title}",
        ))
    return out, f"页面新发指数公告 {candidates} 条，窗口内 {len(out)} 条"


def parse_sec_edgar(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """SEC 申报稿属拟发，按口径不纳入明细；仅记录命中数用于交叉确认。"""
    r = http_get(
        source["url"], source_id=source["id"], qps=source.get("rate_qps", 5.0),
        params={
            "q": "ETF", "dateRange": "custom",
            "startdt": start.isoformat(), "enddt": end.isoformat(),
            "forms": "485BPOS,N-1A,N-8A",
        },
    )
    try:
        total = r.json()["hits"]["total"]["value"]
    except (ValueError, KeyError, TypeError):
        total = 0
    return [], f"窗口内命中 {total} 条基金申报；按口径（仅已成立/已上市）不收录申报稿"


def parse_eastmoney(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """全量基金名录，无成立日期字段；仅作可达性与 ETF 名录规模核对。"""
    r = http_get(source["url"], source_id=source["id"], qps=source.get("rate_qps", 0.5))
    text = response_text(r)
    m = re.search(r"var\s+r\s*=\s*(\[.*\])", text, re.S)
    items = json.loads(m.group(1)) if m else []
    etf = sum(1 for row in items if len(row) > 3 and "ETF" in str(row[3]).upper())
    return [], f"名录共 {len(items)} 只基金、其中 ETF 类 {etf} 只；无成立日期，不产生新发记录"


def parse_cninfo(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """巨潮基金公告检索：仅保留含『上市/成立/生效』且带 ETF 的公告。"""
    r = http_post(
        source["url"], source_id=source["id"], qps=source.get("rate_qps", 1.0),
        data={
            "pageNum": "1", "pageSize": "50", "column": "fund",
            "tabName": "fulltext", "plate": "", "stock": "",
            "searchkey": "ETF", "secid": "", "category": "", "trade": "",
            "seDate": f"{start.isoformat()}~{end.isoformat()}",
            "sortName": "", "sortType": "", "isHLtitle": "true",
        },
        headers={"Referer": "http://www.cninfo.com.cn/", "X-Requested-With": "XMLHttpRequest"},
    )
    try:
        payload = r.json()
    except ValueError as exc:
        raise RuntimeError(f"巨潮接口未返回 JSON: {r.text[:120]}") from exc
    anns = payload.get("announcements") or []
    out = []
    for a in anns:
        title = re.sub(r"<[^>]+>", "", a.get("announcementTitle", "")).strip()
        if not re.search(r"ETF", title, re.I) or not re.search(r"上市|成立|生效", title):
            continue
        ts = a.get("announcementTime")
        d = datetime.fromtimestamp(ts / 1000).date().isoformat() if ts else ""
        if not in_window(d, start, end):
            continue
        rel = a.get("adjunctUrl", "")
        out.append(new_record(
            market="CN", name=title, name_cn=title, org="巨潮资讯网",
            kind="ETF", event_date=d, source="巨潮资讯网·基金公告",
            source_url=urljoin("http://static.cninfo.com.cn/", rel),
            confidence="待复核", category_hint="",
            note="基金公告标题提取，需与交易所上市清单交叉确认",
        ))
    return out, f"接口返回 {len(anns)} 条公告，窗口内 ETF 上市/成立类 {len(out)} 条"


def parse_etfiq(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    """ETFIQ 按月归档的新上市 ETF 表格；日期由归档年月 + 'Mon D' 补全。"""
    months: list[tuple[int, int]] = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)

    out, scanned, errors = [], 0, []
    for year, month in months:
        url = f"https://etfiq.com/launches/{year}/{month}"
        try:
            r = http_get(url, source_id=source["id"], qps=source.get("rate_qps", 0.5))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{year}-{month:02d}: {type(exc).__name__}")
            continue
        soup = BeautifulSoup(response_text(r), "html.parser")
        table = soup.find("table")
        if not table:
            errors.append(f"{year}-{month:02d}: 无表格")
            continue
        for tr in table.find_all("tr")[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cells) < 8 or not re.fullmatch(r"[A-Z]{2,6}", cells[1]):
                continue
            ticker, fund, traded, issuer, cat, fee, exchange = cells[1:8]
            mm = re.match(r"^([A-Z][a-z]{2})\s+(\d{1,2})$", traded)
            if not mm or mm.group(1) not in MONTHS:
                continue
            d = date(year, MONTHS[mm.group(1)], int(mm.group(2))).isoformat()
            scanned += 1
            if not in_window(d, start, end):
                continue
            out.append(new_record(
                market="US", name=fund, name_cn=fund, code=ticker, org=issuer,
                kind="ETF", event_date=d, currency="USD",
                fee="" if fee in ("·", "-", "") else fee,
                source="ETFIQ New ETF Launches", source_url=url,
                confidence="高", category_hint="",
                note=(f"首交易日 {traded}；交易所 {exchange}；"
                      f"ETFIQ Category {'缺失' if cat in ('·','-','') else cat}，按名称归类需复核"),
            ))
    note = f"抓取 {len(months)} 个月归档、{scanned} 条上市记录，窗口内 {len(out)} 只新 ETF"
    if errors:
        note += "；异常归档：" + "、".join(errors)
    return out, note


def parse_sfc(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    r = http_get(source["url"], source_id=source["id"], qps=source.get("rate_qps", 0.3))
    return [], (f"认可 ETF 名录可访问（{len(r.content)} 字节）；但为月度认可口径，"
                "认可≠上市且滞后，按口径不纳入本周明细")


def parse_generic_news(source: dict, start: date, end: date) -> tuple[list[dict], str]:
    r = http_get(source["url"], source_id=source["id"], qps=source.get("rate_qps", 0.5))
    soup = BeautifulSoup(response_text(r), "html.parser")
    out, scanned = [], 0
    for a in soup.find_all("a", href=True):
        title = a.get_text(" ", strip=True)
        if len(title) < 12 or not LAUNCH_KEYWORDS.search(title) or EXCLUDE_TITLE.search(title):
            continue
        scanned += 1
        parent_text = a.parent.get_text(" ", strip=True) if a.parent else ""
        d = _find_date(parent_text) or _find_date(title)
        if not d or not in_window(d, start, end):
            continue
        out.append(new_record(
            market=source["market"], name=title, name_cn=title,
            org=source.get("org_cn") or source["org"], kind="指数",
            event_date=d, source=source.get("org_cn") or source["org"],
            source_url=urljoin(source["url"], a["href"]), confidence="待复核",
            category_hint=source.get("category_hint", ""),
            note="新闻稿关键词提取，需人工确认是否为新发指数/ETF",
        ))
    return out, f"扫描到 {scanned} 条新发相关链接，窗口内可定位日期的候选 {len(out)} 条"


HTTP_PARSERS = {
    "generic_news": parse_generic_news,
    "sec_edgar": parse_sec_edgar,
    "etfcom_launches": parse_generic_news,
    "etfiq_launches": parse_etfiq,
    "hkex_new_listings": parse_generic_news,
    "sfc_monthly_xls": parse_sfc,
    "cninfo_announcements": parse_cninfo,
    "eastmoney_fund": parse_eastmoney,
    "ccdc": parse_ccdc,
    "cnindex": parse_cnindex,
}


def collect(source: dict, start: date, end: date) -> tuple[list[dict], dict]:
    """采集单个源，返回 (记录列表, 健康表行)。任何异常都转成 failed，不中断整周任务。"""
    sid = source["id"]
    layer = source["layer"]
    try:
        if not source.get("enabled"):
            return [], health_row(source, "skipped", note="源未启用：" + source.get("note", "待验证/受限"))
        if layer == "deferred":
            return [], health_row(source, "skipped", note="需登录/付费墙/待验证，按约定不采集")
        if layer == "browser":
            fn = BROWSER_PARSERS.get(sid, parse_generic_snapshot)
        else:
            fn = HTTP_PARSERS.get(source.get("parser", "generic_news"), parse_generic_news)
        records, note = fn(source, start, end)
        return records, health_row(source, "ok", count=len(records), note=note)
    except Exception as exc:  # noqa: BLE001
        return [], health_row(source, "failed", error=f"{type(exc).__name__}: {exc}")
