"""全市場普通股與 ETF 報價存檔。失敗不得影響提醒。"""
from __future__ import annotations
import json, os, re, time
from datetime import datetime, timedelta, timezone

TW = timezone(timedelta(hours=8))

# 提醒輪詢優先：盤中依剩餘交易時間保留流量，不夠就不做全市場快照。
# 乾淨實測：200 檔快照約 88,778 bytes，全市場快照 1,019,882 bytes。下面略留餘裕。
EST_DUMP_BYTES = 1_100_000
EST_ALERT_POLL_BYTES = 90_000
QUOTES_EVERY_SEC = 120
SNAP_BATCH = 450
SNAP_TIMEOUT_MS = 8000
QUOTES_BUDGET_SEC = 12
ALERT_RESERVE_PAD = 1.25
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


def quotes_interval_sec(cfg) -> int:
    """config.json 的 quotes_interval_sec；沒寫就每 2 分鐘。最短 30 秒。"""
    try:
        v = int(getattr(cfg, "quotes_interval_sec", QUOTES_EVERY_SEC) or QUOTES_EVERY_SEC)
    except Exception:
        v = QUOTES_EVERY_SEC
    return max(30, v)


def alert_reserve_bytes(now_sec: int, poll_sec: int = 15, stop_sec: int | None = None,
                        poll_bytes: int = EST_ALERT_POLL_BYTES) -> int:
    """依距離 13:26 還剩幾次提醒輪詢，估算還要留給提醒的流量。收盤後為 0。"""
    end = 13 * 3600 + 26 * 60 if stop_sec is None else int(stop_sec)
    remain_sec = max(0, end - int(now_sec))
    polls = remain_sec / max(1, int(poll_sec) or 15)
    return int(polls * max(0, int(poll_bytes)) * ALERT_RESERVE_PAD)


def traffic_allows(usage, reserve: int = 0, est: int = EST_DUMP_BYTES) -> tuple[bool, str]:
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
