#!/usr/bin/env python3
"""settle.py 的测试。

参考实现按"整块读完全部闭合行"的语义直接算出期望结算序列，
再用各种字节切分大小（1 字节、多字节、大块）驱动 settle.run，
断言任意切分下结算时机、金额、条数与参考实现完全一致。
"""

import io
import json
import os
import subprocess
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settle


def line(account, amount_literal):
    """生成一条 JSONL 行（含换行），amount_literal 是数值字面量字符串。"""
    return ('{"account": %s, "amount": %s}\n'
            % (json.dumps(account, ensure_ascii=False), amount_literal)).encode("utf-8")


class ChunkedStream:
    """把固定字节数组按指定块大小吐出，模拟任意字节切分的输入流。"""

    def __init__(self, data, chunk_size):
        self._data = data
        self._chunk = chunk_size
        self._pos = 0

    def read(self, size=-1):
        if size is None or size < 0:
            size = self._chunk
        size = min(size, self._chunk)
        part = self._data[self._pos:self._pos + size]
        self._pos += len(part)
        return part


def reference(data, threshold):
    """整块读取的参考实现：只处理以换行闭合的完整行。

    返回结算记录列表（amount 为 Decimal），体现"整块读完全一致"的基准语义。
    """
    threshold = Decimal(str(threshold))
    totals, counts = {}, {}
    out = []
    # splitlines 风格：只取被 \n 闭合的行；末尾无换行的残余即半行，天然排除。
    closed = data.split(b"\n")
    closed.pop()  # 最后一段是 EOF 残余（可能为空或半行），不参与
    for raw in closed:
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        if not raw:
            continue
        event = json.loads(raw.decode("utf-8"), parse_float=Decimal,
                           parse_int=Decimal)
        key = str(event["account"])
        totals[key] = totals.get(key, Decimal(0)) + event["amount"]
        counts[key] = counts.get(key, 0) + 1
        if totals[key] >= threshold:
            out.append({"account": key,
                        "amount": totals[key],
                        "count": counts[key]})
            totals[key] = Decimal(0)
            counts[key] = 0
    return out


def run_chunked(data, threshold, chunk_size):
    """以给定切分大小跑 settle.run，返回 (解析后的结算列表, stderr 文本)。"""
    stream = ChunkedStream(data, chunk_size)
    buf = io.BytesIO()
    old_err = sys.stderr
    sys.stderr = type("E", (), {"buffer": io.BytesIO()})()
    try:
        leftover = settle.run(Decimal(str(threshold)), stream, buf, chunk_size)
        err = sys.stderr.buffer.getvalue().decode("utf-8")
    finally:
        sys.stderr = old_err
    records = [json.loads(r, parse_float=Decimal)
               for r in buf.getvalue().decode("utf-8").splitlines()]
    return records, err, leftover


CHUNK_SIZES = [1, 2, 3, 5, 7, 13, 16, 64, 4096]


def assert_equiv(test, data, threshold):
    """所有切分大小（含整块）下结果与参考实现一致。"""
    expected = reference(data, threshold)
    for cs in CHUNK_SIZES:
        records, err, leftover = run_chunked(data, threshold, cs)
        test.assertEqual(
            records, expected,
            msg="chunk_size=%d 下结果与参考实现不一致" % cs)
        # 以换行正常结束的输入不应有截断告警
        test.assertEqual(
            err, "", msg="chunk_size=%d 意外出现 stderr: %s" % (cs, err))
        test.assertEqual(leftover, b"")


