"""盤中主程式：python -m dt.run

08:40 左右由 GitHub Actions 啟動 → 登入永豐 → 建觀察池 → 09:00–13:25 每 15 秒抓一次報價
→ 有提醒就通知 → 13:15 結算紙上部位 → 收盤寫當日紀錄。
全程只讀行情，沒有任何下單動作。
"""
from __future__ import annotations
import datetime as dt, json, os, sys, time, traceback
from zoneinfo import ZoneInfo
from .board import LivePusher, snapshot
from .config import Cfg, hm
from .engine import Engine
from .notify import Notifier, alert_subject, alert_text, exit_text, summary_text
from .privacy import install_privacy_guards, redact
from .quotes import alert_reserve_bytes, build_payload, quotes_interval_sec, traffic_allows, write_quotes_file

TW = ZoneInfo("Asia/Taipei")


def log(msg: str):
    print(f"[{dt.datetime.now(TW):%H:%M:%S}] {redact(msg)}", flush=True)


def tod(now: dt.datetime) -> int:
    return now.hour * 3600 + now.minute * 60 + now.second


def main(src=None, clock=None, sleep=time.sleep) -> int:
    """src／clock／sleep 可以換成假的，方便離線把整個流程跑一遍。"""
    install_privacy_guards()
    cfg = Cfg.load()
    clock = clock or (lambda: dt.datetime.now(TW))
    now = clock()
    today = now.date()
    date = today.isoformat()
    day_file = f"data/alerts/{date}.json"
    if today.weekday() >= 5:
        log("週末，不跑"); return 0
    if tod(now) > hm(cfg.t_settle) * 60:
        log("已經過了 13:15，今天不再啟動"); return 0
    if os.path.exists(day_file):
        try:
            if json.load(open(day_file, encoding="utf-8")).get("final"):
                log("今天已經跑完，不重複"); return 0
        except Exception:
            pass

    notifier = Notifier(log)
    log("通知管道：" + ("、".join(notifier.channels()) or "（都沒設定，只會寫在執行紀錄裡）"))

    if src is None:
        from .source_shioaji import SjSource
        src = SjSource(cfg, log)
    try:
        src.connect()
        syms = src.build_universe(today)
    except Exception as ex:
        log("連線或建觀察池失敗：\n" + redact(traceback.format_exc()))
        notifier.send("⚠ 當沖提醒今天沒啟動成功", f"原因：{type(ex).__name__}: {redact(ex)}\n請到 GitHub 的 Actions 看詳細紀錄。")
        return 1
    if not syms:
        notifier.send("⚠ 當沖提醒：觀察池是空的", "日線資料或商品檔抓不到，今天不會有提醒。"); return 1

    eng = Engine(cfg, date, syms)
    eng.restore(day_file)
    live = LivePusher(log); live.setup()
    quotes_ready = False
    try:
        if hasattr(src, "prepare_quote_universe"):
            quotes_ready = src.prepare_quote_universe() > 0
    except Exception as ex:
        log(f"報價存檔準備失敗（提醒照常）：{type(ex).__name__}: {redact(ex)}")
    last_quotes = 0
    last_quotes_payload = None
    quote_fails = 0
    quote_skip_until = 0
    quotes_every = quotes_interval_sec(cfg)

    # 等開盤
    open_sec = hm(cfg.t_open) * 60
    while tod(clock()) < open_sec + 3:
        sleep(1)
    now = clock()
    late = tod(now) > open_sec + 75
    filled = 0
    if late:
        log("開盤後才啟動，先補今天稍早的 K 線")
        filled = src.backfill(syms, eng.regime, today, tod(now) // 60)
    notifier.send(f"當沖提醒已啟動 {date}",
                  f"觀察 {len(syms)} 檔，通知管道：{'、'.join(notifier.channels()) or '無'}。"
                  + (f"（今天是開盤後才啟動：{filled}/{len(syms)} 檔補回了稍早的 K 線；沒補回的，今天不會有開盤區間與跌破今日低點的提醒）" if late else ""))

    end_sec = hm(cfg.t_stop) * 60 + 60
    errs = stale = 0
    last_board = last_save = 0
    seen_trade = False
    while True:
        now = clock()
        t = tod(now)
        if t >= end_sec:
            break
        try:
            snaps, idx, otc = src.poll(today)
            errs = 0
        except Exception as ex:
            errs += 1
            log(f"抓價失敗（第 {errs} 次）：{type(ex).__name__}: {redact(ex)}")
            if errs == 20:
                notifier.send("⚠ 當沖提醒：報價連續抓不到", "已連續失敗 20 次，提醒可能中斷，請看 Actions 紀錄。")
            if errs >= 120:
                break
            sleep(cfg.poll_sec); continue
        if not seen_trade:
            seen_trade = any((s.get("total_volume") or 0) > 0 for s in snaps.values())
            if not seen_trade:
                stale += 1
                if t > open_sec + 600 and stale > 20:
                    log("開盤 10 分鐘後還沒有今天的成交，判定休市"); notifier.send(f"今天休市，當沖提醒不啟動 {date}", "")
                    src.logout(); return 0
        eng.step(t, snaps, idx, otc)
        for a in eng.new_alerts:
            if a["notify"]:
                notifier.send(alert_subject(a), alert_text(a))
            elif cfg.notify_observe and a["strict"] and a["status"] != "失效":
                notifier.send("（觀察）" + alert_subject(a), "沒過門檻：\n" + "\n".join(a["blocked"]))
        outs = [a for a in eng.events if a["notify"]]
        if outs:
            notifier.send("出場：" + "、".join(f"{a['code']} {a['outcome']} {a['net']:+,}" for a in outs),
                          "\n".join(exit_text(a) for a in outs))
        if t - last_save >= 60 or eng.new_alerts or eng.events:
            eng.save(day_file); last_save = t
        if t - last_board >= cfg.board_push_sec:
            live.push(snapshot(eng, "盤中", {"usage": src.usage() if t % 600 < 60 else None}), last_quotes_payload)
            last_board = t
        if quotes_ready and t >= quote_skip_until and t - last_quotes >= quotes_every:
            payload = _safe_quotes(src, today, "盤中", log,
                                  reserve=alert_reserve_bytes(t, cfg.poll_sec, end_sec),
                                  reused=snaps, reused_idx=idx, reused_otc=otc)
            last_quotes = t
            if payload is None:
                quote_fails += 1
                quote_skip_until = t + min(600, quotes_every * quote_fails)
            else:
                quote_fails = 0
                last_quotes_payload = payload
                live.push(snapshot(eng, "盤中", {"usage": src.usage() if t % 600 < 60 else None}), last_quotes_payload)
        # 睡到下一個 15 秒整點再多 1 秒，確保跨 5 分鐘時抓到的是新的一根
        now = clock()
        nxt = (tod(now) // cfg.poll_sec + 1) * cfg.poll_sec + 1
        sleep(max(0.5, nxt - tod(now) - now.microsecond / 1e6))

    # ── 收盤 ──
    s = eng.summary()
    eng.save(day_file)
    d = json.load(open(day_file, encoding="utf-8")); d["final"] = True; d["usage"] = src.usage(); d["api_calls"] = src.calls
    json.dump(d, open(day_file, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    _append_history(s)
    text = summary_text(s, eng.alerts)
    os.makedirs("data/daily", exist_ok=True)
    open(f"data/daily/{date}.md", "w", encoding="utf-8").write(text + "\n")
    live.push(snapshot(eng, "已收盤", {"usage": src.usage()}), last_quotes_payload)
    notifier.send(f"當沖提醒收盤整理 {date}｜帳戶模擬 {s['帳戶模擬']['淨損益']:+,} 元", text)
    # 收盤整理先送出，再等到 13:31 存收盤價，避免通知被拖到收盤後。
    # 報價商品檔沒準備好就不必空等。收盤存檔時提醒已結束，不再套用盤中保留額。
    if quotes_ready:
        close_sec = hm("13:31") * 60
        while tod(clock()) < close_sec:
            sleep(1)
        close_payload = _safe_quotes(src, today, "收盤", log, reserve=0)
        if close_payload is not None:
            last_quotes_payload = close_payload
            try:
                write_quotes_file(f"data/quotes/{date}.json", close_payload)
            except Exception as ex:
                log(f"收盤報價寫入 main 失敗（提醒已結束）：{type(ex).__name__}: {redact(ex)}")
            live.push(snapshot(eng, "已收盤", {"usage": src.usage()}), last_quotes_payload)
    log(src.usage()); src.logout()
    return 0


def _safe_quotes(src, today, phase: str, log, reserve=None, reused=None, reused_idx=None, reused_otc=None):
    """全市場報價存檔。任何失敗都只記一筆，不往外丟。"""
    try:
        if hasattr(src, "usage_raw"):
            kw = {} if reserve is None else {"reserve": reserve}
            ok, why = traffic_allows(src.usage_raw(), **kw)
            if not ok:
                log(f"報價存檔略過：{why}")
                return None
        if hasattr(src, "poll_market_quotes"):
            try:
                rows, indices = src.poll_market_quotes(today, reused=reused, reused_idx=reused_idx, reused_otc=reused_otc)
            except TypeError:
                rows, indices = src.poll_market_quotes(today)
        elif hasattr(src, "poll_quotes"):
            rows, indices = src.poll_quotes(today)
        else:
            return None
        if not rows:
            log("報價存檔沒有抓到商品")
            return None
        return build_payload(rows, indices, phase)
    except Exception as ex:
        log(f"報價存檔失敗（提醒照常）：{type(ex).__name__}: {redact(ex)}")
        return None


def _append_history(s: dict, path: str = "data/history.json"):
    hist = []
    if os.path.exists(path):
        try: hist = json.load(open(path, encoding="utf-8"))
        except Exception: hist = []
    hist = [h for h in hist if h.get("date") != s["date"]]
    hist.append({"date": s["date"], "regime": s["regime"], "帳戶模擬": s["帳戶模擬"], "嚴格全做": s["嚴格全做"],
                 "全部訊號（含觀察）": s["全部訊號（含觀察）"], "各類型": s["各類型"]})
    hist.sort(key=lambda h: h["date"])
    json.dump(hist, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    sys.exit(main())
