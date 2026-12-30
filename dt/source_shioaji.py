"""永豐 Shioaji 報價來源。只用「行情」功能：登入、商品檔、日線、快照、（中途啟動時）今天的分 K。

這個檔案完全沒有呼叫任何下單函式；金鑰建議也只開「行情」權限，程式想下單也下不了。
"""
from __future__ import annotations
import datetime as dt, os, time
from typing import Optional
from .bars import Sym, Bar, bucket
from .config import Cfg, hm
from .privacy import capture_stdio, redact

SNAP_FIELDS = ("code", "open", "high", "low", "close", "average_price", "total_volume", "total_amount",
               "buy_price", "sell_price", "yesterday_volume", "change_rate", "ts")

# Shioaji 1.7 起指數改用交易所代碼：加權 IX0001、櫃買 IX0043。舊碼 001／101 已失效。
IDX_TSE = "IX0001"
IDX_OTC = "IX0043"


def _get(o, k, default=None):
    try:
        v = getattr(o, k)
        return default if v is None else v
    except Exception:
        return default


def _exch_name(c) -> str:
    ex = _get(c, "exchange", "")
    return str(getattr(ex, "value", ex) or "")


class SjSource:
    def __init__(self, cfg: Cfg, log=print):
        self.cfg, self.log = cfg, log
        self.api = None
        self.contracts: dict = {}      # code → 商品檔
        self.idx_tse = None
        self.idx_otc = None
        self.calls = 0
        self.last_daily_sample = None  # 給連線測試看單位，不含個資
        self.quote_contracts: dict = {}  # code → (contract, name, kind)

    def _log(self, msg: str):
        self.log(redact(msg))

    # ── 連線 ──
    def connect(self):
        import shioaji as sj
        key, sec = os.environ.get("SJ_API_KEY", ""), os.environ.get("SJ_SECRET_KEY", "")
        if not key or not sec:
            raise RuntimeError("找不到 SJ_API_KEY／SJ_SECRET_KEY（要先存到 GitHub Secrets）")
        self.api = sj.Shioaji(simulation=False)
        with capture_stdio():
            # subscribe_trade=False：不訂委託回報。不下單、不啟用 CA。
            # 原生層仍可能直接寫 fd 1／2，由 install_fd_redactor 與 workflow 過濾處理。
            self.api.login(api_key=key, secret_key=sec, subscribe_trade=False)
        try:
            self.api.fetch_contracts(contract_download=True)
        except Exception as ex:
            self._log(f"fetch_contracts 略過（1.7 起商品檔會在查詢時自動載入）：{type(ex).__name__}: {ex}")
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                if len(list(self._group("Stocks", "TSE"))) > 500:
                    break
            except Exception:
                pass
            time.sleep(2)
        self.idx_tse = self._index("TSE", IDX_TSE)
        self.idx_otc = self._index("OTC", IDX_OTC)
        self._log(f"已登入；加權指數商品{'有 ' + IDX_TSE if self.idx_tse else '找不到 ' + IDX_TSE}、"
                  f"櫃買指數商品{'有 ' + IDX_OTC if self.idx_otc else '找不到 ' + IDX_OTC}")

    def _group(self, cat: str, exch: str):
        c = getattr(self.api.Contracts, cat)
        return getattr(c, exch)

    def _index(self, exch: str, code: str):
        tries = (lambda: self.api.contracts.get(code),
                 lambda: self._group("Indexs", exch)[code],
                 lambda: getattr(self._group("Indexs", exch), f"{exch}{code}"),
                 lambda: self.api.Contracts.Indexs[code])
        for t in tries:
            try:
                c = t()
                if c is not None:
                    return c
            except Exception:
                continue
        return None

    def logout(self):
        try:
            self.api.logout()
        except Exception:
            pass

    def usage(self) -> str:
        try:
            u = self.api.usage()
            return f"今日流量 {u.bytes/1e6:.1f} MB／上限 {u.limit_bytes/1e6:.0f} MB"
        except Exception as ex:
            return f"流量查詢失敗：{redact(ex)}"

    def usage_raw(self):
        return self.api.usage()

    def contract_counts(self) -> dict:
        out = {}
        for exch in ("TSE", "OTC"):
            try:
                out[exch] = len(list(self._group("Stocks", exch)))
            except Exception as ex:
                out[exch] = f"讀不到：{redact(ex)}"
        return out

    # ── 商品檔：可當沖的上市櫃普通股 ──
    def tradable(self) -> dict:
        out = {}
        for exch in ("TSE", "OTC"):
            try:
                grp = list(self._group("Stocks", exch))
            except Exception as ex:
                self._log(f"讀不到 {exch} 商品檔：{ex}")
                continue
            for c in grp:
                code = str(_get(c, "code", ""))
                if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                    continue          # 只留四碼普通股，排除 ETF、權證、特別股
                if "Yes" not in str(_get(c, "day_trade", "")):
                    continue          # 不能現股當沖（先買後賣＋先賣後買）的不看
                info = c
                if _get(c, "name") in (None, "") or _get(c, "reference") in (None, 0, 0.0):
                    try:
                        info = self.api.contracts.info(c) or c
                    except Exception:
                        info = c
                out[code] = (info, exch)
        return out

    def prepare_quote_universe(self) -> int:
        """全市場普通股與 ETF。失敗時清空，不影響提醒觀察池。"""
        from .quotes import is_quote_code, kind_of
        out = {}
        for exch in ("TSE", "OTC"):
            try:
                grp = list(self._group("Stocks", exch))
            except Exception as ex:
                self._log(f"報價存檔讀不到 {exch} 商品檔：{ex}")
                continue
            for c in grp:
                code = str(_get(c, "code", ""))
                if not is_quote_code(code):
                    continue
                name = str(_get(c, "name", "") or "")
                if not name:
                    try:
                        info = self.api.contracts.info(c)
                        name = str(_get(info, "name", "") or "")
                    except Exception:
                        pass
                out[code] = (c, name, kind_of(code))
        self.quote_contracts = out
        self._log(f"報價存檔商品 {len(out)} 檔（普通股與 ETF）")
        return len(out)

    def poll_market_quotes(self, today: Optional[dt.date] = None, reused: Optional[dict] = None,
                           reused_idx=None, reused_otc=None):
        """全市場快照。單次最多 450 檔，低於官方上限 500。提醒剛抓到的觀察池可重用。"""
        from .quotes import QUOTES_BUDGET_SEC, SNAP_BATCH, SNAP_TIMEOUT_MS, row_from_snap
        reused = reused or {}
        items = list(self.quote_contracts.items())
        extra = []
        if self.idx_tse is not None:
            extra.append((IDX_TSE, self.idx_tse, "加權", "指數"))
        if self.idx_otc is not None:
            extra.append((IDX_OTC, self.idx_otc, "櫃買", "指數"))
        rows, indices = [], {}
        packed = []
        for code, (c, name, kind) in items:
            snap = reused.get(code)
            if snap:
                rows.append(row_from_snap(code, name, snap, kind))
            else:
                packed.append((code, c, name, kind))
        for code, c, name, kind in extra:
            snap = reused_idx if name == "加權" else reused_otc
            if snap:
                indices[name] = row_from_snap(code, name, snap, kind)
            else:
                packed.append((code, c, name, kind))
        deadline = time.time() + QUOTES_BUDGET_SEC
        for i in range(0, len(packed), SNAP_BATCH):
            left_ms = int((deadline - time.time()) * 1000)
            if left_ms < 500:
                raise TimeoutError("全市場快照超過時間上限")
            chunk = packed[i:i + SNAP_BATCH]
            res = self.api.snapshots([x[1] for x in chunk], timeout=min(SNAP_TIMEOUT_MS, left_ms))
            self.calls += 1
            by_code = {str(_get(r, "code", "")): r for r in res}
            for code, _c, name, kind in chunk:
                r = by_code.get(code)
                if r is None:
                    continue
                d = {k: _get(r, k) for k in SNAP_FIELDS}
                if today is not None and not _same_day(d.get("ts"), today):
                    continue
                row = row_from_snap(code, name, d, kind)
                if kind == "指數":
                    indices[name] = row
                else:
                    rows.append(row)
            time.sleep(0.25)          # 全市場分批，避免跟提醒搶每 10 秒 50 次的查詢額度
        rows.sort(key=lambda x: x["代號"])
        return rows, indices

    # ── 日線：往回抓 n 個交易日 ──
    def daily(self, today: dt.date, n: int = 21) -> dict:
        rows: dict = {}
        d, got, tries = today - dt.timedelta(days=1), 0, 0
        self.last_daily_sample = None
        while got < n and tries < 45:
            tries += 1
            if d.weekday() < 5:
                try:
                    q = self.api.daily_quotes(date=d)
                    self.calls += 1
                    codes = list(q.Code)
                except TypeError:
                    q = self.api.daily_quotes(date=d.isoformat())
                    self.calls += 1
                    codes = list(q.Code)
                except Exception as ex:
                    self._log(f"daily_quotes {d} 失敗：{ex}")
                    codes = []
                    q = None
                if codes:
                    got += 1
                    O, H, L, C, A = list(q.Open), list(q.High), list(q.Low), list(q.Close), list(q.Amount)
                    V = list(q.Volume) if hasattr(q, "Volume") else [None] * len(codes)
                    if self.last_daily_sample is None:
                        for i, code in enumerate(codes):
                            if str(code) == "2330" or (C[i] and A[i]):
                                vol = V[i] if i < len(V) else None
                                self.last_daily_sample = {
                                    "date": d.isoformat(), "code": str(code),
                                    "close": C[i], "volume": vol, "amount": A[i],
                                    "amount_over_close_vol": (
                                        (float(A[i]) / (float(C[i]) * float(vol)))
                                        if C[i] and vol else None),
                                }
                                if str(code) == "2330":
                                    break
                    for i, code in enumerate(codes):
                        if C[i] and H[i] and L[i]:
                            rows.setdefault(str(code), []).append(
                                {"d": d.isoformat(), "o": O[i], "h": H[i], "l": L[i], "c": C[i], "amt": float(A[i] or 0)})
            d -= dt.timedelta(days=1)
        for v in rows.values():
            v.reverse()               # 改成由舊到新
        self._log(f"日線抓到 {got} 個交易日、{len(rows)} 檔")
        return rows

    def punished(self) -> set:
        try:
            p = self.api.punish()
            self.calls += 1
            return {str(x) for x in p.code}
        except Exception as ex:
            self._log(f"處置股名單抓不到（先當作沒有）：{ex}")
            return set()

    # ── 建立今天的觀察池 ──
    def build_universe(self, today: dt.date) -> dict:
        cfg = self.cfg
        trad = self.tradable()
        hist = self.daily(today)
        bad = self.punished()
        cand = []
        for code, (c, exch) in trad.items():
            h = hist.get(code)
            if not h or code in bad:
                continue
            last = h[-1]
            prev_amt = last["amt"]
            avg5 = sum(x["amt"] for x in h[-5:]) / len(h[-5:])
            lots = prev_amt / (last["c"] * 1000) if last["c"] else 0
            if lots < cfg.prev_lots_min:
                continue
            if exch == "OTC":
                rng = (last["h"] - last["l"]) / last["c"]
                if prev_amt < cfg.otc_amount_min or rng < cfg.otc_range_min:
                    continue
            elif max(prev_amt, avg5) < cfg.prev_amount_min:
                continue
            ref = float(_get(c, "reference", 0) or last["c"])
            s = Sym(code=code, name=str(_get(c, "name", "")), exch=exch, ref=ref,
                    limit_up=float(_get(c, "limit_up", 0) or 0), limit_down=float(_get(c, "limit_down", 0) or 0))
            s.prev_high, s.prev_low = last["h"], last["l"]
            s.prev5_high, s.prev5_low = max(x["h"] for x in h[-5:]), min(x["l"] for x in h[-5:])
            s.ma5 = round(sum(x["c"] for x in h[-5:]) / len(h[-5:]), 2)
            s.ma20 = round(sum(x["c"] for x in h[-20:]) / 20, 2) if len(h) >= 20 else 0.0
            trs = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(h[:-1], h[1:])][-14:]
            s.atr_pct = (sum(trs) / len(trs) / last["c"]) if trs else None
            s.prev_amount, s.avg5_amount, s.prev_lots = prev_amt, avg5, lots
            cand.append(s)
        cand.sort(key=lambda x: -x.prev_amount)
        cand = cand[:cfg.universe_size]
        self.contracts = {s.code: trad[s.code][0] for s in cand}
        self._log(f"可當沖普通股 {len(trad)} 檔 → 處置股 {len(bad)} 檔排除 → 過流動性門檻取前 {len(cand)} 檔")
        return {s.code: s for s in cand}

    # ── 每輪抓價 ──
    def poll(self, today: Optional[dt.date] = None):
        """today 有給的話，丟掉「最後成交不是今天」的快照（開盤前還沒成交的股票會回昨天的資料）。"""
        cons = list(self.contracts.values())
        extra = [x for x in (self.idx_tse, self.idx_otc) if x is not None]
        snaps = {}
        idx = otc = None
        allc = cons + extra
        idx_code = str(_get(self.idx_tse, "code", IDX_TSE)) if self.idx_tse is not None else IDX_TSE
        otc_code = str(_get(self.idx_otc, "code", IDX_OTC)) if self.idx_otc is not None else IDX_OTC
        for i in range(0, len(allc), 450):
            res = self.api.snapshots(allc[i:i + 450])
            self.calls += 1
            for r in res:
                d = {k: _get(r, k) for k in SNAP_FIELDS}
                code = str(d["code"])
                if today is not None and not _same_day(d.get("ts"), today):
                    continue
                if self.idx_tse is not None and code == idx_code and code not in self.contracts:
                    idx = d
                elif self.idx_otc is not None and code == otc_code and code not in self.contracts:
                    otc = d
                else:
                    snaps[code] = d
        return snaps, idx, otc

    # ── 中途才啟動：用今天的 1 分 K 把前面的 5 分 K 補回來（每檔一次查詢）──
    def backfill(self, syms: dict, regime, today: dt.date, now_min: int) -> int:
        ok = 0
        day = today.isoformat()
        cur_b = bucket(now_min)
        for code, s in syms.items():
            try:
                k = self.api.kbars(self.contracts[code], start=day, end=day)
                self.calls += 1
                bars = _five_min(list(k.ts), list(k.Open), list(k.High), list(k.Low), list(k.Close), list(k.Volume), cur_b)
                if bars and bars[0].t0 == hm(self.cfg.t_open):
                    s.bars, s.complete_from_open = bars, True
                    ok += 1
                else:
                    s.complete_from_open = False
            except Exception as ex:
                s.complete_from_open = False
                self._log(f"補 K 失敗 {code}：{ex}")
            time.sleep(0.12)          # 查詢有每 5 秒次數上限，慢慢來
        if self.idx_tse is not None:
            try:
                k = self.api.kbars(self.idx_tse, start=day, end=day)
                regime.seed([float(x) for x in k.Close])
            except Exception as ex:
                self._log(f"指數補資料失敗：{ex}")
        self._log(f"中途啟動：{ok}/{len(syms)} 檔補齊今天稍早的 K 線")
        return ok


