"""離線把主程式整個流程跑一遍（假時鐘＋假行情，不連網）。python -m tests.dryrun_loop [啟動時間 HH:MM]"""
import sys, os, json, shutil, datetime as dt
sys.path.insert(0, ".")
os.environ["NOTIFY_DRY"] = "1"
from zoneinfo import ZoneInfo
from dt import run
from dt.source_sim import make_syms, SimDay

start = sys.argv[1] if len(sys.argv) > 1 else "08:40"
h, m = map(int, start.split(":"))
TW = ZoneInfo("Asia/Taipei")
now = [dt.datetime(2026, 12, 31, h, m, 7, tzinfo=TW)]
clock = lambda: now[0]
def sleep(sec): now[0] += dt.timedelta(seconds=sec)

class FakeSrc:
    calls = 0
    def connect(self): pass
    def build_universe(self, today):
        self.syms = make_syms(60, seed=5); self.day = SimDay(self.syms, seed=5, drift=-0.00003); return self.syms
    def poll(self, today=None):
        self.calls += 1
        t, snaps, idx, otc = self.day.next()
        ts = int(now[0].replace(tzinfo=dt.timezone.utc).timestamp() * 1e9)
        for s in snaps.values(): s["ts"] = ts
        return snaps, idx, otc
    def backfill(self, syms, regime, today, now_min):
        for s in syms.values(): s.complete_from_open = False
        return 0
    def usage(self): return "假流量"
    def logout(self): pass
    def prepare_quote_universe(self): return 2
    def poll_quotes(self, today=None):
        rows = [{"代號": "2330", "名稱": "台積電", "現價": 100, "開": 99, "高": 101, "低": 98,
                 "漲跌幅": 1.0, "均價": 99.5, "累計量": 10, "累計金額": 1000000, "種類": "股票"},
                {"代號": "0050", "名稱": "元大台灣50", "現價": 50, "開": 50, "高": 51, "低": 49,
                 "漲跌幅": 0.2, "均價": 50.1, "累計量": 8, "累計金額": 400000, "種類": "ETF"}]
        indices = {"加權": {"代號": "IX0001", "名稱": "加權", "現價": 20000, "種類": "指數"},
                   "櫃買": {"代號": "IX0043", "名稱": "櫃買", "現價": 250, "種類": "指數"}}
        return rows, indices
    def usage_raw(self):
        class U:
            remaining_bytes = 400_000_000
            limit_bytes = 500_000_000
        return U()

for d in ("data/alerts", "data/daily", "data/quotes"):
    shutil.rmtree(d, ignore_errors=True)
keep = open("data/history.json").read()
rc = run.main(src=FakeSrc(), clock=clock, sleep=sleep)
d = json.load(open("data/alerts/2026-12-31.json", encoding="utf-8"))
print("rc", rc, "| 結束時間", now[0].strftime("%H:%M:%S"), "| final", d.get("final"), "| alerts", len(d["alerts"]))
qpath = "data/quotes/2026-12-31.json"
print("quotes", os.path.exists(qpath), "| close_phase", json.load(open(qpath, encoding="utf-8")).get("phase") if os.path.exists(qpath) else None)
print(open("data/daily/2026-12-31.md", encoding="utf-8").read())
rc2 = run.main(src=FakeSrc(), clock=clock, sleep=sleep)
print("再跑一次 rc", rc2)
open("data/history.json", "w").write(keep)
shutil.rmtree("data/alerts", ignore_errors=True); shutil.rmtree("data/daily", ignore_errors=True); shutil.rmtree("data/quotes", ignore_errors=True)
