"""把每 15 秒抓一次的報價，組成 5 分 K；並算量比、RSI、相對強弱。"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional

BAR_MIN = 5


@dataclass
class Bar:
    t0: int          # 這根開始的時間（當天第幾分鐘）
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0   # 張

    @property
    def t1(self) -> int:
        return self.t0 + BAR_MIN


def bucket(minute: int) -> int:
    return minute - (minute % BAR_MIN)


@dataclass
class Sym:
    code: str
    name: str = ""
    exch: str = "TSE"
    ref: float = 0.0            # 昨收（平盤價）
    limit_up: float = 0.0
    limit_down: float = 0.0
    # 日線衍生（開盤前算好）
    prev_high: float = 0.0
    prev_low: float = 0.0
    prev5_high: float = 0.0
    prev5_low: float = 0.0
    ma5: float = 0.0
    ma20: float = 0.0
    atr_pct: Optional[float] = None
    prev_amount: float = 0.0
    avg5_amount: float = 0.0
    prev_lots: float = 0.0
    # 盤中
    bars: list = field(default_factory=list)     # 已收完的 5 分 K
    cur: Optional[Bar] = None
    price: float = 0.0
    open: float = 0.0
    day_high: float = 0.0
    day_low: float = 0.0
    vwap: float = 0.0
    total_vol: float = 0.0
    total_amt: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    _vol_seen: Optional[float] = None
    complete_from_open: bool = True   # 今天的 K 是不是從 09:00 就齊全

    def update(self, minute: int, s: dict) -> Optional[Bar]:
        """餵一筆快照；如果剛好跨到新的一根，回傳剛收完的那根。"""
        px = float(s.get("close") or 0)
        if px <= 0:
            return None
        closed = None
        b = bucket(minute)
        hi, lo = float(s.get("high") or px), float(s.get("low") or px)
        tv = float(s.get("total_volume") or 0)
        if self.cur is not None and b > self.cur.t0:
            closed = self.cur
            self.bars.append(closed)
            self.cur = None
        if self.cur is None:
            first = not self.bars
            o = float(s.get("open") or px) if (first and self.complete_from_open) else px
            self.cur = Bar(b, o, max(o, px), min(o, px), px)
            if first and self.complete_from_open:
                # 第一根：當日高低就是這根的高低
                self.cur.h, self.cur.l = max(hi, self.cur.h), min(lo, self.cur.l)
        else:
            self.cur.c = px
            self.cur.h = max(self.cur.h, px)
            self.cur.l = min(self.cur.l, px)
            # 兩次抓價之間如果創了當日新高／新低，補進這根的影線
            if self.day_high and hi > self.day_high: self.cur.h = max(self.cur.h, hi)
            if self.day_low and lo < self.day_low: self.cur.l = min(self.cur.l, lo)
        if self._vol_seen is None:
            # 第一筆：從開盤就在跑的話，累計量全算第一根；中途才開始就當基準
            if self.complete_from_open and not self.bars:
                self.cur.v += tv
        else:
            self.cur.v += max(0.0, tv - self._vol_seen)
        self._vol_seen = tv
        self.price, self.day_high, self.day_low = px, hi, lo
        self.open = float(s.get("open") or self.open or px)
        self.vwap = float(s.get("average_price") or 0) or self.vwap
        self.total_vol = tv
        self.total_amt = float(s.get("total_amount") or 0)
        self.bid = float(s.get("buy_price") or 0)
        self.ask = float(s.get("sell_price") or 0)
        return closed

    # ── 指標 ──
    def vol_ratio(self, idx: int = -1) -> Optional[float]:
        """訊號根量 ÷ 同日訊號根之前 5 根已完成 5 分 K 平均量；不足 5 根回 None。"""
        n = len(self.bars)
        i = idx if idx >= 0 else n + idx
        if i < 5 or i >= n:
            return None
        prev = self.bars[i - 5:i]
        avg = sum(b.v for b in prev) / 5
        return (self.bars[i].v / avg) if avg > 0 else None

    def rsi(self, period: int = 14) -> Optional[float]:
        cl = [b.c for b in self.bars]
        if len(cl) < period + 1:
            return None
        gains = losses = 0.0
        for a, b in zip(cl[-period - 1:-1], cl[-period:]):
            d = b - a
            if d > 0: gains += d
            else: losses -= d
        if gains + losses == 0:
            return 50.0
        return 100 * gains / (gains + losses)

    def chg_open(self) -> Optional[float]:
        return (self.price / self.open - 1) if self.open else None

    def vwap_dev(self) -> Optional[float]:
        return (self.price / self.vwap - 1) if self.vwap else None
