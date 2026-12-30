"""通知：GitHub Issue（主要）、Telegram（選用）。沒設定的管道自動略過。

金鑰只從環境變數讀（GitHub Secrets），不寫在程式或聊天裡。
Issue 會 @ 儲存庫擁有者，讓對方收到 GitHub 通知。
"""
from __future__ import annotations
import json, os, urllib.error, urllib.request
from .privacy import redact


def _pct(x, digits=2, sign=True):
    if x is None:
        return "N/A"
    return f"{x*100:+.{digits}f}%" if sign else f"{x*100:.{digits}f}%"


def _num(x, fmt="{:.2f}"):
    return "N/A" if x is None else fmt.format(x)


def alert_subject(a: dict) -> str:
    return (f"🔔 做{a['side']} {a['code']} {a['name']}｜{'＋'.join(a.get('tags', [a['kind']]))}"
            f"｜進 {a['entry']} 損 {a['stop']} 利 {a['target']}")


def alert_text(a: dict) -> str:
    ind = a["ind"]
    L = []
    L.append(f"【做{a['side']}】{a['code']} {a['name']}（{'上市' if a['exch']=='TSE' else '上櫃'}）— {a['kind']}")
    L.append(f"訊號：{a['sig_time']} 的 5 分 K 收在 {a['sig_close']}，{a['note']}")
    L.append("")
    L.append("價格階梯")
    rows = [("停利（1.5R）", a["target"]), ("進場參考（下一根開盤）", a["entry"]), ("停損", a["stop"])]
    if a["side"] == "空":
        rows = rows[::-1]
    for k, v in rows:
        L.append(f"  {v:>8}  {k}")
    if a.get("target_clamped"):
        L.append(f"  ※ 原本停利 {a['raw_target']} 超過漲跌停，已卡在漲跌停價重算")
    L.append(f"  今日漲停 {a['limit_up']}／跌停 {a['limit_down']}")
    L.append("")
    L.append(f"一張停損 {a['stop_amt']:,} 元｜成本約 {a['cost_est']:,} 元（佔停損 {_pct(a['cost_ratio'],0,False)}）｜淨風報比 {a['net_rr']:.2f}")
    L.append(f"RSI {_num(ind['rsi'],'{:.0f}')}｜量比 {_num(ind['vol_ratio'])}｜ATR {_pct(ind['atr_pct'],1,False)}｜"
             f"rs {_pct(ind['rs'])}｜距均價 {_pct(ind['vwap_dev'])}｜大盤 {ind['regime']}")
    L.append("")
    L.append("放行原因：" + "、".join(g["name"] for g in a["gates"] if g["ok"] and g["hard"]))
    if a["warns"]:
        L.append("要留意：" + "；".join(a["warns"]))
    if a["notes"]:
        L.append("警示：" + "；".join(a["notes"]))
    L.append(a["winrate"])
    L.append("")
    L.append(f"觸發 {a['sig_time']}、鎖定 {a['locked_at']}（延遲 {a['delay_sec']} 秒）。"
             "這是紀律檢查的提醒，不是下單指令；要不要做由妳決定，沒好位置就空手。")
    return "\n".join(L)


def exit_text(a: dict) -> str:
    return (f"【出場】{a['code']} {a['name']} 做{a['side']}（{a['kind']}）{a['outcome']}："
            f"進 {a['entry']} → 出 {a['exit']}（{a['exit_time']}），毛利 {a['gross']:,}、成本 {a['cost']:,}、"
            f"淨 {a['net']:+,} 元（紙上模擬一張）")


