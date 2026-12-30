"""回測截至指定日（含）最近 N 個交易日的放行提醒。

python -m dt.backtest_days [結束日] [天數]
預設 2026-12-30、10 天。不下單、不啟用 CA、不發通知、不寫入正式 data/alerts。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import sys
import time
import traceback
from .config import Cfg, hm
from .privacy import install_privacy_guards, redact
from .replay_day import (
    KBAR_SLEEP, USAGE_RESERVE_MB, MinuteBook, fetch_daily_until, fetch_kbars,
    kbars_by_day, log, replay_one_day, universe_asof, usage_mb,
)
from .source_shioaji import IDX_OTC, IDX_TSE, SjSource

END = "2026-12-30"
DAYS = 10
OUT = "replay_out"
PREV_1230 = {
    "code": "3706", "name": "神達", "kind": "FVG", "side": "多",
    "entry": 70.3, "stop": 69.0, "target": 72.2, "exit": 69.6,
    "outcome": "13:15 結算", "net": -1060, "locked_at": "10:10:01",
}


def _stat(rows: list[dict]) -> dict:
    n = len(rows)
    wins = [r for r in rows if (r.get("淨損益") or 0) > 0]
    net = sum(r.get("淨損益") or 0 for r in rows)
    return {
        "筆數": n,
        "賺": len(wins),
        "賠": n - len(wins),
        "勝率": (len(wins) / n) if n else None,
        "淨損益": net,
        "平均每筆": (net / n) if n else None,
    }


def _max_drawdown(rows: list[dict]) -> float:
    eq = peak = 0.0
    dd = 0.0
    for r in rows:
        eq += r.get("淨損益") or 0
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return dd


def _drop_best_days(day_pnl: dict[str, float], k: int = 3) -> tuple[list[str], float]:
    ranked = sorted(day_pnl.items(), key=lambda x: (-x[1], x[0]))
    drop = [d for d, _ in ranked[:k]]
    remain = sum(v for d, v in day_pnl.items() if d not in drop)
    return drop, remain


def _fmt_pct(x):
    return "N/A" if x is None else f"{x * 100:.1f}%"


def _fmt_num(x, digits=0):
    if x is None:
        return "N/A"
    if digits == 0:
        return f"{x:+,.0f}" if isinstance(x, (int, float)) else str(x)
    return f"{x:,.{digits}f}"


def write_csv(path: str, rows: list[dict]):
    fields = ["日期", "鎖定時間", "代號", "名稱", "策略", "多空", "進場", "停損", "停利",
              "出場時間", "出場價格", "出場原因", "毛損益", "成本", "淨損益", "帳戶模擬"]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def compare_1230(notified: list[dict]) -> dict:
    got = [{
        "code": a["code"], "name": a["name"], "kind": a["kind"], "side": a["side"],
        "entry": a["entry"], "stop": a["stop"], "target": a["target"], "exit": a["exit"],
        "outcome": a["outcome"], "net": a["net"], "locked_at": a["locked_at"],
    } for a in notified]
    ok = (
        len(got) == 1
        and got[0]["code"] == PREV_1230["code"]
        and got[0]["kind"] == PREV_1230["kind"]
        and got[0]["side"] == PREV_1230["side"]
        and got[0]["entry"] == PREV_1230["entry"]
        and got[0]["stop"] == PREV_1230["stop"]
        and got[0]["target"] == PREV_1230["target"]
        and got[0]["exit"] == PREV_1230["exit"]
        and got[0]["net"] == PREV_1230["net"]
    )
    return {"match": ok, "previous": PREV_1230, "current": got}


def main(argv: list[str] | None = None) -> int:
    install_privacy_guards()
    argv = list(sys.argv[1:] if argv is None else argv)
    end = argv[0] if argv else END
    n_days = int(argv[1]) if len(argv) > 1 else DAYS
    end_d = dt.date.fromisoformat(end)
    os.makedirs(OUT, exist_ok=True)
    cfg = Cfg.load()
    src = SjSource(cfg, log=log)
    notes = [
        "規則、門檻、成本、引擎邏輯未改。",
        "每天觀察池、均線、前 5 日高低、ATR、參考價、漲跌停只用該日之前的日線；參考價＝昨收，漲跌停＝昨收 ±10% 依升降單位取整。",
        "當沖資格來自目前商品檔，無法還原各歷史日當天是否可當沖（存活者／資格偏差）。",
        "處置股清單是執行當下的名單，不是各歷史日當天的名單。",
        "已下市或後來不能當沖的股票不會出現在目前商品檔。",
        "盤中路徑用 1 分 K 合成，與每 15 秒快照不同。",
    ]
    try:
        src.connect()
        used0, limit = usage_mb(src)
        log(f"登入完成；simulation=False；未啟用 CA、未訂閱委託回報；{src.usage()}")
        if used0 is not None and limit is not None and (limit - used0) < USAGE_RESERVE_MB:
            raise RuntimeError(f"剩餘流量不足：已用 {used0:.1f} MB／上限 {limit:.0f} MB")

        hist, all_dates = fetch_daily_until(src, end_d, n=max(45, n_days + 25))
        trade_days = [d for d in all_dates if d <= end]
        if end not in trade_days:
            raise RuntimeError(f"{end} 不是交易日或抓不到日線")
        chosen = trade_days[-n_days:]
        if len(chosen) < n_days:
            notes.append(f"日線只夠 {len(chosen)} 個交易日，少於要求的 {n_days} 天。")
        log(f"回測交易日 {chosen[0]} ～ {chosen[-1]}，共 {len(chosen)} 天")

        trad = src.tradable()
        bad = src.punished()
        src.contracts = {code: trad[code][0] for code in trad}
        log(f"目前可當沖普通股 {len(trad)} 檔；目前處置股 {len(bad)} 檔")

        universes = {}
        union = []
        seen = set()
        for day in chosen:
            uni = universe_asof(trad, hist, bad, cfg, day)
            universes[day] = uni
            for code in uni:
                if code not in seen:
                    seen.add(code)
                    union.append(code)
            last_prev = max((r["d"] for rows in hist.values() for r in rows if r["d"] < day), default=None)
            log(f"{day} 觀察池 {len(uni)} 檔；前日資料最後 {last_prev}")
            if last_prev and last_prev >= day:
                raise RuntimeError(f"{day} 用到了當日或未來日線")

        used1, _ = usage_mb(src)
        log(f"日線與商品檔後流量：{src.usage()}")

        start, stop = chosen[0], chosen[-1]
        stock_bars: dict[str, dict[str, list]] = {}
        missing_fetch = []
        for i, code in enumerate(union, 1):
            used_now, lim_now = usage_mb(src)
            if used_now is not None and lim_now is not None and (lim_now - used_now) < USAGE_RESERVE_MB:
                notes.append(f"流量接近上限，個股分 K 停在 {i-1}/{len(union)}。已用 {used_now:.1f} MB。")
                log(notes[-1])
                missing_fetch.extend(union[i - 1:])
                break
            try:
                raw = fetch_kbars(src, src.contracts[code], start, stop, code)
                stock_bars[code] = kbars_by_day(raw)
            except Exception as ex:
                missing_fetch.append(code)
                log(f"個股分 K 失敗 {code}：{type(ex).__name__}: {ex}")
            if i % 20 == 0:
                log(f"已抓個股分 K {i}/{len(union)}；{src.usage()}")
            time.sleep(KBAR_SLEEP)

        idx_by_day, otc_by_day = {}, {}
        try:
            idx_by_day = kbars_by_day(fetch_kbars(src, src.idx_tse, start, stop, IDX_TSE))
            log(f"加權指數分 K 涵蓋 {len(idx_by_day)} 天")
        except Exception as ex:
            notes.append(f"加權指數分 K 失敗：{type(ex).__name__}: {ex}")
        time.sleep(KBAR_SLEEP)
        try:
            otc_by_day = kbars_by_day(fetch_kbars(src, src.idx_otc, start, stop, IDX_OTC))
            log(f"櫃買指數分 K 涵蓋 {len(otc_by_day)} 天")
        except Exception as ex:
            notes.append(f"櫃買指數分 K 失敗：{type(ex).__name__}: {ex}")

        day_reports = []
        csv_rows = []
        ran_days = []
        for day in chosen:
            uni = universes[day]
            books = {}
            missing = []
            for code, s in uni.items():
                bars = (stock_bars.get(code) or {}).get(day) or []
                if not bars:
                    missing.append(code)
                    continue
                if bars[0]["start_min"] != hm(cfg.t_open):
                    s.complete_from_open = False
                books[code] = MinuteBook(bars)
            idx_bars = idx_by_day.get(day) or []
            otc_bars = otc_by_day.get(day) or []
            if not books or not idx_bars:
                notes.append(f"{day} 資料不足，略過（個股 {len(books)}、指數 {len(idx_bars)}）")
                log(notes[-1])
                continue
            idx_book = MinuteBook(idx_bars, is_index=True)
            otc_book = MinuteBook(otc_bars, is_index=True) if otc_bars else None
            eng = replay_one_day(cfg, day, {c: uni[c] for c in books}, books, idx_book, otc_book)
            summary = eng.summary()
            acct_ids = set(summary["帳戶模擬"].get("ids") or [])
            notified = [a for a in eng.alerts if a.get("notify")]
            ran_days.append(day)
            day_reports.append({
                "date": day,
                "universe": len(uni),
                "replayed": len(books),
                "missing": missing,
                "notify": len(notified),
                "summary": {
                    "regime": summary["regime"],
                    "regime_flips": summary["regime_flips"],
                    "嚴格全做": summary["嚴格全做"],
                    "帳戶模擬": summary["帳戶模擬"],
                },
            })
            for a in notified:
                csv_rows.append({
                    "日期": day,
                    "鎖定時間": a.get("locked_at"),
                    "代號": a.get("code"),
                    "名稱": a.get("name"),
                    "策略": a.get("kind"),
                    "多空": a.get("side"),
                    "進場": a.get("entry"),
                    "停損": a.get("stop"),
                    "停利": a.get("target"),
                    "出場時間": a.get("exit_time"),
                    "出場價格": a.get("exit"),
                    "出場原因": a.get("outcome"),
                    "毛損益": a.get("gross"),
                    "成本": a.get("cost"),
                    "淨損益": a.get("net"),
                    "帳戶模擬": "是" if a.get("id") in acct_ids else "否",
                    "_id": a.get("id"),
                })
            log(f"{day} 完成：觀察 {len(uni)} 重播 {len(books)} 放行 {len(notified)} "
                f"嚴格淨 {summary['嚴格全做']['淨損益']} 帳戶淨 {summary['帳戶模擬']['淨損益']}")

        csv_rows.sort(key=lambda r: (r["日期"], r["鎖定時間"] or "", r["_id"] or ""))
        write_csv(os.path.join(OUT, "alerts.csv"), csv_rows)

        all_stat = _stat(csv_rows)
        all_stat["最大回撤"] = _max_drawdown(csv_rows)
        long_stat = _stat([r for r in csv_rows if r["多空"] == "多"])
        short_stat = _stat([r for r in csv_rows if r["多空"] == "空"])
        by_kind = {k: _stat([r for r in csv_rows if r["策略"] == k]) for k in ("ORB", "FVG", "跌破今日低點", "區間跌破")}
        acct_rows = [r for r in csv_rows if r["帳戶模擬"] == "是"]
        acct_stat = _stat(acct_rows)
        acct_stat["最大回撤"] = _max_drawdown(acct_rows)

        day_all = {d: 0.0 for d in ran_days}
        day_acct = {d: 0.0 for d in ran_days}
        for r in csv_rows:
            day_all[r["日期"]] = day_all.get(r["日期"], 0) + (r["淨損益"] or 0)
            if r["帳戶模擬"] == "是":
                day_acct[r["日期"]] = day_acct.get(r["日期"], 0) + (r["淨損益"] or 0)
        drop_all, remain_all = _drop_best_days(day_all, 3)
        drop_acct, remain_acct = _drop_best_days(day_acct, 3)
        no_alert_days = [d for d in ran_days if not any(r["日期"] == d for r in csv_rows)]

        check_1230 = None
        if "2026-12-30" in ran_days:
            day_notified = []
            for r in csv_rows:
                if r["日期"] == "2026-12-30":
                    day_notified.append({
                        "code": r["代號"], "name": r["名稱"], "kind": r["策略"], "side": r["多空"],
                        "entry": r["進場"], "stop": r["停損"], "target": r["停利"], "exit": r["出場價格"],
                        "outcome": r["出場原因"], "net": r["淨損益"], "locked_at": r["鎖定時間"],
                    })
            check_1230 = compare_1230(day_notified)
            log("12/30 核對：" + ("與上次一致" if check_1230["match"] else "與上次不一致")
                + " " + json.dumps(check_1230, ensure_ascii=False))

        used2, limit2 = usage_mb(src)
        summary = {
            "end": end,
            "requested_days": n_days,
            "ran_days": ran_days,
            "n_ran": len(ran_days),
            "no_alert_days": no_alert_days,
            "n_no_alert": len(no_alert_days),
            "universe_note": notes,
            "check_1230": check_1230,
            "放行全部": all_stat,
            "做多": long_stat,
            "做空": short_stat,
            "四種訊號": by_kind,
            "帳戶模擬": acct_stat,
            "去掉最賺3天_放行全部": {"拿掉": drop_all, "淨損益": remain_all, "每日": day_all},
            "去掉最賺3天_帳戶模擬": {"拿掉": drop_acct, "淨損益": remain_acct, "每日": day_acct},
            "usage_before_mb": used0,
            "usage_after_daily_mb": used1,
            "usage_after_mb": used2,
            "usage_limit_mb": limit2 or limit,
            "unique_codes_fetched": len(stock_bars),
            "missing_fetch": missing_fetch,
            "days": day_reports,
        }
        with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=1, default=str)

        def line(title, st):
            wr = _fmt_pct(st["勝率"])
            avg = "N/A" if st["平均每筆"] is None else f"{st['平均每筆']:+,.1f}"
            extra = f"，最大回撤 {st['最大回撤']:+,.0f}" if "最大回撤" in st else ""
            return (f"{title}：{st['筆數']} 筆，賺 {st['賺']} 賠 {st['賠']}，勝率 {wr}，"
                    f"淨損益 {st['淨損益']:+,.0f} 元，平均每筆 {avg} 元{extra}")

        md = []
        md.append(f"# 當沖提醒回測摘要（截至 {end}）")
        md.append("")
        md.append(f"- 實際期間：{ran_days[0] if ran_days else '無'} ～ {ran_days[-1] if ran_days else '無'}，共 {len(ran_days)} 個交易日")
        md.append(f"- 沒有任何放行提醒的天數：{len(no_alert_days)}"
                  + (f"（{'、'.join(no_alert_days)}）" if no_alert_days else ""))
        md.append(f"- 流量：開始 {used0:.1f} MB → 結束 {used2:.1f} MB／上限 {(limit2 or limit):.0f} MB")
        if check_1230:
            md.append(f"- 2026-12-30 與上次重播：{'一致' if check_1230['match'] else '不一致'}")
        md.append("")
        md.append("## 放行提醒（notify 為真）")
        md.append("")
        md.append("- " + line("全部", all_stat))
        md.append("- " + line("做多", long_stat))
        md.append("- " + line("做空", short_stat))
        for k, st in by_kind.items():
            md.append("- " + line(k, st))
        md.append("- " + line("帳戶模擬", acct_stat))
        md.append("")
        md.append("## 拿掉最賺的 3 天")
        md.append("")
        md.append(f"- 放行全部：拿掉 {('、'.join(drop_all) or '無')} 後淨損益 {remain_all:+,.0f} 元")
        md.append(f"- 帳戶模擬：拿掉 {('、'.join(drop_acct) or '無')} 後淨損益 {remain_acct:+,.0f} 元")
        md.append("")
        md.append("## 資料限制")
        md.append("")
        for n in notes:
            md.append(f"- {n}")
        md.append("")
        md.append("明細見 alerts.csv。全部都是紙上模擬，每筆一張，已扣成本。")
        text = "\n".join(md) + "\n"
        with open(os.path.join(OUT, "summary.md"), "w", encoding="utf-8") as f:
            f.write(text)
        log("===== 回測摘要 =====")
        log(text)
        return 0
    except Exception:
        log("回測失敗：\n" + traceback.format_exc())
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
