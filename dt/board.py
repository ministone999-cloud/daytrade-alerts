"""把目前狀態寫成 live.json，推到 GitHub 的 live 分支，給網頁看板讀。"""
from __future__ import annotations
import json, os, subprocess, time
from .engine import Engine, hhmm
from .privacy import redact

KEEP = ("id", "code", "name", "exch", "kind", "tags", "side", "strict", "verdict", "notify", "status", "outcome",
        "sig_time", "sig_close", "locked_at", "delay_sec", "level", "note", "entry", "stop", "target", "price",
        "r_now", "stop_amt", "cost_est", "cost_ratio", "net_rr", "blocked", "warns", "notes", "ind", "winrate",
        "exit", "exit_time", "gross", "cost", "net", "limit_up", "limit_down", "merged_into", "target_clamped", "ref")


def snapshot(eng: Engine, phase: str, extra: dict | None = None) -> dict:
    s = eng.summary()
    warn = []
    if s["otc_chg"] is not None and s["idx_chg"] * s["otc_chg"] < 0 and abs(s["idx_chg"] - s["otc_chg"]) > 0.003:
        warn.append("加權和櫃買方向不同，不要只看指數")
    b = s["breadth"]
    if eng.regime.side == "偏多" and b["跌"] > b["漲"] * 1.5:
        warn.append("指數偏多但觀察池下跌家數明顯較多，可能是少數權值股在拉")
    if eng.regime.side == "偏空" and b["漲"] > b["跌"] * 1.5:
        warn.append("指數偏空但觀察池上漲家數明顯較多")
    return {
        "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600)),
        "date": eng.date, "phase": phase, "clock": hhmm(eng.minute, eng.sec % 60),
        "regime": {"side": eng.regime.side, "text": eng.regime.describe(), "flips": s["regime_flips"],
                   "idx_chg": s["idx_chg"], "otc_chg": s["otc_chg"], "breadth": b, "warn": warn},
        "coverage": f"今天掃描 {len(eng.syms)} 檔（流動性預篩，不是全市場逐檔）",
        "summary": {k: s[k] for k in ("嚴格全做", "帳戶模擬", "全部訊號（含觀察）", "各類型")},
        "risk": {"單筆停損": eng.cfg.max_loss_per_trade, "單日熔斷": eng.cfg.daily_stop, "一天最多": eng.cfg.max_trades},
        "alerts": [{k: a.get(k) for k in KEEP} for a in _for_board(eng.alerts)],
        **(extra or {}),
    }


def _for_board(alerts: list, grid_cap: int = 120) -> list:
    """主訊號全留；格子類只留「可提醒」的，加上最近 grid_cap 筆，避免檔案太大。"""
    main = [a for a in alerts if a["strict"]]
    grid = [a for a in alerts if not a["strict"]]
    good = [a for a in grid if a["verdict"] == "可提醒"]
    rest = [a for a in grid if a["verdict"] != "可提醒"][-grid_cap:]
    return sorted(main + good + rest, key=lambda a: a["id"])


class LivePusher:
    """用一個獨立的 live 分支放 live.json，每次覆蓋同一個 commit，不會把歷史塞爆。"""
    def __init__(self, log=print, dirname="_live"):
        self.log, self.dir = log, dirname
        self.enabled = os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("PUSH_LIVE", "1") == "1"
        self.ready = False

    def _git(self, *args, cwd=None, check=True):
        return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True)

    def setup(self):
        if not self.enabled:
            return
        try:
            self._git("config", "user.name", "github-actions[bot]")
            self._git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
            self._git("worktree", "add", "--detach", self.dir)
            self._git("checkout", "--orphan", "live", cwd=self.dir)
            self._git("rm", "-rf", "-q", ".", cwd=self.dir, check=False)
            self.ready = True
        except Exception as ex:
            self.log(f"看板分支準備失敗（提醒照常，只是網頁不會更新）：{redact(getattr(ex, 'stderr', ex))}")

    def push(self, data: dict, quotes: dict | None = None):
        if not self.ready:
            return
        try:
            with open(os.path.join(self.dir, "live.json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            if quotes is not None:
                with open(os.path.join(self.dir, "quotes.json"), "w", encoding="utf-8") as f:
                    json.dump(quotes, f, ensure_ascii=False)
            self._git("add", "-A", cwd=self.dir)
            has_head = self._git("rev-parse", "--verify", "-q", "HEAD", cwd=self.dir, check=False).returncode == 0
            self._git("commit", "-q", *(["--amend"] if has_head else []), "-m", "live", cwd=self.dir)
            self._git("push", "-q", "-f", "origin", "live", cwd=self.dir)
        except Exception as ex:
            self.log(f"看板推送失敗：{redact(getattr(ex, 'stderr', ex))}")
