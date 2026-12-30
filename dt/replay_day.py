"""用指定交易日的 1 分 K 重播整天提醒。不下單、不啟用 CA、不發通知、不寫 data/。

python -m dt.replay_day [YYYY-MM-DD]
預設重播 2026-12-30。觀察池與前日資料只取該日之前。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
import time
import traceback
from collections import Counter

from .bars import Sym
from .board import snapshot
from .config import Cfg, hm
from .engine import Engine, hhmm
from .notify import summary_text
from .privacy import install_privacy_guards, redact
from .source_shioaji import IDX_OTC, IDX_TSE, SjSource, ts_as_taipei_naive
from .ticks import add_ticks, round_tick

DATE = "2026-12-30"
OUT = "replay_out"
KBAR_SLEEP = 0.12
USAGE_RESERVE_MB = 40.0


def log(msg: str):
    print(redact(msg), flush=True)


def usage_mb(src: SjSource) -> tuple[float | None, float | None]:
    try:
        u = src.api.usage()
        return u.bytes / 1e6, u.limit_bytes / 1e6
    except Exception:
        return None, None


def limit_pair(ref: float) -> tuple[float, float]:
    return round_tick(ref * 1.1, "down"), round_tick(ref * 0.9, "up")


def kbars_to_minutes(k, day: dt.date | None = None) -> list[dict]:
    ts = list(getattr(k, "ts", []) or [])
    if not ts:
        return []
    O, H, L, C = list(k.Open), list(k.High), list(k.Low), list(k.Close)
    V = list(k.Volume) if hasattr(k, "Volume") else [0] * len(ts)
    A = list(k.Amount) if hasattr(k, "Amount") else [0.0] * len(ts)
    out = []
    for i, t in enumerate(ts):
        wall = ts_as_taipei_naive(t)
        if wall is None:
            continue
        if day is not None and wall.date() != day:
            continue
        sod = wall.hour * 3600 + wall.minute * 60 + wall.second
        start_min = sod // 60 - 1  # ts 是該分鐘結束時間
        if start_min < 9 * 60 or start_min >= 13 * 60 + 25:
            continue
        close = float(C[i] or 0)
        if close <= 0:
            continue
        vol = float(V[i] or 0)
        amt = float(A[i] or 0) if i < len(A) else 0.0
        out.append({
            "date": wall.date().isoformat(),
            "start_min": start_min,
            "o": float(O[i]), "h": float(H[i]), "l": float(L[i]), "c": close,
            "v": vol, "amt": amt,
        })
    out.sort(key=lambda x: (x["date"], x["start_min"]))
    return out


def kbars_by_day(k) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for bar in kbars_to_minutes(k, None):
        grouped.setdefault(bar["date"], []).append(bar)
    return grouped


def fetch_kbars(src: SjSource, contract, start: str, end: str, label: str):
    last_ex = None
    for attempt in range(3):
        try:
            k = src.api.kbars(contract, start=start, end=end)
            src.calls += 1
            return k
        except Exception as ex:
            last_ex = ex
            log(f"kbars {label} {start}~{end} 第 {attempt + 1} 次失敗：{type(ex).__name__}: {ex}")
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"kbars {label} 失敗：{last_ex}")


def poll_times(cfg: Cfg) -> list[int]:
    open_sec = hm(cfg.t_open) * 60
    end_sec = hm(cfg.t_stop) * 60 + 60
    t = open_sec + 3
    out = [t]
    t = (t // cfg.poll_sec + 1) * cfg.poll_sec + 1
    while t < end_sec:
        out.append(t)
        t += cfg.poll_sec
    return out


class MinuteBook:
    """把 1 分 K 收成當下可見的累計快照。該分鐘尚未結束前，用該分鐘最終 OHLCV（分鐘內偷看）。"""

    def __init__(self, bars: list[dict], is_index: bool = False):
        self.bars = bars
        self.is_index = is_index
        self.by_start = {b["start_min"]: b for b in bars}
        self.open = bars[0]["o"] if bars else 0.0
        self._prefix = []
        hi = lo = 0.0
        vol = amt = 0.0
        for b in bars:
            hi = b["h"] if not hi else max(hi, b["h"])
            lo = b["l"] if not lo else min(lo, b["l"])
            vol += b["v"]
            amt += b["amt"]
            self._prefix.append((b["start_min"], hi, lo, vol, amt, b["c"], b["o"]))

    def at(self, tod_sec: int) -> dict | None:
        if not self.bars:
            return None
        start_min = tod_sec // 60
        chosen = None
        for row in self._prefix:
            if row[0] <= start_min:
                chosen = row
            else:
                break
        if chosen is None:
            return None
        _, hi, lo, vol, amt, close, _ = chosen
        avg = (amt / (vol * 1000.0)) if (vol and not self.is_index) else close
        snap = {
            "close": close,
            "open": self.open,
            "high": hi,
            "low": lo,
            "average_price": round(avg, 4) if avg else close,
            "total_volume": vol,
            "total_amount": amt,
        }
        if not self.is_index:
            snap["buy_price"] = add_ticks(close, -1)
            snap["sell_price"] = close
        return snap


def clone_sym(s: Sym) -> Sym:
    n = Sym(code=s.code, name=s.name, exch=s.exch, ref=s.ref,
            limit_up=s.limit_up, limit_down=s.limit_down)
    n.prev_high, n.prev_low = s.prev_high, s.prev_low
    n.prev5_high, n.prev5_low = s.prev5_high, s.prev5_low
    n.ma5, n.ma20 = s.ma5, s.ma20
    n.atr_pct = s.atr_pct
    n.prev_amount, n.avg5_amount, n.prev_lots = s.prev_amount, s.avg5_amount, s.prev_lots
    n.complete_from_open = s.complete_from_open
    return n


def replay_one_day(cfg: Cfg, date: str, syms: dict, books: dict, idx_book, otc_book) -> Engine:
    eng = Engine(cfg, date, {c: clone_sym(s) for c, s in syms.items() if c in books})
    last_report_min = -1
    for t in poll_times(cfg):
        snaps = {}
        for code, book in books.items():
            snap = book.at(t)
            if snap:
                snaps[code] = snap
        idx = idx_book.at(t) if idx_book else None
        otc = otc_book.at(t) if otc_book else None
        eng.step(t, snaps, idx, otc)
        if eng.minute != last_report_min and eng.minute % 30 == 0:
            log(f"{date} 重播到 {hhmm(eng.minute, eng.sec % 60)} 情境 {eng.regime.side} "
                f"訊號 {len(eng.alerts)} 通知 {sum(1 for a in eng.alerts if a['notify'])}")
            last_report_min = eng.minute
    if not eng.settled:
        settle_sec = hm(cfg.t_settle) * 60 + 1
        snaps = {c: b.at(settle_sec) for c, b in books.items() if b.at(settle_sec)}
        eng.step(settle_sec, snaps, idx_book.at(settle_sec) if idx_book else None,
                 otc_book.at(settle_sec) if otc_book else None)
    return eng


def hist_before(hist: dict, day: str) -> dict:
    out = {}
    for code, rows in hist.items():
        prev = [r for r in rows if r["d"] < day]
        if prev:
            out[code] = prev
    return out


def universe_asof(trad: dict, hist: dict, bad: set, cfg: Cfg, day: str) -> dict:
    """觀察池只用 day 之前的日線。參考價與漲跌停用昨收推算，不用今天商品檔。"""
    cand = []
    prev_hist = hist_before(hist, day)
    for code, (c, exch) in trad.items():
        h = prev_hist.get(code)
        if not h or code in bad:
            continue
        last = h[-1]
        try:
            last_c = float(last["c"])
        except Exception:
            continue
        if not math.isfinite(last_c) or last_c <= 0:
            continue
        prev_amt = last["amt"]
        avg5 = sum(x["amt"] for x in h[-5:]) / len(h[-5:])
        lots = prev_amt / (last_c * 1000) if last_c else 0
        if lots < cfg.prev_lots_min:
            continue
        if exch == "OTC":
            rng = (last["h"] - last["l"]) / last_c
            if prev_amt < cfg.otc_amount_min or rng < cfg.otc_range_min:
                continue
        elif max(prev_amt, avg5) < cfg.prev_amount_min:
            continue
        ref = last_c
        up, dn = limit_pair(ref)
        name = ""
        try:
            name = str(getattr(c, "name", "") or "")
        except Exception:
            name = ""
        s = Sym(code=code, name=name, exch=exch, ref=ref, limit_up=up, limit_down=dn)
        s.prev_high, s.prev_low = last["h"], last["l"]
        s.prev5_high, s.prev5_low = max(x["h"] for x in h[-5:]), min(x["l"] for x in h[-5:])
        s.ma5 = round(sum(x["c"] for x in h[-5:]) / len(h[-5:]), 2)
        s.ma20 = round(sum(x["c"] for x in h[-20:]) / 20, 2) if len(h) >= 20 else 0.0
        trs = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(h[:-1], h[1:])][-14:]
        s.atr_pct = (sum(trs) / len(trs) / last_c) if trs else None
        s.prev_amount, s.avg5_amount, s.prev_lots = prev_amt, avg5, lots
        cand.append(s)
    cand.sort(key=lambda x: -x.prev_amount)
    cand = cand[:cfg.universe_size]
    return {s.code: s for s in cand}


def fetch_daily_until(src: SjSource, last_inclusive: dt.date, n: int = 45) -> tuple[dict, list[str]]:
    """抓 last_inclusive（含）以前的日線。回傳 code→由舊到新、以及交易日清單。"""
    rows: dict = {}
    dates: list[str] = []
    d, got, tries = last_inclusive, 0, 0
    while got < n and tries < 90:
        tries += 1
        if d.weekday() < 5:
            try:
                q = src.api.daily_quotes(date=d)
                src.calls += 1
                codes = list(q.Code)
            except TypeError:
                q = src.api.daily_quotes(date=d.isoformat())
                src.calls += 1
                codes = list(q.Code)
            except Exception as ex:
                log(f"daily_quotes {d} 失敗：{ex}")
                codes = []
                q = None
            if codes:
                got += 1
                dates.append(d.isoformat())
                O, H, L, C, A = list(q.Open), list(q.High), list(q.Low), list(q.Close), list(q.Amount)
                for i, code in enumerate(codes):
                    try:
                        close = float(C[i])
                    except Exception:
                        continue
                    if close and H[i] and L[i] and math.isfinite(close) and close > 0:
                        rows.setdefault(str(code), []).append(
                            {"d": d.isoformat(), "o": O[i], "h": H[i], "l": L[i], "c": close, "amt": float(A[i] or 0)})
        d -= dt.timedelta(days=1)
    for v in rows.values():
        v.reverse()
    dates.sort()
    log(f"日線抓到 {got} 個交易日、{len(rows)} 檔；最後 {dates[-1] if dates else '無'}")
    return rows, dates


def main(argv: list[str] | None = None) -> int:
    install_privacy_guards()
    argv = list(sys.argv[1:] if argv is None else argv)
    date = argv[0] if argv else DATE
    day = dt.date.fromisoformat(date)
    os.makedirs(OUT, exist_ok=True)
    cfg = Cfg.load()
    src = SjSource(cfg, log=log)
    try:
        src.connect()
        used, limit = usage_mb(src)
        log(f"登入完成；simulation=False；未啟用 CA、未訂閱委託回報；{src.usage()}")
        if used is not None and limit is not None and (limit - used) < USAGE_RESERVE_MB:
            raise RuntimeError(f"剩餘流量不足：已用 {used:.1f} MB／上限 {limit:.0f} MB")

        hist, _ = fetch_daily_until(src, day - dt.timedelta(days=1), n=25)
        trad = src.tradable()
        bad = src.punished()
        src.contracts = {code: trad[code][0] for code in trad}
        syms = universe_asof(trad, hist, bad, cfg, date)
        if not syms:
            raise RuntimeError("觀察池是空的")
        log(f"觀察池 {len(syms)} 檔")

        books: dict[str, MinuteBook] = {}
        for i, (code, s) in enumerate(syms.items(), 1):
            raw = fetch_kbars(src, src.contracts[code], date, date, code)
            bars = kbars_to_minutes(raw, day)
            if bars:
                if bars[0]["start_min"] != hm(cfg.t_open):
                    s.complete_from_open = False
                books[code] = MinuteBook(bars)
            if i % 20 == 0:
                log(f"已抓個股分 K {i}/{len(syms)}")
            time.sleep(KBAR_SLEEP)

        idx_book = MinuteBook(kbars_to_minutes(fetch_kbars(src, src.idx_tse, date, date, IDX_TSE), day), is_index=True)
        time.sleep(KBAR_SLEEP)
        otc_bars = kbars_to_minutes(fetch_kbars(src, src.idx_otc, date, date, IDX_OTC), day)
        otc_book = MinuteBook(otc_bars, is_index=True) if otc_bars else None
        eng = replay_one_day(cfg, date, {c: s for c, s in syms.items() if c in books}, books, idx_book, otc_book)
        text = summary_text(eng.summary(), eng.alerts)
        with open(os.path.join(OUT, "summary.md"), "w", encoding="utf-8") as f:
            f.write(text + "\n")
        log(text)
        log(src.usage())
        return 0
    except Exception:
        log("重播失敗：\n" + traceback.format_exc())
        return 1
    finally:
        try:
            src.logout()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
