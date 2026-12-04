# -*- coding: utf-8 -*-
"""IndexCollector 公共工具：路径、注册表、窗口、HTTP、指纹、标准记录。"""
from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "sources" / "registry.json"
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
BROWSER_DIR = RAW_DIR / "browser"
WEEKLY_DIR = DATA_DIR / "weekly"
OUTPUT_DIR = ROOT / "output"
SEEN_PATH = DATA_DIR / "seen.json"

CATEGORIES = [
    "股票指数", "固收指数", "多资产指数",
    "股票ETF", "多资产ETF", "固收ETF", "商品及其他ETF",
]
MARKET_LABELS = {"US": "美国", "HK": "中国香港", "CN": "中国境内"}

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "Accept": "text/html,application/json,application/javascript,*/*",
}
SEC_UA = dict(UA, **{
    "User-Agent": "IndexCollector weekly research contact@example.com",
    "Accept-Encoding": "gzip, deflate",
})

_LAST_REQUEST: dict[str, float] = {}

FIELDS = [
    ("market", "市场"), ("category", "类别"), ("name", "名称（原文）"),
    ("name_cn", "中文说明"), ("code", "代码/Ticker"), ("org", "编制机构/管理人"),
    ("kind", "类型"), ("event_date", "发布或上市日期"),
    ("benchmark", "跟踪标的/基准"), ("currency", "币种"), ("fee", "费率"),
    ("source", "来源机构"), ("source_url", "来源链接"),
    ("fetched_at", "抓取时间(UTC)"), ("confidence", "置信度"),
    ("note", "备注"), ("fingerprint", "指纹"), ("first_seen", "首见日"),
    ("is_new", "本周新增"),
]


def ensure_dirs() -> None:
    for p in (DATA_DIR, RAW_DIR, BROWSER_DIR, WEEKLY_DIR, OUTPUT_DIR):
        p.mkdir(parents=True, exist_ok=True)


def load_registry() -> dict:
    with REGISTRY_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def enabled_sources(registry: dict, layer: str | None = None) -> list[dict]:
    out = []
    for s in registry["sources"]:
        if not s.get("enabled"):
            continue
        if layer and s.get("layer") != layer:
            continue
        out.append(s)
    return out


def parse_date(value: str | None, default: date | None = None) -> date:
    if value:
        return date.fromisoformat(value)
    return default or date.today()


def window_of(end_date: date, days: int = 7) -> tuple[date, date]:
    """近 N 个自然日，含首尾。例：end=2026-12-04, days=7 -> 2026-11-28~2026-12-04。"""
    return end_date - timedelta(days=days - 1), end_date


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm_name(value: str) -> str:
    s = unicodedata.normalize("NFKC", value or "").lower()
    return re.sub(r"[\s\-_·,，.。()（）\[\]【】/\\'\"]+", "", s)


def fingerprint(market: str, name: str, code: str, event_date: str) -> str:
    raw = "|".join([market, norm_name(name), norm_name(code), event_date])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def in_window(value: str, start: date, end: date) -> bool:
    try:
        d = date.fromisoformat(value)
    except (ValueError, TypeError):
        return False
    return start <= d <= end


def new_record(**kwargs) -> dict:
    rec = {k: "" for k, _ in FIELDS}
    rec.update(kwargs)
    rec["fetched_at"] = utcnow_iso()
    rec["fingerprint"] = fingerprint(
        rec.get("market", ""), rec.get("name", ""),
        rec.get("code", ""), rec.get("event_date", ""),
    )
    return rec


def rate_limit(source_id: str, qps: float) -> None:
    if qps <= 0:
        return
    gap = 1.0 / qps
    now = time.monotonic()
    last = _LAST_REQUEST.get(source_id, 0.0)
    if now - last < gap:
        time.sleep(gap - (now - last))
    _LAST_REQUEST[source_id] = time.monotonic()


def http_get(url: str, *, source_id: str = "", qps: float = 0.5,
             timeout: int = 20, retries: int = 1,
             headers: dict | None = None, params: dict | None = None) -> requests.Response:
    """带 UA、限速、失败重试一次的 GET。"""
    hdrs = dict(SEC_UA if "sec.gov" in url else UA)
    if headers:
        hdrs.update(headers)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        rate_limit(source_id or url, qps)
        try:
            r = requests.get(url, headers=hdrs, params=params, timeout=timeout)
            if r.status_code == 200:
                return r
            last_exc = RuntimeError(f"HTTP {r.status_code} for {url}")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise last_exc or RuntimeError(f"failed: {url}")


def http_post(url: str, data: dict, *, source_id: str = "", qps: float = 0.5,
              timeout: int = 20, retries: int = 1,
              headers: dict | None = None) -> requests.Response:
    hdrs = dict(UA)
    if headers:
        hdrs.update(headers)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        rate_limit(source_id or url, qps)
        try:
            r = requests.post(url, data=data, headers=hdrs, timeout=timeout)
            if r.status_code == 200 and r.content:
                return r
            last_exc = RuntimeError(f"HTTP {r.status_code} / empty body for {url}")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise last_exc or RuntimeError(f"failed: {url}")


def response_text(r: requests.Response) -> str:
    """按声明/推测编码解码，避免中债等 GBK 页面乱码。"""
    ct = (r.headers.get("content-type") or "").lower()
    if "charset=" in ct:
        enc = ct.split("charset=", 1)[1].split(";")[0].strip()
    else:
        enc = r.apparent_encoding or "utf-8"
    try:
        return r.content.decode(enc, errors="replace")
    except (LookupError, TypeError):
        return r.content.decode("utf-8", errors="replace")


def load_seen() -> dict:
    if not SEEN_PATH.exists():
        return {}
    try:
        with SEEN_PATH.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def save_seen(seen: dict) -> None:
    ensure_dirs()
    with SEEN_PATH.open("w", encoding="utf-8") as f:
        json.dump(seen, f, ensure_ascii=False, indent=2, sort_keys=True)


def save_json(path: Path, obj) -> None:
    ensure_dirs()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def health_row(source: dict, status: str, count: int = 0,
               error: str = "", note: str = "") -> dict:
    return {
        "source_id": source["id"], "market": source["market"],
        "org": source.get("org_cn") or source["org"],
        "layer": source["layer"], "status": status,
        "count": count, "error": error, "note": note or source.get("note", ""),
        "url": source["url"],
    }
