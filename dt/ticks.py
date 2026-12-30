"""台股升降單位、成本、風報比。全部以「一張 = 1,000 股」計。"""
from __future__ import annotations
import math
from .config import Cfg

LOT = 1000


def tick_size(p: float) -> float:
    if p < 10: return 0.01
    if p < 50: return 0.05
    if p < 100: return 0.1
    if p < 500: return 0.5
    if p < 1000: return 1.0
    return 5.0


def _r(x: float) -> float:
    return round(x + 1e-9, 2)


def round_tick(p: float, mode: str = "near") -> float:
    t = tick_size(p)
    q = p / t
    if mode == "up": n = math.ceil(q - 1e-9)
    elif mode == "down": n = math.floor(q + 1e-9)
    else: n = round(q)
    return _r(n * t)


def add_ticks(p: float, n: int) -> float:
    """往上(n>0)或往下(n<0)移 n 個 tick，跨級距時用新級距。"""
    p = round_tick(p)
    step = 1 if n > 0 else -1
    for _ in range(abs(n)):
        t = tick_size(p if step > 0 else p - 1e-6)
        p = _r(p + step * t)
    return p


def fee_tax(entry: float, exit_: float, side: str, c: Cfg) -> float:
    """手續費雙邊 + 當沖稅（稅課在賣出那邊）。"""
    fee = (entry + exit_) * LOT * c.fee_rate * c.fee_discount
    sell = exit_ if side == "多" else entry
    return fee + sell * LOT * c.tax_daytrade


def slippage(entry: float, c: Cfg) -> float:
    return 2 * c.slippage_ticks * tick_size(entry) * LOT


def plan(entry: float, stop: float, side: str, c: Cfg, limit_up: float = 0, limit_down: float = 0) -> dict:
    """給進場價與停損價，算停利、停損金額、成本佔比、淨風報比。"""
    risk = (entry - stop) if side == "多" else (stop - entry)
    if risk <= 0:
        return {"ok": False, "why": "停損價不在進場價的反方向"}
    raw_target = entry + c.r_target * risk if side == "多" else entry - c.r_target * risk
    target = round_tick(raw_target, "down" if side == "多" else "up")
    clamped = False
    if side == "多" and limit_up and target > limit_up:
        target, clamped = limit_up, True
    if side == "空" and limit_down and target < limit_down:
        target, clamped = limit_down, True
    reward = (target - entry) if side == "多" else (entry - target)
    stop_amt = risk * LOT
    gross_tp = reward * LOT
    ft = fee_tax(entry, entry, side, c)
    slip = slippage(entry, c)
    cost = ft + slip
    ratio_cost = cost if c.slippage_in_cost_ratio else ft
    return {
        "ok": True, "entry": entry, "stop": stop, "target": target,
        "raw_target": _r(raw_target), "target_clamped": clamped,
        "risk": _r(risk), "stop_amt": round(stop_amt), "gross_tp": round(gross_tp),
        "cost": round(cost), "fee_tax": round(ft), "slip": round(slip),
        "cost_ratio": ratio_cost / stop_amt,
        "net_rr": (gross_tp - cost) / (stop_amt + cost),
        "stop_pct": risk / entry,
        "lot_amount": entry * LOT,
    }


def settle(entry: float, exit_: float, side: str, c: Cfg) -> dict:
    gross = ((exit_ - entry) if side == "多" else (entry - exit_)) * LOT
    cost = fee_tax(entry, exit_, side, c) + slippage(entry, c)
    return {"gross": round(gross), "cost": round(cost), "net": round(gross - cost)}