def summary_text(s: dict, alerts: list) -> str:
    def line(name, x):
        wr = "N/A" if x["勝率"] is None else f"{x['勝率']*100:.0f}%"
        return f"{name}：{x['提醒數']} 筆，賺 {x['賺']} 賠 {x['賠']}，勝率 {wr}，淨損益 {x['淨損益']:+,} 元"
    L = [f"當沖提醒 {s['date']} 收盤整理（紙上模擬，每筆一張）", "",
         f"大盤情境：收在{s['regime']}。{s['regime_text']}",
         "翻邊紀錄：" + ("、".join(f"{t} 轉{x}" for t, x in s["regime_flips"]) or "無"),
         f"觀察 {s['breadth']['觀察檔數']} 檔：漲 {s['breadth']['漲']}、跌 {s['breadth']['跌']}", "",
         line("帳戶模擬（最多 3 筆、虧 3,500 熔斷）", s["帳戶模擬"]),
         line("嚴格全做（所有推播的提醒）", s["嚴格全做"]),
         line("全部訊號（含沒過門檻的觀察）", s["全部訊號（含觀察）"]), ""]
    done = [a for a in alerts if a["notify"]]
    if done:
        L.append("逐筆：")
        for a in done:
            if a["status"] == "已出場":
                L.append(f"  {a['locked_at'][:5]} {a['code']} {a['name']} 做{a['side']} {a['kind']}：進 {a['entry']}／損 {a['stop']}／利 {a['target']}"
                         f" → {a['outcome']} 出 {a['exit']}，毛 {a['gross']:+,}、成本 {a['cost']:,}、淨 {a['net']:+,}")
            else:
                L.append(f"  {a['locked_at'][:5]} {a['code']} {a['name']} 做{a['side']} {a['kind']}：{a['status']}")
    else:
        L.append("今天沒有任何提醒通過全部門檻。")
    L.append("")
    L.append("這些都是紙上模擬，不等於帳戶損益。")
    return "\n".join(L)


class Notifier:
    def __init__(self, log=print):
        e = os.environ
        self.log = log
        self.tg_token, self.tg_chat = e.get("TELEGRAM_TOKEN", ""), e.get("TELEGRAM_CHAT_ID", "")
        self.gh_token = e.get("GITHUB_TOKEN", "")
        self.gh_repo = e.get("GITHUB_REPOSITORY", "")
        self.owner = (e.get("NOTIFY_OWNER") or e.get("GITHUB_REPOSITORY_OWNER")
                      or (self.gh_repo.split("/")[0] if self.gh_repo else "") or "ministone999-cloud")
        flag = e.get("NOTIFY_ISSUE", "")
        self.use_issue = flag != "0" and bool(self.gh_token and self.gh_repo)
        if flag == "1":
            self.use_issue = bool(self.gh_token and self.gh_repo)
        self._issue_no = None
        self.dry = e.get("NOTIFY_DRY", "") == "1"

    def channels(self) -> list:
        out = []
        if self.use_issue: out.append("GitHub Issue")
        if self.tg_token and self.tg_chat: out.append("Telegram")
        return out

    def send(self, subject: str, body: str):
        subject, body = redact(subject), redact(body)
        self.log(f"[通知] {subject}")
        if self.dry:
            return
        for fn in (self._issue, self._telegram):
            try:
                fn(subject, body)
            except Exception as ex:           # 通知失敗不能讓主程式停掉
                self.log(f"[通知失敗] {fn.__name__}: {type(ex).__name__}: {redact(ex)}")

    def _telegram(self, subject, body):
        if not (self.tg_token and self.tg_chat):
            return
        data = json.dumps({"chat_id": self.tg_chat, "text": f"{subject}\n\n{body}"[:4000]}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.tg_token}/sendMessage", data=data,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15).read()

    def _gh(self, method, path, payload=None):
        req = urllib.request.Request(f"https://api.github.com/repos/{self.gh_repo}{path}", method=method,
                                     data=json.dumps(payload).encode() if payload is not None else None,
                                     headers={"Authorization": f"Bearer {self.gh_token}",
                                              "Accept": "application/vnd.github+json",
                                              "Content-Type": "application/json", "User-Agent": "daytrade-alerts"})
        try:
            raw = urllib.request.urlopen(req, timeout=20).read() or b"{}"
        except urllib.error.HTTPError as ex:
            detail = redact(ex.read().decode("utf-8", "replace")[:300])
            raise RuntimeError(f"GitHub API {ex.code} {path}: {detail}") from None
        return json.loads(raw)

    def _mention_block(self, subject, body) -> str:
        # @ 一定要在程式碼區塊外面，GitHub 才會寄通知。
        return (f"@{self.owner}\n\n**{redact(subject)}**\n\n"
                f"```\n{redact(body)}\n```\n")

    def _issue(self, subject, body):
        if not self.use_issue:
            return
        text = self._mention_block(subject, body)
        if self._issue_no is None:
            payload = {"title": redact(subject)[:240], "body": text, "assignees": [self.owner]}
            try:
                r = self._gh("POST", "/issues", payload)
            except RuntimeError:
                payload.pop("assignees", None)
                r = self._gh("POST", "/issues", payload)
            self._issue_no = r.get("number")
            self.log(f"已建立 GitHub Issue #{self._issue_no}")
        else:
            self._gh("POST", f"/issues/{self._issue_no}/comments", {"body": text})
            self.log(f"已在 GitHub Issue #{self._issue_no} 留言")
