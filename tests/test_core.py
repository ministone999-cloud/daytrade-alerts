"""核心規則的檢查。python -m tests.test_core"""
import sys, os, json, tempfile
sys.path.insert(0, ".")
from dt.bars import Sym, Bar
from dt.config import Cfg
from dt.engine import Engine
from dt.setups import SetupState, detect
from dt.ticks import add_ticks, round_tick, plan, settle, tick_size
from dt.source_sim import make_syms, SimDay
from dt.notify import alert_text, alert_subject, summary_text, exit_text, Notifier
from dt.privacy import redact
from dt.source_shioaji import _same_day, ts_as_taipei_naive, IDX_TSE, IDX_OTC

cfg = Cfg()
n = 0
def ok(cond, msg):
    global n
    assert cond, msg
    n += 1

# ── 升降單位 ──
ok(tick_size(9.99) == 0.01 and tick_size(10) == 0.05 and tick_size(99.9) == 0.1 and tick_size(100) == 0.5, "tick 級距")
ok(add_ticks(99.9, 1) == 100.0 and add_ticks(100.0, 1) == 100.5 and add_ticks(100.0, -1) == 99.9, "跨級距")
ok(round_tick(50.04, "up") == 50.1 and round_tick(50.04, "down") == 50.0, "進位")

# ── 成本：80 元、停損 1.3 元 ──
p = plan(80, 78.7, "多", cfg)
ok(p["stop_amt"] == 1300, "停損金額")
ok(abs(p["fee_tax"] - (80000 * 2 * 0.001425 * 0.28 + 80000 * 0.0015)) < 1, "手續費＋稅")
ok(p["slip"] == 200 and p["target"] == 81.9, "滑價與 1.5R 停利")
ok(abs(p["net_rr"] - (1900 - p["cost"]) / (1300 + p["cost"])) < 0.01, "淨風報比公式")
ok(abs(80000 * (2 * 0.001425 * 0.28 + 0.0015) / 80000 - 0.002298) < 1e-6, "成本合計 0.2298%")
p2 = plan(150, 148, "多", cfg)
ok(p2["cost_ratio"] > 0.3, "百元以上股票滑價吃掉太多，過不了成本佔比")
s = settle(26.4, 25.5, "空", cfg)
ok(s["gross"] == 900 and s["net"] == 900 - s["cost"], "做空結算")
pc = plan(98, 96, "多", cfg, limit_up=99.0)
ok(pc["target"] == 99.0 and pc["target_clamped"], "停利超過漲停要卡住")

# ── 訊號偵測 ──
def mk(bars, **kw):
    s = Sym("1234", "測試", ref=50, **kw); s.bars = [Bar(540 + 5 * i, *b) for i, b in enumerate(bars)]; return s

# ORB：前三根高 50.5 低 49.5；第四根收 50.8 → 做多，停損在 50.5 下一個 tick
s = mk([(50, 50.5, 49.8, 50.2, 100), (50.2, 50.4, 49.5, 49.9, 80), (49.9, 50.3, 49.7, 50.1, 60), (50.1, 50.9, 50.0, 50.8, 300)])
st = SetupState(); sig = [x for x in detect(s, st, cfg) if x["kind"] == "ORB"]
ok(len(sig) == 1 and sig[0]["side"] == "多" and sig[0]["level"] == 50.5 and sig[0]["stop"] == 50.4, f"ORB 做多 {sig}")
s.bars.append(Bar(560, 50.8, 51.2, 50.7, 51.1, 100))
ok(not [x for x in detect(s, st, cfg) if x["kind"] == "ORB"], "ORB 同一邊一天只認一次")
# 影線刺穿不算
s = mk([(50, 50.5, 49.8, 50.2, 100), (50.2, 50.4, 49.5, 49.9, 80), (49.9, 50.3, 49.7, 50.1, 60), (50.1, 50.9, 50.0, 50.4, 300)])
ok(not [x for x in detect(s, SetupState(), cfg) if x["kind"] == "ORB"], "影線刺穿不算突破")

# FVG：上升缺口（第 1 根高 50.2 < 第 3 根低 50.6），之後收盤跌破 50.2 → 做空，停損在 50.6 上一個 tick
s = mk([(50, 50.2, 49.9, 50.1, 50), (50.1, 50.9, 50.1, 50.8, 200), (50.8, 51.0, 50.6, 50.9, 80)])
st = SetupState(); detect(s, st, cfg)
ok(st.fvgs and st.fvgs[-1] == {"dir": "上升", "lo": 50.2, "hi": 50.6, "t": 555}, f"FVG 邊界用影線 {st.fvgs}")
s.bars.append(Bar(555, 50.9, 50.9, 50.0, 50.1, 300))
sig = [x for x in detect(s, st, cfg) if x["kind"] == "FVG"]
ok(len(sig) == 1 and sig[0]["side"] == "空" and sig[0]["stop"] == 50.7, f"FVG 做空 {sig}")

