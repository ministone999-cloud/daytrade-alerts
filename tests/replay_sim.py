"""用假行情跑完整一天，印出統計。python -m tests.replay_sim [seed] [drift]"""
import sys, json
sys.path.insert(0, ".")
from dt.config import Cfg
from dt.engine import Engine
from dt.source_sim import make_syms, SimDay


def run(seed=1, drift=-0.00002, n=60, verbose=True):
    cfg = Cfg()
    syms = make_syms(n, seed=seed + 100)
    eng = Engine(cfg, "2026-12-31", syms)
    day = SimDay(syms, seed=seed, drift=drift, step=cfg.poll_sec)
    while day.t < 13 * 3600 + 30 * 60:
        t, snaps, idx, otc = day.next()
        eng.step(t, snaps, idx, otc)
        if verbose:
            for a in eng.new_alerts:
                if a["notify"]:
                    print(f"  🔔 {a['locked_at']} {a['code']} {a['kind']} 做{a['side']} 進 {a['entry']} 損 {a['stop']} 利 {a['target']} "
                          f"停損{a['stop_amt']} 成本佔比{a['cost_ratio']*100:.0f}% 淨RR{a['net_rr']:.2f}")
            for a in eng.events:
                if a["notify"]:
                    print(f"  ✔ {a['exit_time']} {a['code']} {a['outcome']} 出 {a['exit']} 淨 {a['net']}")
    return eng


if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    drift = float(sys.argv[2]) if len(sys.argv) > 2 else -0.00002
    eng = run(seed, drift)
    print(json.dumps(eng.summary(), ensure_ascii=False, indent=1))
