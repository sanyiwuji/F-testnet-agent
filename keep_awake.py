#!/usr/bin/env python3
"""Keep Windows from idle-sleeping while loop_runner is alive (analog of macOS caffeinate -i -w PID)."""
import ctypes
import sys
import time

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
k32 = ctypes.windll.kernel32


def alive(pid: int) -> bool:
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if h:
        k32.CloseHandle(h)
        return True
    return False


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: keep_awake.py PID", file=sys.stderr)
        return 2
    pid = int(sys.argv[1])
    while alive(pid):
        k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        time.sleep(30)
    k32.SetThreadExecutionState(ES_CONTINUOUS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