def ts_as_taipei_naive(ts) -> Optional[dt.datetime]:
    """台股 Snapshot／Kbars 的 ts：奈秒，且把台北牆上時間當成 UTC 來編碼。"""
    try:
        t = int(ts)
        if t <= 0:
            return None
        if t > 10**14:          # 奈秒
            sec = t / 1e9
        elif t > 10**11:        # 毫秒
            sec = t / 1e3
        else:
            sec = float(t)
        return dt.datetime.fromtimestamp(sec, dt.timezone.utc).replace(tzinfo=None)
    except Exception:
        return None


def _same_day(ts, today: dt.date) -> bool:
    """快照 ts 是奈秒。官方範例把台北 14:30 編成 UTC 14:30，所以用 UTC 日曆日＝台北交易日。

    盤後定價的 14:30 仍算今天。盤中主程式 13:26 就停，不會把 14:30 當成新的交易時段。
    """
    wall = ts_as_taipei_naive(ts)
    if wall is None:
        return True
    return wall.date() == today


def _five_min(ts, O, H, L, C, V, cur_bucket: int) -> list:
    """1 分 K（ts 是該分鐘結束時間、台北牆上時間編成的奈秒）→ 已收完的 5 分 K。"""
    out: dict = {}
    for i, t in enumerate(ts):
        sod = int(t // 1_000_000_000) % 86400
        m = sod // 60 - 1                       # 這根 1 分 K 的開始分鐘
        if m < 9 * 60 or m >= 13 * 60 + 25:
            continue
        b = bucket(m)
        if b >= cur_bucket:
            continue                            # 還沒收完的那根不要
        x = out.get(b)
        if x is None:
            out[b] = Bar(b, O[i], H[i], L[i], C[i], float(V[i]))
        else:
            x.h, x.l, x.c, x.v = max(x.h, H[i]), min(x.l, L[i]), C[i], x.v + float(V[i])
    return [out[k] for k in sorted(out)]
