"""訊號偵測。全部只看「5 分 K 收盤」，影線刺穿不算；每檔每種每邊一天只認第一次。

回傳的每個訊號：kind 種類、side 多/空、level 被突破的價位、stop 停損價、strict 是不是四種主訊號之一。
"""
from __future__ import annotations
from typing import Optional
from .bars import Sym, Bar
from .config import Cfg, hm
from .ticks import add_ticks

MAIN_KINDS = ("ORB", "FVG", "跌破今日低點", "區間跌破")


class SetupState:
    """一檔股票今天的訊號狀態。"""
    def __init__(self):
        self.orh: Optional[float] = None
        self.orl: Optional[float] = None
        self.fired: set = set()          # {(kind, side)}
        self.fvgs: list = []             # [{"dir": "上升"/"下降", "lo":, "hi":, "t":}]


def _sig(kind, side, level, stop, bar: Bar, note=""):
    return {"kind": kind, "side": side, "level": level, "stop": stop,
            "bar_t0": bar.t0, "bar_t1": bar.t1, "close": bar.c, "note": note,
            "strict": kind in MAIN_KINDS}


def detect(sym: Sym, st: SetupState, cfg: Cfg) -> list:
    """sym.bars[-1] 是剛收完的那根；回傳這根觸發的所有訊號。"""
    out = []
    bars = sym.bars
    if not bars:
        return out
    b = bars[-1]
    prev = bars[-2] if len(bars) >= 2 else None
    t_orb = hm(cfg.t_orb_end)

    # ── 開盤區間（09:00–09:15）──
    if st.orh is None and sym.complete_from_open and b.t1 >= t_orb:
        rng = [x for x in bars if x.t0 < t_orb]
        if len(rng) >= 3:
            st.orh, st.orl = max(x.h for x in rng), min(x.l for x in rng)

    # ── ORB 嚴格：收盤站上區間高點做多／跌破區間低點做空 ──
    if st.orh is not None and b.t0 >= t_orb:
        if b.c > st.orh and ("ORB", "多") not in st.fired:
            stop = add_ticks(st.orh, -1) if cfg.orb_stop == "level" else add_ticks(st.orl, -1)
            out.append(_sig("ORB", "多", st.orh, stop, b, f"開盤區間 {st.orl}–{st.orh}"))
        if b.c < st.orl and ("ORB", "空") not in st.fired:
            stop = add_ticks(st.orl, 1) if cfg.orb_stop == "level" else add_ticks(st.orh, 1)
            out.append(_sig("ORB", "空", st.orl, stop, b, f"開盤區間 {st.orl}–{st.orh}"))

    # ── FVG：先看既有缺口有沒有被收盤穿越，再登記新的缺口 ──
    keep = []
    for g in st.fvgs:
        if g["dir"] == "下降" and b.c > g["hi"]:
            if ("FVG", "多") not in st.fired:
                out.append(_sig("FVG", "多", g["hi"], add_ticks(g["lo"], -1), b,
                                f"帶量突破下降 FVG {g['lo']}–{g['hi']}"))
        elif g["dir"] == "上升" and b.c < g["lo"]:
            if ("FVG", "空") not in st.fired:
                out.append(_sig("FVG", "空", g["lo"], add_ticks(g["hi"], 1), b,
                                f"跌破上升 FVG {g['lo']}–{g['hi']}"))
        else:
            keep.append(g)
    st.fvgs = keep[-6:]
    if len(bars) >= 3:
        b1, b3 = bars[-3], bars[-1]
        if b1.h < b3.l:
            st.fvgs.append({"dir": "上升", "lo": b1.h, "hi": b3.l, "t": b3.t1})
        elif b1.l > b3.h:
            st.fvgs.append({"dir": "下降", "lo": b3.h, "hi": b1.l, "t": b3.t1})

    # ── 跌破今日低點做空（09:30 後第一根收盤跌破）──
    if b.t0 >= hm(cfg.t_daylow_start) and prev is not None and sym.complete_from_open:
        prior_low = min(x.l for x in bars[:-1])
        if b.c < prior_low and ("跌破今日低點", "空") not in st.fired:
            out.append(_sig("跌破今日低點", "空", prior_low, add_ticks(b.h, 1), b,
                            f"今日低點 {prior_low}"))

    # ── 區間跌破做空（前 5 日低點）──
    if sym.prev5_low and b.c < sym.prev5_low and ("區間跌破", "空") not in st.fired:
        if all(x.c >= sym.prev5_low for x in bars[:-1]):
            out.append(_sig("區間跌破", "空", sym.prev5_low, add_ticks(b.h, 1), b,
                            f"前 5 日低點 {sym.prev5_low}"))
        else:
            st.fired.add(("區間跌破", "空"))   # 先前就已經收在下面了，不算第一次

    # ── 全市場突破格子：其餘價位（多空都判），只顯示在格子裡 ──
    if prev is not None:
        levels = []
        if sym.prev_high: levels.append(("前日高點", sym.prev_high))
        if sym.prev_low: levels.append(("前日低點", sym.prev_low))
        if sym.prev5_high: levels.append(("區間上緣(前5日高)", sym.prev5_high))
        if sym.ma5: levels.append(("5 日均線", sym.ma5))
        if sym.ma20: levels.append(("20 日均線", sym.ma20))
        if sym.prev_high and sym.prev_low:
            rng = sym.prev_high - sym.prev_low
            levels.append(("三關價上關", round(sym.prev_low + rng * 1.382, 2)))
            levels.append(("三關價中關", round((sym.prev_high + sym.prev_low) / 2, 2)))
            levels.append(("三關價下關", round(sym.prev_high - rng * 1.382, 2)))
        if sym.open and sym.prev_high and sym.open > sym.prev_high:
            levels.append(("缺口下緣", sym.prev_high))
        if sym.open and sym.prev_low and sym.open < sym.prev_low:
            levels.append(("缺口上緣", sym.prev_low))
        if sym.vwap:
            levels.append(("分時均價線", sym.vwap))
        if sym.complete_from_open and b.t0 >= hm(cfg.t_daylow_start):
            levels.append(("今日高點", max(x.h for x in bars[:-1])))
        for name, lv in levels:
            if lv <= 0:
                continue
            if name == "今日高點":
                if b.c > lv and (name, "多") not in st.fired:
                    out.append(_sig(name, "多", lv, add_ticks(b.l, -1), b, f"收盤站上{name} {lv}"))
                continue
            if prev.c <= lv < b.c and (name, "多") not in st.fired:
                out.append(_sig(name, "多", lv, add_ticks(b.l, -1), b, f"收盤站上{name} {lv}"))
            elif prev.c >= lv > b.c and (name, "空") not in st.fired:
                out.append(_sig(name, "空", lv, add_ticks(b.h, 1), b, f"收盤跌破{name} {lv}"))

    for s in out:
        st.fired.add((s["kind"], s["side"]))
    return out