class SettleTests(unittest.TestCase):

    def test_basic_threshold_and_reset(self):
        # 单账户：累计达阈值结算并清零，之后重新累计
        data = b"".join([
            line("a", "4"),
            line("a", "6"),   # 累计 10 -> 结算 count=2，清零
            line("a", "3"),
            line("a", "7"),   # 累计 10 -> 再次结算 count=2
            line("a", "1"),   # 未达阈值，EOF 时无输出
        ])
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 1)
        self.assertEqual(records, [
            {"account": "a", "amount": Decimal("10"), "count": 2},
            {"account": "a", "amount": Decimal("10"), "count": 2},
        ])

    def test_single_record_exceeds_threshold(self):
        data = line("a", "999")
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 1)
        self.assertEqual(records,
                         [{"account": "a", "amount": Decimal("999"), "count": 1}])

    def test_exact_threshold_boundary(self):
        # 刚好等于阈值即结算（>= 语义）
        data = line("a", "5") + line("a", "5")
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 1)
        self.assertEqual(records[0]["amount"], Decimal("10"))
        self.assertEqual(records[0]["count"], 2)

    def test_multiple_accounts_independent(self):
        # 不同账户交错出现，互不影响；各自按出现顺序累计
        data = b"".join([
            line("a", "7"),
            line("b", "2"),
            line("a", "3"),   # a 达 10 结算
            line("b", "8"),   # b 达 10 结算
            line("c", "10"),  # c 单笔即结算
            line("a", "10"),  # a 重新累计即结算
        ])
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 1)
        self.assertEqual(records, [
            {"account": "a", "amount": Decimal("10"), "count": 2},
            {"account": "b", "amount": Decimal("10"), "count": 2},
            {"account": "c", "amount": Decimal("10"), "count": 1},
            {"account": "a", "amount": Decimal("10"), "count": 1},
        ])

    def test_decimal_precision(self):
        # 0.1+0.2 必须精确等于 0.3，不能出现二进制浮点误差
        data = line("a", "0.1") + line("a", "0.2")
        assert_equiv(self, data, "0.3")
        records, _, _ = run_chunked(data, "0.3", 1)
        self.assertEqual(records[0]["amount"], Decimal("0.3"))
        # 输出文本必须是规整的 0.3 而不是 0.30000000000000004
        buf = io.BytesIO()
        settle.run(Decimal("0.3"), ChunkedStream(data, 2), buf, 2)
        self.assertIn(b'"amount": 0.3', buf.getvalue())

    def test_negative_amounts(self):
        data = b"".join([
            line("a", "15"),   # 达阈值结算
            line("a", "-4"),
            line("a", "14"),   # -4+14=10 结算
        ])
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 1)
        self.assertEqual(records, [
            {"account": "a", "amount": Decimal("15"), "count": 1},
            {"account": "a", "amount": Decimal("10"), "count": 2},
        ])

    def test_crlf_and_blank_lines(self):
        data = (b'{"account": "a", "amount": 4}\r\n'
                b'\r\n'
                b'\n'
                b'{"account": "a", "amount": 6}\r\n')
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 1)
        self.assertEqual(records,
                         [{"account": "a", "amount": Decimal("10"), "count": 2}])

    def test_half_line_excluded_until_completed(self):
        # 完整行 + 半行：半行不得计入累计，也不得触发结算
        complete = line("a", "8")
        half = b'{"account": "a", "amount": 5}'  # 无换行，未闭合
        records, err, leftover = run_chunked(complete + half, 10, 4096)
        self.assertEqual(records, [])          # 8 未达阈值，半行被排除
        self.assertIn("truncated", err)        # EOF 报截断
        self.assertEqual(leftover, half)       # 半行原样保留

        # 半行后续补齐（带换行）：整块语义下应被正常计入
        completed = complete + half + b"\n"
        assert_equiv(self, completed, 10)
        records, _, _ = run_chunked(completed, 10, 1)
        self.assertEqual(records,
                         [{"account": "a", "amount": Decimal("13"), "count": 2}])

    def test_truncation_keeps_prior_settlements(self):
        # 已有结算输出，EOF 残留半行：结算保留，仅 stderr 告警
        data = line("a", "10") + b'{"account": "a", "amount": 99'
        records, err, leftover = run_chunked(data, 10, 3)
        self.assertEqual(records,
                         [{"account": "a", "amount": Decimal("10"), "count": 1}])
        self.assertIn("truncated", err)
        self.assertTrue(leftover)

    def test_multibyte_split_across_chunks(self):
        # 多字节 UTF-8 账户名被切在字节中间，必须等行补齐后解码成功
        data = line("账户α", "4") + line("账户α", "6")
        assert_equiv(self, data, 10)
        records, err, _ = run_chunked(data, 10, 1)
        self.assertEqual(err, "")
        self.assertEqual(records,
                         [{"account": "账户α", "amount": Decimal("10"), "count": 2}])

    def test_half_line_split_across_many_chunks(self):
        # 一条行被拆成多次到达，每次都没有换行，期间不得产生任何状态变更
        full = line("a", "10")
        pieces = [full[i:i + 1] for i in range(len(full) - 1)]  # 去掉末尾 \n
        partial = b"".join(pieces)
        records, err, leftover = run_chunked(partial, 10, 1)
        self.assertEqual(records, [])
        self.assertIn("truncated", err)
        # 补齐最后一个换行字节后正常结算
        assert_equiv(self, full, 10)

    def test_malformed_lines_skipped_but_stream_continues(self):
        data = (line("a", "4")
                + b'{"account": "a", broken}\n'
                + line("a", "6")
                + b'not json at all\n')
        # 坏行被跳过，两条好行仍按顺序累计到 10
        records, err, _ = run_chunked(data, 10, 2)
        self.assertEqual(records,
                         [{"account": "a", "amount": Decimal("10"), "count": 2}])
        self.assertIn("not valid JSON", err)

    def test_many_accounts_ordering(self):
        # 大量账户交错，结算记录的全局顺序必须与出现顺序一致
        accounts = ["acc%02d" % i for i in range(12)]
        data = b"".join(line(acc, "3") for _ in range(4) for acc in accounts)
        # 每账户 4 条 * 3 = 12：在第 4 条（累计12）结算一次
        assert_equiv(self, data, 10)
        records, _, _ = run_chunked(data, 10, 3)
        # 每个账户恰好结算一次，顺序按账户在第 4 轮出现的先后
        self.assertEqual([r["account"] for r in records], accounts)
        self.assertTrue(all(r["count"] == 4 and r["amount"] == Decimal("12")
                            for r in records))

    def test_integer_amounts_rendered_without_dot(self):
        data = line("a", "10.0") + line("b", "10.5")
        buf = io.BytesIO()
        settle.run(Decimal("10"), ChunkedStream(data, 5), buf, 5)
        text = buf.getvalue().decode("utf-8")
        self.assertIn('"amount": 10', text)        # 10.0 渲染为 10
        self.assertIn('"amount": 10.5', text)


