"""模糊测试：随机事件流 × 随机字节切分，结果必须恒等于整块读取的参考实现。"""
import io
import json
import os
import random
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settle
from test_settle import reference, ChunkedStream, run_chunked


def random_amount(rng):
    choice = rng.randrange(4)
    if choice == 0:
        return str(rng.randrange(-20, 21))            # 整数
    if choice == 1:
        return "%d.%d" % (rng.randrange(-20, 21), rng.randrange(0, 100))  # 小数
    if choice == 2:
        return str(rng.choice([0, 1, -1, 5, 10, 100, -100]))
    return "%d.0" % rng.randrange(0, 15)              # 带 .0 的整值


def main():
    rng = random.Random(20261209)
    trials = 400
    for t in range(trials):
        n = rng.randrange(0, 60)
        accounts = ["acc%d" % i for i in range(rng.randrange(1, 6))]
        lines = []
        for _ in range(n):
            acc = rng.choice(accounts)
            lines.append(
                ('{"account": %s, "amount": %s}\n'
                 % (json.dumps(acc), random_amount(rng))).encode("utf-8"))
        # 随机插入空行和 CRLF
        data = b"".join(
            line.replace(b"\n", b"\r\n") if rng.random() < 0.2 else line
            for line in lines)
        if rng.random() < 0.3 and data:
            data = data + b"\n"  # 额外空行
        threshold = rng.choice([1, 5, 10, 25, 100, "0.5", "7.5", "-3"])

        # 1) 完整闭合输入：任意切分 == 参考实现
        expected = reference(data, threshold)
        for cs in (1, 2, rng.randrange(1, 20), 64, 4096):
            records, err, leftover = run_chunked(data, threshold, cs)
            assert records == expected, (t, cs, "mismatch")
            assert err == "" and leftover == b"", (t, cs, "unexpected stderr")

        # 2) 截掉末尾若干字节制造半行：半行绝不影响此前结算，
        #    且补回后与整块读取一致
        if data:
            cut = rng.randrange(1, min(len(data), 30) + 1)
            truncated = data[:-cut]
            rec_t, err_t, left_t = run_chunked(truncated, threshold,
                                               rng.randrange(1, 12))
            assert rec_t == reference(truncated, threshold), (t, "trunc mismatch")
            if left_t:
                assert "truncated" in err_t, (t, "missing truncation warning")
            # 补回后完全一致
            rec_full, err_f, _ = run_chunked(data, threshold,
                                             rng.randrange(1, 12))
            assert rec_full == expected, (t, "repaired mismatch")
            assert err_f == "", (t, "repaired has stderr")

    print("fuzz OK: %d trials, all chunk sizes match whole-block reference"
          % trials)


if __name__ == "__main__":
    main()
