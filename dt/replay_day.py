"""用指定交易日的 1 分 K 重播整天提醒。不下單、不啟用 CA、不發通知、不寫 data/。

python -m dt.replay_day [YYYY-MM-DD]
預設重播 2026-12-30。觀察池與前日資料只取該日之前。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import traceback
from collections import Counter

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
USAGE_RESERVE_MB = 80.0


def log(msg: str):
    print(redact(msg), flush=True)


def _usage_mb(src: SjSource) -> tuple[float | None, float | None]:
    try:
        u = src.api.usage()
        return u.bytes / 1e6, u.limit_bytes / 1e6
    except Exception:
        return None, None


def _limit_pair(ref: float) -> tuple[float, float]:
    return round_tick(ref * 1.1, "down"), round_tick(ref * 0.9, "up")


def _align_prev_day(syms: dict, hist: dict) -> dict:
    """商品檔在收盤後可能已換成隔日參考價；一律改回 12/30 開盤前看得到的昨收。"""
    changed = []
    for code, s in syms.items():
        rows = hist.get(code) or []
        if not rows:
            continue
        yclose = float(rows[-1]["c"] or 0)
        if yclose <= 0:
            continue
        up, dn = _limit_pair(yclose)
        before = (s.ref, s.limit_up, s.limit_down)
        s.ref = yclose
        if not s.limit_up or abs(s.limit_up - up) / up > 0.015:
            s.limit_up = up
        if not s.limit_down or abs(s.limit_down - dn) / max(dn, 1e-9) > 0.015:
            s.limit_down = dn
        if before != (s.ref, s.limit_up, s.limit_down):
            changed.append({
                "code": code,
                "contract_ref": before[0],
                "prev_close": yclose,
                "limit_up": s.limit_up,
                "limit_down": s.limit_down,
            })
    return {"adjusted": len(changed), "samples": changed[:8]}


def _kbars_to_minutes(k, day: dt.date) -> list[dict]:
    ts = list(getattr(k, "ts", []) or [])
    if not ts:
        return []
    O, H, L, C = list(k.Open), list(k.High), list(k.Low), list(k.Close)
    V = list(k.Volume) if hasattr(k, "Volume") else [0] * len(ts)
    A = list(k.Amount) if hasattr(k, "Amount") else [0.0] * len(ts)
    out = []
    for i, t in enumerate(ts):
        wall = ts_as_taipei_naive(t)
        if wall is None or wall.date() != day:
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
            "start_min": start_min,
            "o": float(O[i]), "h": float(H[i]), "l": float(L[i]), "c": close,
            "v": vol, "amt": amt,
        })
    out.sort(key=lambda x: x["start_min"])
    return out


def _index_kbars(k, day: dt.date) -> list[dict]:
    return _kbars_to_minutes(k, day)


def _fetch_kbars(src: SjSource, contract, day: str, label: str) -> list[dict]:
    last_ex = None
    for attempt in range(3):
        try:
            k = src.api.kbars(contract, start=day, end=day)
            src.calls += 1
            return k
        except Exception as ex:
            last_ex = ex
            log(f"kbars {label} 第 {attempt + 1} 次失敗：{type(ex).__name__}: {ex}")
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"kbars {label} 失敗：{last_ex}")


def _poll_times(cfg: Cfg) -> list[int]:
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
        bar = self.by_start.get(chosen[0]) or self.bars[0]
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


def _blocked_reasons(alerts: list) -> list[tuple[str, int]]:
    c = Counter()
    for a in alerts:
        if a.get("notify"):
            continue
        reasons = a.get("blocked") or []
        if a.get("status") == "失效" and a.get("outcome"):
            reasons = [a["outcome"]] + list(reasons)
        if not reasons:
            if a.get("merged_into"):
                reasons = ["同一檔同方向已有提醒，合併不重複通知"]
            elif a.get("verdict") == "可提醒" and not a.get("strict"):
                reasons = ["格子類訊號只顯示不推播"]
            else:
                reasons = ["未通知（無擋下原因）"]
        for r in reasons:
            key = str(r).split("：", 1)[0]
            c[key] += 1
    return c.most_common(12)


def _alert_row(a: dict, acct_ids: set) -> dict:
    return {
        "id": a.get("id"),
        "帳戶模擬": a.get("id") in acct_ids,
        "locked_at": a.get("locked_at"),
        "sig_time": a.get("sig_time"),
        "code": a.get("code"),
        "name": a.get("name"),
        "kind": a.get("kind"),
        "side": a.get("side"),
        "entry": a.get("entry"),
        "stop": a.get("stop"),
        "target": a.get("target"),
        "exit_time": a.get("exit_time"),
        "exit": a.get("exit"),
        "outcome": a.get("outcome"),
        "status": a.get("status"),
        "net": a.get("net"),
        "notify": a.get("notify"),
        "verdict": a.get("verdict"),
        "blocked": a.get("blocked"),
    }


def main(argv: list[str] | None = None) -> int:
    install_privacy_guards()
    argv = list(sys.argv[1:] if argv is None else argv)
    date = argv[0] if argv else DATE
    day = dt.date.fromisoformat(date)
    os.makedirs(OUT, exist_ok=True)
    anomalies: list[str] = []
    cfg = Cfg.load()
    src = SjSource(cfg, log=log)
    try:
        src.connect()
        used, limit = _usage_mb(src)
        log(f"登入完成；simulation=False；未啟用 CA、未訂閱委託回報；{src.usage()}")
        if used is not None and limit is not None and (limit - used) < USAGE_RESERVE_MB:
            raise RuntimeError(f"剩餘流量不足：已用 {used:.1f} MB／上限 {limit:.0f} MB")

        hist = src.daily(day)
        last_hist_dates = sorted({row["d"] for rows in hist.values() for row in rows[-1:]})
        if last_hist_dates and last_hist_dates[-1] >= date:
            anomalies.append(f"日線最後日期含 {last_hist_dates[-1]}，疑似用到當日或未來資料")
        log(f"前日資料最後交易日：{last_hist_dates[-1] if last_hist_dates else '無'}")

        syms = src.build_universe(day)
        if not syms:
            raise RuntimeError("觀察池是空的")
        adj = _align_prev_day(syms, hist)
        log(f"觀察池 {len(syms)} 檔；參考價改回昨收 {adj['adjusted']} 檔")

        books: dict[str, MinuteBook] = {}
        missing = []
        vol_diag = None
        for i, (code, s) in enumerate(syms.items(), 1):
            try:
                raw = _fetch_kbars(src, src.contracts[code], date, code)
                bars = _kbars_to_minutes(raw, day)
                if not bars:
                    missing.append(code)
                    s.complete_from_open = False
                else:
                    if bars[0]["start_min"] != hm(cfg.t_open):
                        s.complete_from_open = False
                        anomalies.append(f"{code} 第一根不是 09:00（start_min={bars[0]['start_min']}）")
                    books[code] = MinuteBook(bars)
                    if vol_diag is None and code == "2330":
                        vol_sum = sum(b["v"] for b in bars)
                        amt_sum = sum(b["amt"] for b in bars)
                        implied = (amt_sum / (vol_sum * 1000.0)) if vol_sum else None
                        vol_diag = {
                            "code": code, "bars": len(bars), "first_start": bars[0]["start_min"],
                            "last_start": bars[-1]["start_min"], "vol_sum": vol_sum, "amt_sum": amt_sum,
                            "amount_over_vol_lots": implied,
                            "sample": bars[0],
                        }
            except Exception as ex:
                missing.append(code)
                s.complete_from_open = False
                anomalies.append(f"個股 kbars 失敗 {code}：{type(ex).__name__}: {ex}")
            if i % 20 == 0:
                log(f"已抓個股分 K {i}/{len(syms)}")
            time.sleep(KBAR_SLEEP)

        idx_book = otc_book = None
        try:
            raw = _fetch_kbars(src, src.idx_tse, date, IDX_TSE)
            idx_bars = _index_kbars(raw, day)
            if not idx_bars:
                anomalies.append("加權指數沒有當日 1 分 K")
            else:
                idx_book = MinuteBook(idx_bars, is_index=True)
                log(f"加權指數分 K {len(idx_bars)} 根，開 {idx_book.open} 收 {idx_bars[-1]['c']}")
        except Exception as ex:
            anomalies.append(f"加權指數 kbars 失敗：{type(ex).__name__}: {ex}")
        time.sleep(KBAR_SLEEP)
        try:
            raw = _fetch_kbars(src, src.idx_otc, date, IDX_OTC)
            otc_bars = _index_kbars(raw, day)
            if not otc_bars:
                anomalies.append("櫃買指數沒有當日 1 分 K")
            else:
                otc_book = MinuteBook(otc_bars, is_index=True)
                log(f"櫃買指數分 K {len(otc_bars)} 根，開 {otc_book.open} 收 {otc_bars[-1]['c']}")
        except Exception as ex:
            anomalies.append(f"櫃買指數 kbars 失敗：{type(ex).__name__}: {ex}")

        if missing:
            anomalies.append(f"{len(missing)} 檔沒有可用分 K：{','.join(missing[:20])}")
        log(f"可重播個股 {len(books)}/{len(syms)}；缺資料 {len(missing)} 檔")
        if vol_diag:
            log("2330 分 K 單位診斷：" + json.dumps(vol_diag, ensure_ascii=False, default=str))

        eng = Engine(cfg, date, {c: s for c, s in syms.items() if c in books})
        polls = _poll_times(cfg)
        last_report_min = -1
        for t in polls:
            snaps = {}
            start_min = t // 60
            for code, book in books.items():
                snap = book.at(t)
                if snap:
                    snaps[code] = snap
            idx = idx_book.at(t) if idx_book else None
            otc = otc_book.at(t) if otc_book else None
            try:
                eng.step(t, snaps, idx, otc)
            except Exception:
                anomalies.append("引擎 step 例外：\n" + traceback.format_exc())
                raise
            if start_min != last_report_min and start_min % 15 == 0:
                log(f"重播到 {hhmm(eng.minute, eng.sec % 60)} 情境 {eng.regime.side} 訊號 {len(eng.alerts)} 通知 {sum(1 for a in eng.alerts if a['notify'])}")
                last_report_min = start_min

        if not eng.settled:
            # 13:15 之後若沒踩到結算分鐘，補一次，但不改引擎規則
            settle_sec = hm(cfg.t_settle) * 60 + 1
            snaps = {c: b.at(settle_sec) for c, b in books.items() if b.at(settle_sec)}
            eng.step(settle_sec, snaps, idx_book.at(settle_sec) if idx_book else None,
                     otc_book.at(settle_sec) if otc_book else None)
            anomalies.append("重播結束時引擎尚未結算，已補跑 13:15:01")

        summary = eng.summary()
        acct_ids = set(summary["帳戶模擬"].get("ids") or [])
        notified = [_alert_row(a, acct_ids) for a in eng.alerts if a.get("notify")]
        live = snapshot(eng, "已收盤（1分K重播）", {"usage": src.usage(), "replay": True})
        blocked = _blocked_reasons(eng.alerts)
        used2, limit2 = _usage_mb(src)
        report = {
            "date": date,
            "source": "Shioaji kbars 1分K 合成快照",
            "universe": len(syms),
            "replayed": len(books),
            "missing_kbars": missing,
            "prev_day_last": last_hist_dates[-1] if last_hist_dates else None,
            "ref_adjust": adj,
            "vol_diag": vol_diag,
            "usage_before_mb": used,
            "usage_after_mb": used2,
            "usage_limit_mb": limit2 or limit,
            "polls": len(polls),
            "summary": summary,
            "notified": notified,
            "blocked_top": blocked,
            "anomalies": anomalies,
            "notes": [
                "正式盤中每 15 秒抓快照；本次用 1 分 K 合成，同一分鐘內 4 次輪詢共用該分鐘收盤與高低。",
                "kbars 時間戳是該分鐘結束時間；合成時把結束戳減 1 分鐘當作開始分鐘。",
                "買賣價由收盤價合成 1 tick 價差，不是真實委託簿。",
                "大盤均價是對合成後的指數點做時間平均，與盤中 15 秒取樣不會完全相同。",
                "停損停利看得到該分鐘高低，但不知道分鐘內先碰到哪一邊；同一輪同時碰到仍先算停損。",
            ],
        }
        with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(OUT, "alerts.json"), "w", encoding="utf-8") as f:
            json.dump(eng.alerts, f, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(OUT, "live.json"), "w", encoding="utf-8") as f:
            json.dump(live, f, ensure_ascii=False)
        text = summary_text(summary, eng.alerts)
        with open(os.path.join(OUT, "summary.md"), "w", encoding="utf-8") as f:
            f.write(text + "\n")
        log("===== 重播摘要 =====")
        log(text)
        log("擋下原因前幾名：" + json.dumps(blocked, ensure_ascii=False))
        log(f"通知筆數 {len(notified)}；異常 {len(anomalies)}")
        log(src.usage())
        return 0
    except Exception:
        log("重播失敗：\n" + traceback.format_exc())
        with open(os.path.join(OUT, "error.txt"), "w", encoding="utf-8") as f:
            f.write(redact(traceback.format_exc()))
        return 1
    finally:
        try:
            src.logout()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
