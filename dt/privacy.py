"""公開儲存庫用的個資遮蔽：執行紀錄、Issue、例外訊息都先經過這裡。

Shioaji 原生層會直接寫 fd 1／2，內容含身分證字號。Python 的 sys.stdout 過濾攔不到，
所以這裡會把行程的 stdout／stderr 接到 pipe，再過濾後寫回原本的輸出。
"""
from __future__ import annotations
import atexit, io, os, re, sys, threading
from contextlib import contextmanager

_ID = re.compile(r"[A-Za-z][12]\d{8}")
_KV = re.compile(
    r"(?i)\b(person_id|account_id|broker_id|username|user_name|account|身分證字號|身分證|姓名)"
    r"\s*[=:：]\s*['\"]?[^,'\"\s\]\}]+"
)
_TOKEN = re.compile(r"(?i)(api[_-]?key|secret[_-]?key|sj_api_key|sj_secret_key|authorization|bearer)\s*[=:：]\s*['\"]?[^\s,'\"]+")
_ACC_REPR = re.compile(r"(StockAccount|FutureAccount|IntlAccount)\([^)]*\)")
_NATIVE = re.compile(
    r"(Response Code:|Event Code:|#P2P/|PYAPI/|Event: Session|Event: Subscribe|"
    r"Session up|Session Property|Solace|SOLCLIENT)",
    re.I,
)

_GUARD = {"installed": False, "orig_out": None, "orig_err": None, "threads": []}


def redact(text) -> str:
    if text is None:
        return ""
    s = str(text)
    for env_name in ("SJ_API_KEY", "SJ_SECRET_KEY", "GITHUB_TOKEN"):
        val = os.environ.get(env_name) or ""
        if len(val) >= 6:
            s = s.replace(val, "***")
    s = _ACC_REPR.sub(r"\1(***)", s)
    s = _KV.sub(lambda m: m.group(1) + "=***", s)
    s = _TOKEN.sub(lambda m: m.group(1) + "=***", s)
    s = _ID.sub("***", s)
    return s


def sanitize_line(line: str) -> str:
    """原生連線列整行丟掉；其餘做個資遮蔽。"""
    raw = line.rstrip("\n")
    if _NATIVE.search(raw):
        return ""
    return redact(raw)


class RedactingIO(io.TextIOBase):
    def __init__(self, inner):
        self._inner = inner
        self._buf = ""

    def write(self, s):
        if not isinstance(s, str):
            s = str(s)
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            clean = sanitize_line(line)
            if clean:
                self._inner.write(clean + "\n")
        return len(s)

    def flush(self):
        if self._buf:
            clean = sanitize_line(self._buf)
            if clean:
                self._inner.write(clean)
            self._buf = ""
        self._inner.flush()

    def isatty(self):
        return False

    @property
    def encoding(self):
        return getattr(self._inner, "encoding", "utf-8")


def install_redacting_stdio():
    if not isinstance(sys.stdout, RedactingIO):
        sys.stdout = RedactingIO(sys.stdout)
    if not isinstance(sys.stderr, RedactingIO):
        sys.stderr = RedactingIO(sys.stderr)


def _pump(read_fd: int, write_fd: int):
    buf = b""
    try:
        while True:
            chunk = os.read(read_fd, 4096)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                clean = sanitize_line(raw.decode("utf-8", "replace"))
                if clean:
                    os.write(write_fd, (clean + "\n").encode("utf-8", "replace"))
        if buf:
            clean = sanitize_line(buf.decode("utf-8", "replace"))
            if clean:
                os.write(write_fd, clean.encode("utf-8", "replace"))
    except Exception:
        pass
    finally:
        try:
            os.close(read_fd)
        except Exception:
            pass


def install_fd_redactor():
    """攔截原生層直接寫入的 fd 1／2。可重複呼叫。"""
    if _GUARD["installed"]:
        return
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    orig_out = os.dup(1)
    orig_err = os.dup(2)
    r_out, w_out = os.pipe()
    r_err, w_err = os.pipe()
    os.dup2(w_out, 1)
    os.dup2(w_err, 2)
    os.close(w_out)
    os.close(w_err)
    t_out = threading.Thread(target=_pump, args=(r_out, orig_out), daemon=True)
    t_err = threading.Thread(target=_pump, args=(r_err, orig_err), daemon=True)
    t_out.start()
    t_err.start()
    _GUARD.update({"installed": True, "orig_out": orig_out, "orig_err": orig_err, "threads": [t_out, t_err]})
    atexit.register(_flush_fd_redactor)


def _flush_fd_redactor():
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    orig_out, orig_err = _GUARD.get("orig_out"), _GUARD.get("orig_err")
    if orig_out is None:
        return
    try:
        os.dup2(orig_out, 1)
        os.dup2(orig_err, 2)
    except Exception:
        pass
    for t in _GUARD.get("threads") or []:
        t.join(timeout=2)


def install_privacy_guards():
    install_fd_redactor()
    install_redacting_stdio()


@contextmanager
def capture_stdio():
    """抓住 Python 層 stdout／stderr。原生 fd 輸出仍由 install_fd_redactor 處理。"""
    out, err = io.StringIO(), io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        yield out, err
    finally:
        sys.stdout, sys.stderr = old_out, old_err
