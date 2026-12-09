"""演示：流分两次到达，半行先不结算，补齐后与整块读取结果一致。"""
import io
import sys
from decimal import Decimal
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settle

THRESHOLD = Decimal("100")

# 第一次到达：一条完整行 + 一条被切断的半行（无换行符）
part1 = b'{"account": "alice", "amount": 60}\n{"account": "alice", "amount": 4'
# 第二次到达：半行的剩余部分，带换行闭合
part2 = b'0}\n'


class TwoStageStream:
    def __init__(self, parts, read_size):
        self._parts = parts
        self._i = 0
        self._pos = 0
        self._read_size = read_size

    def read(self, size=-1):
        if self._i >= len(self._parts):
            return b""
        buf = self._parts[self._i]
        nxt = min(self._pos + self._read_size, len(buf))
        piece = buf[self._pos:nxt]
        self._pos = nxt
        if self._pos >= len(buf):
            self._i += 1
            self._pos = 0
        return piece


out = io.BytesIO()
err = io.BytesIO()
old = sys.stderr
sys.stderr = type("E", (), {"buffer": err})()
try:
    leftover = settle.run(THRESHOLD, TwoStageStream([part1, part2], 2), out, 2)
finally:
    sys.stderr = old

print("stdout:", out.getvalue().decode().strip())
print("stderr:", repr(err.getvalue().decode()))
print("leftover:", leftover)

# 对照：同一份数据整块读取
whole = part1 + part2
out2 = io.BytesIO()
settle.run(THRESHOLD, io.BytesIO(whole), out2, 65536)
print("whole-block:", out2.getvalue().decode().strip())
assert out.getvalue() == out2.getvalue(), "流式结果与整块读取不一致"
print("OK: 任意切分与整块读取完全一致")
