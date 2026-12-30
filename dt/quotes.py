"""全市場普通股與 ETF 報價存檔。失敗不得影響提醒。"""
from __future__ import annotations
import json, os, re, time
from datetime import datetime, timedelta, timezone

TW = timezone(timedelta(hours=8))

# 提醒輪詢優先：剩餘流量低於保留額就不做全市場快照。
RESERVE_BYTES = 180_000_000
# 實測一次全市場快照約 7.1 MB。每 2 分鐘抓整天會超過每日約 500 MB 上限，所以改成每 10 分鐘。
EST_DUMP_BYTES = 8_000_000
QUOTES_EVERY_SEC = 600
SNAP_BATCH = 450
SNAP_TIMEOUT_MS = 8000
QUOTES_BUDGET_SEC = 12
_ETF = re.compile(r"^00[0-9]{2,4}[A-Z]?$")


def taipei_now() -> str:
    return datetime.now(TW).strftime("%Y-%m-%d %H:%M:%S")


def is_quote_code(code: str) -> bool:
    """普通股四碼，以及 ETF。ETF 可帶尾碼字母，例如 00631L、00679B、00981A。"""
    if not code:
        return False
    code = str(code).strip().upper()
    if re.fullmatch(r"\d{4}", code) and not code.startswith("00"):
        return True
    return bool(_ETF.fullmatch(code))


def kind_of(code: str) -> str:
    return "ETF" if str(code).upper().startswith("00") else "股票"


def row_from_snap(code: str, name: str, snap: dict, kind: str) -> dict:
    return {
        "代號": code,
        "名稱": name or "",
        "現價": snap.get("close"),
        "開": snap.get("open"),
        "高": snap.get("high"),
        "低": snap.get("low"),
        "漲跌幅": snap.get("change_rate"),
        "均價": snap.get("average_price"),
        "累計量": snap.get("total_volume"),
        "累計金額": snap.get("total_amount"),
        "種類": kind,
    }


def build_payload(rows: list, indices: dict, phase: str, updated: str | None = None) -> dict:
    return {
        "updated": updated or taipei_now(),
        "tz": "Asia/Taipei",
        "phase": phase,
        "indices": indices,
        "count": len(rows),
        "quotes": rows,
        "units": {"累計量": "張", "累計金額": "元", "漲跌幅": "%"},
    }


def remaining_bytes(usage) -> int:
    """Shioaji 1.8.1 的 UsageOut 有 remaining_bytes；沒有就用 limit_bytes - bytes。"""
    remain = getattr(usage, "remaining_bytes", None)
    if remain is not None:
        return int(remain)
    return int(usage.limit_bytes) - int(usage.bytes)


def traffic_allows(usage, reserve: int = RESERVE_BYTES, est: int = EST_DUMP_BYTES) -> tuple[bool, str]:
    """usage 需有 remaining_bytes，或至少有 limit_bytes 與 bytes。查不到就跳過存檔。"""
    try:
        remain = remaining_bytes(usage)
        limit = int(getattr(usage, "limit_bytes", 0) or 0)
    except Exception as ex:
        return False, f"流量查不到：{ex}"
    if remain < est:
        return False, "剩餘流量不夠這次全市場快照"
    if reserve and remain - est < reserve:
        return False, f"剩餘流量 {remain/1e6:.1f} MB，低於提醒保留額，這次不存全市場報價"
    if limit and remain <= 0:
        return False, "今日流量已用完"
    return True, ""


def write_quotes_file(path: str, payload: dict):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)
