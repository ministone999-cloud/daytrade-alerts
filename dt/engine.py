"""核心引擎：餵報價 → 組 K → 偵測訊號 → 過門檻 → 鎖定提醒 → 紙上追蹤到出場。

不碰網路、不碰券商，方便用假行情整天重播測試。
"""
from __future__ import annotations
import json, os
from typing import Optional
from .bars import Sym
from .config import Cfg, hm
from .gates import evaluate
from .regime import Regime
from .setups import SetupState, detect, MAIN_KINDS
from .ticks import settle


def hhmm(minute: int, sec: int = 0) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}" + (f":{sec:02d}" if sec else "")


class Engine:
    def __init__(self, cfg: Cfg, date: str, syms: dict):
        self.cfg, self.date = cfg, date
        self.syms: dict = syms                       # code → Sym
        self.states = {c: SetupState() for c in syms}
        self.regime = Regime(cfg)
        self.otc_open = 0.0
        self.otc_price = 0.0
        self.alerts: list = []
        self.new_alerts: list = []                   # 這一輪新鎖定的（給通知用）
        self.events: list = []                       # 出場事件（給通知用）
        self.minute = 0
        self.sec = 0
        self.settled = False
        self._seq = 0

    # ── 每輪抓價後呼叫一次 ──
    def step(self, tod_sec: int, snaps: dict, idx: Optional[dict] = None, otc: Optional[dict] = None):
        """tod_sec：當天第幾秒；snaps：code → 快照 dict。"""
        self.sec, self.minute = tod_sec, tod_sec // 60
        self.new_alerts, self.events = [], []
        cfg = self.cfg
        if idx and idx.get("close"):
            self.regime.update(tod_sec, float(idx["close"]), float(idx.get("open") or 0))
        if otc and otc.get("close"):
            self.otc_price = float(otc["close"])
            self.otc_open = float(otc.get("open") or self.otc_open or self.otc_price)
        if self.minute >= hm(cfg.t_stop):
            return
        for code, s in snaps.items():
            sym = self.syms.get(code)
            if sym is None:
                continue
            prev_hi, prev_lo = sym.day_high, sym.day_low
            closed = sym.update(self.minute, s)
            self._track(sym, prev_hi, prev_lo)
            if closed is None or self.minute >= hm(cfg.t_settle):
                continue
            for sig in detect(sym, self.states[code], cfg):
                self._lock(sym, sig)
        if self.minute >= hm(cfg.t_settle) and not self.settled:
            self._settle_all()

    # ── 鎖定提醒 ──
    def _lock(self, sym: Sym, sig: dict):
        entry = sym.price     # 下一根開盤（新的一根第一次抓到的價）
        side = sig["side"]
        self._seq += 1
        a = {
            "id": f"{self.date}-{self._seq:03d}", "date": self.date, "code": sym.code, "name": sym.name,
            "exch": sym.exch, "kind": sig["kind"], "side": side, "strict": sig["strict"],
            "level": sig["level"], "note": sig["note"], "ref": sym.ref,
            "sig_time": hhmm(sig["bar_t1"]), "sig_close": sig["close"],
            "locked_at": hhmm(self.minute, self.sec % 60),
            "delay_sec": self.sec - sig["bar_t1"] * 60,
            "entry": entry, "stop": sig["stop"], "limit_up": sym.limit_up, "limit_down": sym.limit_down,
            "status": "持有", "exit": None, "exit_time": None, "outcome": None,
            "gross": None, "cost": None, "net": None, "r_now": 0.0, "price": entry,
        }
        bad_stop = (side == "多" and entry <= sig["stop"]) or (side == "空" and entry >= sig["stop"])
        back_in = (side == "多" and entry <= sig["level"]) or (side == "空" and entry >= sig["level"])
        ev = evaluate(sym, sig, entry, self.regime, self.cfg, self.minute)
        a.update({"verdict": ev["verdict"], "blocked": ev["blocked"], "warns": ev["warns"],
                  "gates": ev["gates"], "ind": ev["ind"], "notes": ev["notes"], "winrate": ev["winrate"]})
        p = ev["plan"]
        if p:
            a.update({"target": p["target"], "stop_amt": p["stop_amt"], "cost_est": p["cost"],
                      "cost_ratio": p["cost_ratio"], "net_rr": p["net_rr"], "risk": p["risk"],
                      "target_clamped": p["target_clamped"], "raw_target": p["raw_target"]})
        if bad_stop:
            a.update({"status": "失效", "outcome": "下一根開盤已到停損價，訊號失效", "verdict": "觀察"})
            a["blocked"] = [a["outcome"]]
        elif back_in and sig["kind"] == "ORB":
            a.update({"status": "失效", "outcome": "下一根開盤已回到區間內，假突破取消", "verdict": "觀察"})
            a["blocked"] = [a["outcome"]]
        elif not p:
            a.update({"status": "失效", "outcome": "停損位置不合理"})
        a["notify"] = a["verdict"] == "可提醒" and a["kind"] in MAIN_KINDS
        a["tags"] = [a["kind"]]
        if not a["strict"]:
            a["gates"] = []          # 格子類的訊號很多，逐關明細不存，省空間（擋下原因仍保留）
        if a["notify"]:
            # 同一檔同方向已經有一筆在跑：不重複提醒，只在原本那筆加上標籤
            for o in self.alerts:
                if o["code"] == a["code"] and o["side"] == side and o["notify"] and o["status"] == "持有":
                    o["tags"].append(a["kind"])
                    a["notify"], a["merged_into"] = False, o["id"]
                    break
        self.alerts.append(a)
        self.new_alerts.append(a)

    # ── 紙上追蹤 ──
    def _track(self, sym: Sym, prev_hi: float, prev_lo: float):
        px = sym.price
        if px <= 0:
            return
        hi = max(px, sym.day_high) if (prev_hi and sym.day_high > prev_hi) else px
        lo = min(px, sym.day_low) if (prev_lo and sym.day_low < prev_lo) else px
        for a in self.alerts:
            if a["code"] != sym.code or a["status"] != "持有":
                continue
            side, e, st, tg = a["side"], a["entry"], a["stop"], a["target"]
            risk = a["risk"]
            a["price"] = px
            a["r_now"] = round(((px - e) if side == "多" else (e - px)) / risk, 2) if risk else 0.0
            hit_stop = lo <= st if side == "多" else hi >= st
            hit_tp = hi >= tg if side == "多" else lo <= tg
            if hit_stop:                       # 同一輪兩邊都碰到，先算停損
                self._close(a, st, "停損")
            elif hit_tp:
                self._close(a, tg, "停利")

    def _close(self, a: dict, px: float, outcome: str):
        r = settle(a["entry"], px, a["side"], self.cfg)
        a.update({"status": "已出場", "exit": px, "exit_time": hhmm(self.minute, self.sec % 60),
                  "outcome": outcome, "price": px, **r})
        a["r_now"] = round(r["net"] / a["stop_amt"], 2) if a.get("stop_amt") else 0.0
        self.events.append(a)

    def _settle_all(self):
        self.settled = True
        for a in self.alerts:
            if a["status"] == "持有":
                sym = self.syms[a["code"]]
                self._close(a, sym.price, f"{self.cfg.t_settle} 結算")

    # ── 統計 ──
    def summary(self) -> dict:
        def stat(rows):
            done = [a for a in rows if a["status"] == "已出場"]
            wins = [a for a in done if a["net"] > 0]
            return {"提醒數": len(rows), "已出場": len(done), "賺": len(wins), "賠": len(done) - len(wins),
                    "勝率": (len(wins) / len(done)) if done else None,
                    "淨損益": sum(a["net"] for a in done)}
        notified = [a for a in self.alerts if a["notify"]]
        # 帳戶模擬：照時間先後只做前 N 筆，累計虧到熔斷就停
        acct, cum = [], 0
        for a in sorted(notified, key=lambda x: x["id"]):
            if len(acct) >= self.cfg.max_trades or cum <= -self.cfg.daily_stop:
                break
            acct.append(a)
            if a["status"] == "已出場":
                cum += a["net"]
        by_kind = {}
        for a in self.alerts:
            if a["status"] in ("已出場", "持有"):
                by_kind.setdefault(f"{a['kind']}（{a['side']}）", []).append(a)
        up = sum(1 for s in self.syms.values() if s.ref and s.price > s.ref)
        dn = sum(1 for s in self.syms.values() if s.ref and 0 < s.price < s.ref)
        return {
            "date": self.date, "regime": self.regime.side, "regime_text": self.regime.describe(),
            "regime_flips": [(hhmm(t // 60), s) for t, s in self.regime.flips],
            "breadth": {"漲": up, "跌": dn, "觀察檔數": len(self.syms)},
            "otc_chg": (self.otc_price / self.otc_open - 1) if self.otc_open else None,
            "idx_chg": self.regime.chg_open(),
            "嚴格全做": stat(notified),
            "帳戶模擬": {**stat(acct), "ids": [a["id"] for a in acct]},
            "全部訊號（含觀察）": stat([a for a in self.alerts if a["status"] != "失效"]),
            "各類型": {k: stat(v) for k, v in by_kind.items()},
        }

    # ── 存檔／還原（同一天中途重開時用，避免重複提醒）──
    def save(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": self.date, "alerts": self.alerts, "seq": self._seq,
                       "fired": {c: sorted(map(list, s.fired)) for c, s in self.states.items() if s.fired},
                       "summary": self.summary()}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    def restore(self, path: str):
        if not os.path.exists(path):
            return
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("date") != self.date:
            return
        self.alerts, self._seq = d.get("alerts", []), d.get("seq", 0)
        for c, fl in d.get("fired", {}).items():
            if c in self.states:
                self.states[c].fired = {tuple(x) for x in fl}
