"""用假行情跑到指定時間，輸出 tests/_preview_live.json 給看板預覽。python -m tests.make_live [HH:MM]"""
import sys, json
sys.path.insert(0, ".")
from dt.config import Cfg
from dt.engine import Engine
from dt.board import snapshot
from dt.source_sim import make_syms, SimDay

until = sys.argv[1] if len(sys.argv) > 1 else "11:10"
h, m = map(int, until.split(":"))
cfg = Cfg(); syms = make_syms(70, seed=103)
eng = Engine(cfg, "2026-12-31", syms); day = SimDay(syms, seed=3, drift=-0.00002)
while day.t < h * 3600 + m * 60:
    eng.step(*day.next())
d = snapshot(eng, "盤中（假行情預覽）")
json.dump(d, open("tests/_preview_live.json", "w", encoding="utf-8"), ensure_ascii=False)
print(len(d["alerts"]), "alerts;", sum(a["notify"] for a in eng.alerts), "notified")
