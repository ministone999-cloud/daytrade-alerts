"""大盤情境：指數在盤中均價上方站穩＝偏多；下方站穩＝偏空；±0.05% 死區、站穩 90 秒才翻邊。"""
from __future__ import annotations
from typing import Optional
from .config import Cfg


class Regime:
    def __init__(self, cfg: Cfg):
        self.cfg = cfg
        self.side = "不明"
        self.since: Optional[int] = None      # 目前這邊從第幾秒開始
        self._cand: Optional[str] = None
        self._cand_t: Optional[int] = None
        self._sum = 0.0
        self._n = 0
        self.price = 0.0
        self.avg = 0.0
        self.open = 0.0
        self.dev = 0.0
        self.flips: list = []                 # [(秒, 新的邊)]

    def seed(self, values: list):
        """中途才啟動時，用今天稍早的指數補均價。"""
        for v in values:
            if v > 0:
                self._sum += v; self._n += 1
                if not self.open: self.open = v

    def update(self, sec: int, price: float, open_: float = 0.0) -> str:
        if price <= 0:
            return self.side
        self.price = price
        if open_ > 0: self.open = open_
        elif not self.open: self.open = price
        self._sum += price; self._n += 1
        self.avg = self._sum / self._n
        self.dev = price / self.avg - 1
        dz = self.cfg.regime_deadzone
        cand = "偏多" if self.dev > dz else ("偏空" if self.dev < -dz else None)
        if cand is None or cand == self.side:
            self._cand = None            # 死區內或同邊：沿用目前判讀
        elif cand != self._cand:
            self._cand, self._cand_t = cand, sec
        elif sec - (self._cand_t or sec) >= self.cfg.regime_hold_sec:
            self.side, self.since = cand, sec
            self.flips.append((sec, cand))
            self._cand = None
        return self.side

    def chg_open(self) -> float:
        return (self.price / self.open - 1) if self.open else 0.0

    def describe(self) -> str:
        if not self.avg:
            return "還沒有指數資料"
        where = "上方" if self.dev > 0 else "下方"
        pend = f"；剛穿越到{self._cand}那邊、還沒站穩 90 秒" if self._cand else ""
        return f"指數 {self.price:,.0f}，在盤中均價 {self.avg:,.0f} {where} {abs(self.dev)*100:.2f}%{pend}"
