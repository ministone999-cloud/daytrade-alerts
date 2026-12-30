"""門檻檢查：每一關都留下「過／沒過＋原因」，沒過就降觀察並寫明擋下原因。"""
from __future__ import annotations
from .bars import Sym
from .config import Cfg, hm
from .regime import Regime
from .ticks import plan, tick_size

KNOWN_WINRATE = {
    "跌破今日低點": "歷史勝率（原作者的數字，我沒有核對）：近 20 日 60.0%、40 日 68.4%、59 日 65.1%；每日最早 3 筆接近打平",
    "區間跌破": "歷史勝率（原作者的數字，我沒有核對）：20 日 60.0%、40 日 63.3%、59 日 57.6%；扣掉前 3 大獲利日轉負",
}


def evaluate(sym: Sym, sig: dict, entry: float, regime: Regime, cfg: Cfg, minute: int) -> dict:
    side = sig["side"]
    p = plan(entry, sig["stop"], side, cfg, sym.limit_up, sym.limit_down)
    g = []   # (名稱, 過了嗎, 說明, 是不是硬門檻)

    def add(name, ok, detail, hard=True):
        g.append({"name": name, "ok": bool(ok), "detail": detail, "hard": hard})

    want = "偏多" if side == "多" else "偏空"
    add("情境同邊", regime.side == want, f"大盤目前{regime.side}，做{side}需要{want}")

    if not p["ok"]:
        add("停損位置", False, p["why"])
        return _finish(sym, sig, entry, p, g, regime, cfg)

    add("一張停損 ≤ 2,000", p["stop_amt"] <= cfg.max_loss_per_trade,
        f"停損 {p['risk']} 元 × 1,000 股 = {p['stop_amt']:,} 元")
    add("成本佔比 < 30%", p["cost_ratio"] < cfg.cost_ratio_max,
        f"成本 {p['cost']:,} 元（手續費＋稅 {p['fee_tax']:,}、滑價 {p['slip']:,}）÷ 停損 {p['stop_amt']:,} = {p['cost_ratio']*100:.0f}%")
    add("淨風報比 ≥ 0.8", p["net_rr"] >= cfg.net_rr_min,
        f"淨風報比 {p['net_rr']:.2f}" + ("（停利被漲跌停卡住）" if p["target_clamped"] else ""))
    add("一張金額在額度內", p["lot_amount"] <= cfg.quota, f"一張 {p['lot_amount']:,.0f} 元")
    at_limit = (side == "多" and sym.limit_up and entry >= sym.limit_up) or \
               (side == "空" and sym.limit_down and entry <= sym.limit_down)
    add("沒貼漲跌停", not at_limit, f"漲停 {sym.limit_up}／跌停 {sym.limit_down}")
    add("在時間窗內", minute <= hm(cfg.t_last_alert), f"{cfg.t_last_alert} 之後不找新倉")

    # 以下幾關：ORB／FVG 是硬門檻（核心 8 項），其餘只當提醒標示
    core = sig["kind"] in ("ORB", "FVG")
    vdev = sym.vwap_dev()
    if vdev is not None:
        ok = vdev > 0 if side == "多" else vdev < 0
        add("個股均價同邊", ok, f"距均價 {vdev*100:+.2f}%", hard=core)
    co = sym.chg_open()
    rs = (co - regime.chg_open()) if co is not None else None
    if rs is not None:
        ok = rs > 0 if side == "多" else rs < 0
        add("相對強弱同邊", ok, f"rs {rs*100:+.2f}%", hard=core)
    vr = sym.vol_ratio(-1)
    if vr is None:
        add("量能配合", False, "量比 N/A（同日前面不足 5 根 5 分 K）", hard=core)
    else:
        hot = "，過熱" if vr > cfg.vol_ratio_hot else ""
        add("量能配合", vr >= cfg.vol_ratio_min, f"量比 {vr:.2f}{hot}", hard=core)
    elapsed = max(1, minute - hm(cfg.t_open))
    proj = sym.total_amt * 270 / min(270, elapsed)
    add("盤中流動性", sym.total_amt >= cfg.today_amount_min and proj >= cfg.today_projected_min,
        f"今日累計 {sym.total_amt/1e8:.2f} 億、推估全日 {proj/1e8:.2f} 億", hard=core)
    if sym.bid and sym.ask:
        sp = round((sym.ask - sym.bid) / tick_size(entry))
        add("買賣價差正常", sp <= cfg.max_spread_ticks, f"價差 {sp} 個 tick", hard=core)
    return _finish(sym, sig, entry, p, g, regime, cfg, rs=rs, vr=vr, vdev=vdev)


def _finish(sym, sig, entry, p, g, regime, cfg, rs=None, vr=None, vdev=None) -> dict:
    blocked = [x for x in g if x["hard"] and not x["ok"]]
    warns = [x for x in g if not x["hard"] and not x["ok"]]
    passed = not blocked
    rsi = sym.rsi()
    notes = []
    if vr is not None and vr > cfg.vol_ratio_hot: notes.append("量比過熱，不因爆量就追")
    if rsi is not None and ((sig["side"] == "多" and rsi >= 80) or (sig["side"] == "空" and rsi <= 20)):
        notes.append("RSI 過熱")
    if sym.atr_pct is not None:
        if sym.atr_pct < 0.03: notes.append("ATR < 3%，波動太小、成本容易吃掉")
        elif sym.atr_pct >= 0.08: notes.append("ATR ≥ 8%，停損容易超預算")
    return {
        "verdict": "可提醒" if passed else "觀察",
        "blocked": [f"{x['name']}：{x['detail']}" for x in blocked],
        "warns": [f"{x['name']}：{x['detail']}" for x in warns],
        "gates": g, "plan": p if p.get("ok") else None,
        "ind": {"rsi": rsi, "vol_ratio": vr, "atr_pct": sym.atr_pct, "rs": rs, "vwap_dev": vdev,
                "regime": regime.side},
        "notes": notes,
        "winrate": KNOWN_WINRATE.get(sig["kind"], "歷史勝率：未核對"),
    }