# 跌破今日低點：09:30 之後才算
bars = [(50, 50.2, 49.8, 50, 50)] * 6 + [(50, 50.1, 49.5, 49.6, 200)]
s = mk(bars); sig = [x for x in detect(s, SetupState(), cfg) if x["kind"] == "跌破今日低點"]
ok(len(sig) == 1 and sig[0]["level"] == 49.8 and sig[0]["stop"] == 50.2, f"跌破今日低點 {sig}")
s = mk(bars[:3] + [(50, 50.1, 49.5, 49.6, 200)])
ok(not [x for x in detect(s, SetupState(), cfg) if x["kind"] == "跌破今日低點"], "09:30 前不算")

# 區間跌破：第一次收在前 5 日低點下面
s = mk([(50, 50.2, 49.8, 50, 50), (50, 50.0, 49.0, 49.2, 300)], prev5_low=49.5)
sig = [x for x in detect(s, SetupState(), cfg) if x["kind"] == "區間跌破"]
ok(len(sig) == 1 and sig[0]["stop"] == 50.1, f"區間跌破 {sig}")

# ── 量比 ──
s = mk([(50, 50, 50, 50, 10)] * 5 + [(50, 50, 50, 50, 30)])
ok(s.vol_ratio(-1) == 3.0, "量比 = 訊號根 ÷ 前 5 根平均")
ok(mk([(50, 50, 50, 50, 10)] * 4).vol_ratio(-1) is None, "不足 5 根回 N/A")

# ── 整天重播：不當機、同一輪先算停損、存檔還原 ──
tot = 0
for seed in range(1, 7):
    syms = make_syms(50, seed=seed)
    eng = Engine(cfg, "2026-12-31", syms)
    day = SimDay(syms, seed=seed, drift=-0.00003 if seed % 2 else 0.00003)
    while day.t < 13 * 3600 + 27 * 60:
        eng.step(*day.next())
    for a in eng.alerts:
        ok(a["status"] in ("已出場", "失效"), f"13:15 後不該還有持有中的 {a}")
        if a["status"] == "已出場":
            ok(a["net"] == a["gross"] - a["cost"], "淨利 = 毛利 − 成本")
            if a["outcome"] == "停損": ok(a["exit"] == a["stop"], "停損出在停損價")
            if a["outcome"] == "停利": ok(a["exit"] == a["target"], "停利出在停利價")
        if a["notify"]:
            ok(a["stop_amt"] <= 2000 and a["cost_ratio"] < 0.3 and a["net_rr"] >= 0.8, f"通知的一定過四門檻 {a}")
            ok(a["ind"]["regime"] == ("偏多" if a["side"] == "多" else "偏空"), "通知的一定跟大盤同邊")
            alert_text(a); alert_subject(a); exit_text(a)
            tot += 1
    sm = eng.summary()
    ok(sm["帳戶模擬"]["提醒數"] <= cfg.max_trades, "帳戶模擬最多 3 筆")
    summary_text(sm, eng.alerts)
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "x", "a.json"); eng.save(f)
        e2 = Engine(cfg, "2026-12-31", make_syms(50, seed=seed)); e2.restore(f)
        ok(len(e2.alerts) == len(eng.alerts), "存檔可還原")
# ── 個資遮蔽與 Shioaji 1.8 對照（不改交易規則）──
ok("A123456789" not in redact("person_id='A123456789' username='王小明'"), "遮蔽身分證與帳號欄")
ok("***" in redact("StockAccount(person_id='A123456789', username='Wang')"), "遮蔽帳戶 repr")
ok(IDX_TSE == "IX0001" and IDX_OTC == "IX0043", "指數改用 1.7+ 交易所代碼")
wall = ts_as_taipei_naive(1779114600000000000)
ok(wall is not None and wall.hour == 14 and wall.minute == 30, "快照 ts 奈秒且為台北牆上時間")
ok(_same_day(1779114600000000000, __import__("datetime").date(2026, 5, 18)), "快照日期用牆上時間判斷")
ntr = Notifier(lambda *_: None)
ok("Gmail" not in ntr.channels(), "通知不再走 Gmail")
print(f"全部通過：{n} 項檢查，重播 6 天共 {tot} 則通知")
