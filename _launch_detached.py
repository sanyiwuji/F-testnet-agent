#!/usr/bin/env python3
"""Start a Python script detached from this console; print the new PID."""
import os
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

if len(sys.argv) < 3:
    print("usage: _launch_detached.py SCRIPT LOG [args...]", file=sys.stderr)
    raise SystemExit(2)

script = sys.argv[1]
log_path = sys.argv[2]
args = sys.argv[3:]
log = open(log_path, "a", encoding="utf-8")
p = subprocess.Popen(
    [sys.executable, "-u", script, *args],
    stdout=log,
    stderr=subprocess.STDOUT,
    stdin=subprocess.DEVNULL,
    cwd=os.getcwd(),
    env=os.environ.copy(),
    creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
)
print(p.pid)
