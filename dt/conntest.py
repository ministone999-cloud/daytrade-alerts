"""連線測試：python -m dt.conntest
確認金鑰能登入、抓得到商品檔／日線／快照／分 K，並開一則 GitHub Issue。不下單、不印帳號。
"""
from __future__ import annotations
import datetime as dt, os, traceback
from zoneinfo import ZoneInfo
from .config import Cfg
from .notify import Notifier
from .privacy import install_privacy_guards, redact

TW = ZoneInfo("Asia/Taipei")
lines = []


def out(ok, name, detail=""):
    mark = {True: "✅", False: "❌", None: "⚠️"}[ok]
    s = f"{mark} {name}" + (f"：{detail}" if detail else "")
    s = redact(s)
    lines.append(s); print(s, flush=True)


def main() -> int:
    install_privacy_guards()
    cfg = Cfg.load()
    today = dt.datetime.now(TW).date()
    fail = 0
    try:
        import shioaji as sj
        out(True, "Shioaji 套件", sj.__version__)
    except Exception as ex:
        out(False, "Shioaji 套件", str(ex)); return _done(1)
    from .source_shioaji import SjSource, _get, ts_as_taipei_naive, IDX_TSE, IDX_OTC
    src = SjSource(cfg, log=lambda m: print("   ", redact(m), flush=True))
    try:
        src.connect(); out(True, "登入永豐（正式環境）", "simulation=False；未啟用 CA、未訂閱委託回報")
    except Exception as ex:
        out(False, "登入永豐", f"{type(ex).__name__}: {redact(ex)}")
        print(redact(traceback.format_exc())); return _done(1)
    counts = src.contract_counts()
    out(None, "商品檔數量", f"TSE {counts.get('TSE')}、OTC {counts.get('OTC')}（只計筆數，不含帳號）")
    out(None, "流量", src.usage())
    try:
        trad = src.tradable(); out(len(trad) > 300, "商品檔（可當沖普通股）", f"{len(trad)} 檔")
        fail += len(trad) <= 300
        sample_code = next(iter(trad), None)
        if sample_code:
            c, exch = trad[sample_code]
            out(None, "商品檔欄位範例",
                f"{sample_code} {exch} name={_get(c,'name')} day_trade={_get(c,'day_trade')} "
                f"reference={_get(c,'reference')} limit_up={_get(c,'limit_up')} limit_down={_get(c,'limit_down')}")
    except Exception as ex:
        out(False, "商品檔", redact(ex)); fail += 1; trad = {}
    tse_code = str(_get(src.idx_tse, "code", "")) if src.idx_tse is not None else ""
    otc_code = str(_get(src.idx_otc, "code", "")) if src.idx_otc is not None else ""
    out(src.idx_tse is not None, "加權指數商品", f"預期 {IDX_TSE}，實際 {tse_code or '無'}")
    out(src.idx_otc is not None, "櫃買指數商品", f"預期 {IDX_OTC}，實際 {otc_code or '無'}")
    fail += src.idx_tse is None
    try:
        syms = src.build_universe(today)
        top = list(syms.values())[:3]
        sample = src.last_daily_sample or {}
        ratio = sample.get("amount_over_close_vol")
        ratio_s = "N/A" if ratio is None else f"{ratio:.4f}（接近 1 代表 Volume 是股、Amount 是元）"
        lots = None
        try:
            if sample.get("close") and sample.get("amount"):
                lots = float(sample["amount"]) / (float(sample["close"]) * 1000)
        except Exception:
            lots = None
        out(None, "daily_quotes 單位診斷",
            f"{sample.get('date')} {sample.get('code')} 收 {sample.get('close')} 量 {sample.get('volume')} "
            f"額 {sample.get('amount')}；Amount/(收盤×量)={ratio_s}"
            + (f"；以金額估算約 {lots:,.0f} 張" if lots is not None else ""))
        out(len(syms) > 20, "日線＋觀察池", f"{len(syms)} 檔，成交額前三：" + "、".join(f"{s.code}{s.name}（昨日成交 {s.prev_amount/1e8:.0f} 億、約 {s.prev_lots:,.0f} 張）" for s in top))
        fail += len(syms) <= 20
    except Exception as ex:
        out(False, "日線＋觀察池", f"{type(ex).__name__}: {redact(ex)}"); print(redact(traceback.format_exc())); fail += 1; syms = {}
    try:
        snaps, idx, otc = src.poll()
        one = next(iter(snaps.values()), {})
        from .source_shioaji import _same_day
        fresh = sum(_same_day(x.get("ts"), today) for x in snaps.values())
        wall = ts_as_taipei_naive(one.get("ts"))
        implied = None
        try:
            if one.get("total_volume") and one.get("total_amount"):
                implied = float(one["total_amount"]) / (float(one["total_volume"]) * 1000)
        except Exception:
            implied = None
        after_close = bool(wall and wall.hour == 14 and wall.minute >= 30)
        out(None, "快照時間",
            f"{fresh}/{len(snaps)} 檔的最後成交日期是今天。"
            f"收盤後常見停在當天 14:30 盤後定價，日期仍是今天，所以這裡通常不是 0；"
            f"只有假日或快照還停在前一個交易日才會偏低。"
            f"ts 範例 {one.get('ts')} → 視為台北牆上時間 {wall}"
            + ("（盤後定價時段）" if after_close else ""))
        out(len(snaps) > 0, "即時快照",
            f"{len(snaps)} 檔；例：{one.get('code')} 價 {one.get('close')} 均價 {one.get('average_price')} "
            f"累計量 {one.get('total_volume')} 累計金額 {one.get('total_amount')}；"
            f"total_amount/(量×1000)={None if implied is None else round(implied, 4)}"
            f"（快照累計量單位是張，應接近均價，代表金額單位是元）")
        out(bool(idx and idx.get('close')), "指數快照",
            f"加權 {idx.get('close') if idx else None}、櫃買 {otc.get('close') if otc else None}")
        fail += len(snaps) == 0
    except Exception as ex:
        out(False, "即時快照", f"{type(ex).__name__}: {redact(ex)}"); print(redact(traceback.format_exc())); fail += 1
    try:
        if syms:
            code = next(iter(syms))
            k = src.api.kbars(src.contracts[code], start=(today - dt.timedelta(days=5)).isoformat(), end=today.isoformat())
            ts0 = list(k.ts)[:1]
            wall = ts_as_taipei_naive(ts0[0]) if ts0 else None
            out(len(list(k.ts)) > 0, "分 K（中途啟動補資料用）",
                f"{code} 近幾天 {len(list(k.ts))} 根；第一根 ts {ts0[0] if ts0 else None} → {wall}")
    except Exception as ex:
        out(None, "分 K", f"抓不到（只影響開盤後才啟動的情況）：{redact(ex)}")
    n = Notifier(print)
    ch = n.channels()
    out(bool(ch), "通知管道", "、".join(ch) or "還沒設定 GitHub Issue（需要 GITHUB_TOKEN 與 GITHUB_REPOSITORY）")
    fail += not ch
    if ch:
        n.send("當沖提醒連線測試", "\n".join(lines) + "\n\n收到這則 Issue 通知，代表 GitHub 通知有通。")
    src.logout()
    return _done(1 if fail else 0)


def _done(code: int) -> int:
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as f:
            f.write("## 連線測試結果\n\n" + "\n".join(f"- {redact(x)}" for x in lines) + "\n")
    print("\n結果：" + ("全部必要項目通過 ✅" if code == 0 else "有項目沒過 ❌（把上面這段貼出來即可，內容已不含金鑰與帳號）"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
