"""workflow 用的最後一道過濾：python -m dt.logfilter

從 stdin 讀整段輸出，丟掉 Shioaji 原生列並遮蔽個資，寫到 stdout。
結束碼固定 0；呼叫端要用 PIPESTATUS 保留主程式結束碼。
"""
from __future__ import annotations
import sys
from .privacy import sanitize_line


def main() -> int:
    for line in sys.stdin:
        clean = sanitize_line(line)
        if clean:
            sys.stdout.write(clean + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
