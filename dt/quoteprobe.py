"""暫時實測：只抓一次全市場快照，印出非敏感統計。不下單、不發通知。"""
from __future__ import annotations
import datetime as dt, time
from zoneinfo import ZoneInfo
from .config import Cfg
from .privacy import install_privacy_guards, redact
from .quotes import kind_of
from .source_shioaji import SjSource

TW = ZoneInfo("Asia/Taipei")


def main() -> int:
    install_privacy_guards()
    src = SjSource(Cfg.load(), log=lambda m: print(redact(m), flush=True))
    src.connect()
    before = src.usage_raw()
    t0 = time.time()
    n = src.prepare_quote_universe()
    prep_sec = time.time() - t0
    etf_codes = [c for c in src.quote_contracts if kind_of(c) == "ETF"]
    letter_etf = [c for c in etf_codes if not c.isdigit()]
    missing_name = sum(1 for _c, name, _k in src.quote_contracts.values() if not name)
    t1 = time.time()
    rows, indices = src.poll_market_quotes(dt.datetime.now(TW).date())
    snap_sec = time.time() - t1
    after = src.usage_raw()
    used = int(after.bytes) - int(before.bytes)
    named = sum(1 for r in rows if r.get("名稱"))
    etf_rows = sum(1 for r in rows if r.get("種類") == "ETF")
    sample = next((r for r in rows if r.get("代號") == "2330"), None)
    print(f"商品檔 {n} 檔，其中 ETF {len(etf_codes)} 檔，尾碼帶字母 ETF {len(letter_etf)} 檔")
    print(f"名稱空白 {missing_name} 檔")
    print(f"商品檔準備 {prep_sec:.2f} 秒")
    print(f"快照 {len(rows)} 檔，其中 ETF {etf_rows} 檔，有名稱 {named} 檔，指數 {len(indices)} 檔")
    print(f"快照耗時 {snap_sec:.2f} 秒")
    print(f"快照前後流量差 {used/1e6:.2f} MB；目前已用 {after.bytes/1e6:.1f} MB／上限 {after.limit_bytes/1e6:.0f} MB")
    if sample:
        print(f"2330 漲跌幅範例 {sample.get('漲跌幅')}（官方範例 -1.1 代表 -1.1%）")
    src.logout()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
