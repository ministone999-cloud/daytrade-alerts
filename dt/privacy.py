"""公開儲存庫用的個資遮蔽：執行紀錄、Issue、例外訊息都先經過這裡。

Shioaji 登入成功時會回傳／可能印出 person_id、帳號、姓名；這些都不能出現在
GitHub Actions 公開紀錄或 Issue。
"""
from __future__ import annotations
import io, os, re, sys
from contextlib import contextmanager

_ID = re.compile(r"\b[A-Za-z][12]\d{8}\b")
_KV = re.compile(
    r"(?i)\b(person_id|account_id|broker_id|username|user_name|account|身分證字號|身分證|姓名)"
    r"\s*[=:：]\s*['\"]?[^,'\"\s\]\}]+"
)
_TOKEN = re.compile(r"(?i)(api[_-]?key|secret[_-]?key|sj_api_key|sj_secret_key|authorization|bearer)\s*[=:：]\s*['\"]?[^\s,'\"]+")
_ACC_REPR = re.compile(
    r"(StockAccount|FutureAccount|IntlAccount)\([^)]*\)"
)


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
            self._inner.write(redact(line) + "\n")
        return len(s)

    def flush(self):
        if self._buf:
            self._inner.write(redact(self._buf))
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


@contextmanager
def capture_stdio():
    """抓住套件直接寫到 stdout／stderr 的內容，離開後只回傳遮蔽後的文字。"""
    out, err = io.StringIO(), io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        yield out, err
    finally:
        sys.stdout, sys.stderr = old_out, old_err