class SubprocessTests(unittest.TestCase):
    """端到端：真实子进程 + 管道 stdin，验证 CLI 行为。"""

    def _run(self, data, threshold, read_size=65536):
        proc = subprocess.Popen(
            [sys.executable, "-I", "settle.py", str(threshold),
             "--read-size", str(read_size)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
        out, err = proc.communicate(data, timeout=30)
        return proc.returncode, out, err

    def test_stdin_end_to_end_chunked(self):
        data = b"".join(line("a", "4") for _ in range(5))  # 4,8,12->结算;重置后4,8不结算
        for rs in (1, 7, 65536):
            rc, out, err = self._run(data, 10, rs)
            self.assertEqual(rc, 0)
            self.assertEqual(err, b"")
            records = [json.loads(r) for r in out.decode().splitlines()]
            self.assertEqual(records, [
                {"account": "a", "amount": 12, "count": 3},
            ])

    def test_stdin_truncation_warning_only_on_stderr(self):
        data = line("a", "10") + b'{"account": "a", "amount": 7'
        rc, out, err = self._run(data, 10, 2)
        self.assertEqual(rc, 0)
        self.assertEqual(out.decode().strip(),
                         '{"account": "a", "amount": 10, "count": 1}')
        self.assertIn("truncated", err.decode())

    def test_file_argument(self):
        import tempfile, os
        data = line("x", "10")
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            proc = subprocess.run(
                [sys.executable, "-I", "settle.py", "10", path],
                capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(
                json.loads(proc.stdout.decode()),
                {"account": "x", "amount": 10, "count": 1})
        finally:
            os.remove(path)

    def test_invalid_threshold(self):
        proc = subprocess.run(
            [sys.executable, "-I", "settle.py", "not-a-number"],
            input=b"", capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("invalid threshold", proc.stderr.decode())


if __name__ == "__main__":
    unittest.main(verbosity=2)
