"""所有可調的數字都在這裡；config.json 有寫的會蓋掉預設值。"""
from __future__ import annotations
import json, os
from dataclasses import dataclass, fields


@dataclass
class Cfg:
    # ── 資金與紀律（照原 Prompt【七】）──
    capital: float = 100_000          # 資金
    quota: float = 1_000_000          # 股票額度（一張金額上限）
    max_loss_per_trade: float = 2_000  # 一張停損上限
    daily_stop: float = 3_500         # 單日熔斷
    max_trades: int = 3               # 一天最多幾筆（帳戶模擬用）
    # ── 成本 ──
    fee_rate: float = 0.001425
    fee_discount: float = 0.28        # 手續費 2.8 折
    tax_daytrade: float = 0.0015      # 當沖證交稅
    slippage_ticks: int = 1           # 每邊滑價幾個 tick
    slippage_in_cost_ratio: bool = True
    cost_ratio_max: float = 0.30      # 成本佔比上限
    net_rr_min: float = 0.8           # 淨風報比下限
    r_target: float = 1.5             # 固定停利 1.5R
    # ── 流動性（【二】）──
    prev_amount_min: float = 1.2e8
    prev_lots_min: int = 1500
    otc_amount_min: float = 1.5e8
    otc_range_min: float = 0.025
    today_amount_min: float = 0.3e8
    today_projected_min: float = 1.2e8
    max_spread_ticks: int = 2
    universe_size: int = 200
    # ── 量能 ──
    vol_ratio_min: float = 1.2
    vol_ratio_hot: float = 2.5
    # ── 大盤情境（【一】）──
    regime_deadzone: float = 0.0005   # ±0.05%
    regime_hold_sec: int = 90
    # ── 時間（台灣時間）──
    t_open: str = "09:00"
    t_orb_end: str = "09:15"
    t_daylow_start: str = "09:30"
    t_last_alert: str = "12:30"       # 之後不找新倉（原 Prompt 沒寫死時間，這是我訂的）
    t_settle: str = "13:15"
    t_stop: str = "13:25"
    # ── ORB 停損位置："level"=突破的那條線內側 1 tick（照原文），"far"=區間另一端外側 ──
    orb_stop: str = "level"
    # ── 執行 ──
    poll_sec: int = 15
    board_push_sec: int = 60
    quotes_interval_sec: int = 120    # 全市場報價存檔間隔（秒）
    notify_observe: bool = False      # 觀察（沒過門檻）要不要也推播

    @classmethod
    def load(cls, path: str = "config.json") -> "Cfg":
        c = cls()
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            names = {f.name for f in fields(cls)}
            for k, v in raw.items():
                if k in names:
                    setattr(c, k, v)
        return c


def hm(s: str) -> int:
    """'09:15' → 當天第幾分鐘"""
    h, m = s.split(":")
    return int(h) * 60 + int(m)
