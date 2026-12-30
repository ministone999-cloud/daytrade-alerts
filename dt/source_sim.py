"""假行情：用隨機漫步產生一整天的快照，拿來測試引擎（不是真實資料）。"""
from __future__ import annotations
import random
from .bars import Sym
from .ticks import round_tick, add_ticks


def make_syms(n: int = 40, seed: int = 7) -> dict:
    rnd = random.Random(seed)
    out = {}
    for i in range(n):
        ref = round_tick(rnd.choice([18, 26, 34, 42, 55, 68, 77, 88, 96, 130, 240]) * rnd.uniform(0.9, 1.1))
        s = Sym(code=f"{9000 + i}", name=f"測試{i:02d}", exch="TSE" if i % 3 else "OTC", ref=ref)
        s.limit_up, s.limit_down = round_tick(ref * 1.1, "down"), round_tick(ref * 0.9, "up")
        s.prev_high, s.prev_low = round_tick(ref * 1.012), round_tick(ref * 0.985)
        s.prev5_high, s.prev5_low = round_tick(ref * 1.03), round_tick(ref * 0.975)
        s.ma5, s.ma20 = round_tick(ref * 1.004), round_tick(ref * 0.99)
        s.atr_pct = rnd.uniform(0.02, 0.07)
        s.prev_amount = s.avg5_amount = rnd.uniform(1.5e8, 3e9)
        s.prev_lots = 8000
        out[s.code] = s
    return out


class SimDay:
    """每 step 秒吐一輪快照。drift<0 就是偏空的一天。"""
    def __init__(self, syms: dict, seed: int = 1, drift: float = -0.00002, step: int = 15):
        self.rnd = random.Random(seed)
        self.step = step
        self.t = 9 * 3600
        self.idx = 28000.0
        self.idx_open = self.idx
        self.drift = drift
        self.st = {}
        for c, s in syms.items():
            o = round_tick(s.ref * (1 + self.rnd.gauss(0, 0.006)))
            self.st[c] = {"px": o, "open": o, "hi": o, "lo": o, "vol": 0.0, "amt": 0.0,
                          "beta": self.rnd.uniform(0.6, 2.2), "vola": self.rnd.uniform(0.0004, 0.0016),
                          "liq": self.rnd.uniform(15, 220), "ref": s.ref,
                          "lu": s.limit_up, "ld": s.limit_down}

    def next(self):
        self.t += self.step
        m = self.rnd.gauss(self.drift, 0.00018)
        self.idx *= 1 + m
        snaps = {}
        for c, x in self.st.items():
            r = x["beta"] * m + self.rnd.gauss(0, x["vola"])
            if self.rnd.random() < 0.004:           # 偶爾來一根急拉／急殺
                r += self.rnd.choice([-1, 1]) * self.rnd.uniform(0.004, 0.012)
            px = round_tick(min(x["lu"], max(x["ld"], x["px"] * (1 + r))))
            burst = 4 if abs(r) > 0.003 else 1
            dv = max(0.0, self.rnd.gauss(x["liq"], x["liq"] * 0.5)) * burst
            x["px"] = px; x["hi"] = max(x["hi"], px); x["lo"] = min(x["lo"], px)
            x["vol"] += dv; x["amt"] += dv * 1000 * px
            snaps[c] = {"code": c, "close": px, "open": x["open"], "high": x["hi"], "low": x["lo"],
                        "total_volume": round(x["vol"]), "total_amount": round(x["amt"]),
                        "average_price": round(x["amt"] / (x["vol"] * 1000), 2) if x["vol"] else px,
                        "buy_price": add_ticks(px, -1), "sell_price": px}
        idx = {"close": round(self.idx, 2), "open": self.idx_open}
        otc = {"close": round(250 * self.idx / self.idx_open, 2), "open": 250.0}
        return self.t, snaps, idx, otc
