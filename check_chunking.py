#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端验证:任意切分输入与整块读输出一致。"""
import subprocess
import sys

def run(args, stdin=None):
    p = subprocess.run([sys.executable, "telemetry_windows.py"] + args,
                       input=stdin, capture_output=True, text=True, encoding="utf-8")
    return p.stdout, p.stderr

lines = open("sample.txt", encoding="utf-8").read().splitlines(keepends=True)
whole_out, whole_err = run(["sample.txt"])

ok = True
# 多种切分:单条一块、按 3/5 行一块、两段切
for size in (1, 3, 5, len(lines) // 2):
    chunks = ["".join(lines[i:i + size]) for i in range(0, len(lines), size)]
    files = []
    for i, c in enumerate(chunks):
        name = "_chunk_%d.txt" % i
        open(name, "w", encoding="utf-8").write(c)
        files.append(name)
    out, err = run(files)
    same = (out == whole_out)
    ok &= same
    print("chunk size %2d (%d files): %s" % (size, len(files), "IDENTICAL" if same else "DIFFERENT"))

# 标准输入
out, _ = run(["-"], stdin=open("sample.txt", encoding="utf-8").read())
same = (out == whole_out)
ok &= same
print("stdin pipe:            %s" % ("IDENTICAL" if same else "DIFFERENT"))

import glob, os
for f in glob.glob("_chunk_*.txt"):
    os.remove(f)
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
