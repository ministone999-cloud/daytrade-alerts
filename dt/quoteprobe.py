"""暫時實測：200 檔快照與全市場快照各兩次。不下單、不發通知、不寫正式資料。"""
from __future__ import annotations
import datetime as dt, time
from zoneinfo import ZoneInfo
from .config import Cfg
from .privacy import install_privacy_guards, redact
from .quotes import kind_of
from .source_shioaji import SNAP_FIELDS, SjSource, _get

TW = ZoneInfo("Asia/Taipei")
IDLE_SEC = 20
SETTLE_QUIET_SEC = 12
SETTLE_TIMEOUT_SEC = 45


def _usage(src):
    u = src.usage_raw()
    return int(u.bytes), int(u.limit_bytes), int(getattr(u, "remaining_bytes", u.limit_bytes - u.bytes))


def _wait_usage_stable(src, label: str):
    """usage() 可能晚幾秒才入帳。等到連續安靜一段時間再讀。"""
    last, limit, remain = _usage(src)
    quiet = 0
    t0 = time.time()
    while time.time() - t0 < SETTLE_TIMEOUT_SEC:
        time.sleep(2)
        cur, limit, remain = _usage(src)
        if cur == last:
            quiet += 2
            if quiet >= SETTLE_QUIET_SEC:
                print(f"{label} 流量已穩定：已用 {cur} bytes（{cur/1e6:.2f} MB）")
                return cur, limit, remain
        else:
            print(f"{label} 流量入帳 {cur - last} bytes，目前已用 {cur} bytes")
            last = cur
            quiet = 0
    print(f"{label} 等待流量穩定逾時，先用目前值 {last} bytes")
    return last, limit, remain


def _pick_alert_contracts(src, n: int = 200) -> list:
    """取 200 檔四碼普通股，模擬提醒輪詢的快照規模；不抓日線，避免把日線流量算進快照。"""
    out = []
    for exch in ("TSE", "OTC"):
        try:
            grp = list(src._group("Stocks", exch))
        except Exception:
            continue
        for c in grp:
            code = str(_get(c, "code", ""))
            if len(code) == 4 and code.isdigit() and not code.startswith("00"):
                out.append(c)
            if len(out) >= n:
                return out
    return out


def _snap_n(src, contracts) -> int:
    extra = [x for x in (src.idx_tse, src.idx_otc) if x is not None]
    allc = list(contracts) + extra
    got = 0
    for i in range(0, len(allc), 450):
        res = src.api.snapshots(allc[i:i + 450])
        src.calls += 1
        got += sum(1 for r in res if _get(r, "code") is not None)
        _ = SNAP_FIELDS
    return got


def _idle_check(src, label: str):
    b0, _, _ = _usage(src)
    time.sleep(IDLE_SEC)
    b1, limit, remain = _usage(src)
    delta = b1 - b0
    print(f"{label} 靜置 {IDLE_SEC} 秒流量差 {delta} bytes（{delta/1e6:.4f} MB）；已用 {b1/1e6:.2f} MB／上限 {limit/1e6:.0f} MB，剩餘 {remain/1e6:.2f} MB")
    return delta


def main() -> int:
    install_privacy_guards()
    src = SjSource(Cfg.load(), log=lambda m: print(redact(m), flush=True))
    src.connect()
    after_login, limit, remain = _usage(src)
    print(f"登入與商品檔後立刻讀到已用 {after_login/1e6:.2f} MB／上限 {limit/1e6:.0f} MB，剩餘 {remain/1e6:.2f} MB")
    _wait_usage_stable(src, "登入後")
    idle_before = _idle_check(src, "量測前")

    contracts = _pick_alert_contracts(src, 200)
    print(f"200 檔樣本 {len(contracts)} 檔")
    poll_stats = []
    for i in (1, 2):
        b0, _, _ = _wait_usage_stable(src, f"200 檔第 {i} 次前")
        t0 = time.time()
        got = _snap_n(src, contracts)
        sec = time.time() - t0
        b1, _, _ = _wait_usage_stable(src, f"200 檔第 {i} 次後")
        used = b1 - b0
        poll_stats.append(used)
        print(f"200 檔快照第 {i} 次：{got} 筆，{sec:.2f} 秒，流量 {used} bytes（{used/1e6:.4f} MB）")

    t0 = time.time()
    n = src.prepare_quote_universe()
    prep_sec = time.time() - t0
    after_prep, _, _ = _wait_usage_stable(src, "全市場商品檔後")
    print(f"全市場商品檔 {n} 檔，準備 {prep_sec:.2f} 秒；準備後已用 {after_prep/1e6:.2f} MB")
    etf_codes = [c for c in src.quote_contracts if kind_of(c) == "ETF"]
    print(f"其中 ETF {len(etf_codes)} 檔")

    today = dt.datetime.now(TW).date()
    market_stats = []
    for i in (1, 2):
        b0, _, _ = _wait_usage_stable(src, f"全市場第 {i} 次前")
        t1 = time.time()
        rows, indices = src.poll_market_quotes(today)
        snap_sec = time.time() - t1
        b1, _, _ = _wait_usage_stable(src, f"全市場第 {i} 次後")
        used = b1 - b0
        market_stats.append(used)
        named = sum(1 for r in rows if r.get("名稱"))
        etf_rows = sum(1 for r in rows if r.get("種類") == "ETF")
        print(f"全市場快照第 {i} 次：{len(rows)} 檔，ETF {etf_rows} 檔，有名稱 {named} 檔，指數 {len(indices)} 檔，{snap_sec:.2f} 秒，流量 {used} bytes（{used/1e6:.4f} MB）")

    idle_after = _idle_check(src, "量測後")
    end_used, limit, remain = _usage(src)
    print(f"結束時已用 {end_used/1e6:.2f} MB／上限 {limit/1e6:.0f} MB，剩餘 {remain/1e6:.2f} MB")
    if poll_stats:
        print(f"200 檔兩次平均 {sum(poll_stats)/len(poll_stats):.0f} bytes")
    if market_stats:
        print(f"全市場兩次平均 {sum(market_stats)/len(market_stats):.0f} bytes")
    if idle_before > 50_000 or idle_after > 50_000:
        print("警告：靜置期間流量仍在增加，這次量測可能被其他連線污染")
        src.logout()
        return 2
    src.logout()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
