#!/usr/bin/env python3
"""流式 JSONL 结算筛选工具。

逐块读取 JSONL 事件流，每条事件形如 {"account": ..., "amount": ...}。
按 account 维护累计金额与记录条数；某账户累计金额达到阈值时，
立即向 stdout 输出一条结算记录 {"account", "amount", "count"}，
并将该账户的累计金额与条数清零。

关键语义：
- 输入可能尚未闭合：末尾不完整的行（半行）不计入累计、不触发结算，
  留在缓冲区内等待后续补齐。
- 输入结束（EOF）时若仍有半行，仅在 stderr 报截断，
  此前已输出的结算记录保持不变。
- 同一账户严格按记录出现顺序累计；不同账户互不影响。
- 任意字节切分下，结算时机与金额和整块读完全一致
  （按行边界处理，半行永远在补齐前不参与任何状态变更）。
"""

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation


def encode_amount(value):
    """把 Decimal 金额编码为 JSON 数值片段：整数去小数点，其余用定点表示。"""
    if value == value.to_integral_value():
        return str(value.quantize(Decimal(1)))
    return format(value, "f")


def warn_line(line_no, reason):
    sys.stderr.buffer.write(
        ("warning: line %d %s, skipped\n" % (line_no, reason)).encode("utf-8")
    )


def process_line(line_bytes, line_no, threshold, totals, counts, out):
    """处理一条已闭合的完整行（不含行尾换行符）。"""
    try:
        text = line_bytes.decode("utf-8")
    except UnicodeDecodeError:
        warn_line(line_no, "is not valid UTF-8")
        return
    try:
        event = json.loads(text, parse_float=Decimal, parse_int=Decimal)
    except json.JSONDecodeError:
        warn_line(line_no, "is not valid JSON")
        return
    if not isinstance(event, dict):
        warn_line(line_no, "is not a JSON object")
        return
    if "account" not in event or "amount" not in event:
        warn_line(line_no, "missing account/amount")
        return

    account = event["account"]
    if isinstance(account, bool) or not isinstance(account, (str, int, Decimal)):
        warn_line(line_no, "has unsupported account type")
        return

    amount = event["amount"]
    if isinstance(amount, bool) or not isinstance(amount, (int, Decimal)):
        warn_line(line_no, "has non-numeric amount")
        return

    key = str(account)
    totals[key] = totals.get(key, Decimal(0)) + amount
    counts[key] = counts.get(key, 0) + 1

    if totals[key] >= threshold:
        record = (
            '{"account": '
            + json.dumps(key, ensure_ascii=False)
            + ', "amount": '
            + encode_amount(totals[key])
            + ', "count": '
            + str(counts[key])
            + "}\n"
        )
        out.write(record.encode("utf-8"))
        out.flush()
        totals[key] = Decimal(0)
        counts[key] = 0


def run(threshold, stream, out, read_size=65536):
    """主循环：按字节块读取，按行边界处理，半行留待补齐。

    返回 EOF 时残留的未完成字节（b"" 表示无截断）。
    """
    totals = {}
    counts = {}
    carry = b""
    line_no = 0
    first_line = True

    while True:
        chunk = stream.read(read_size)
        if not chunk:
            break
        data = carry + chunk
        carry = b""

        # 按换行符切分；最后一段没有换行符结尾，是尚未闭合的半行。
        parts = data.split(b"\n")
        carry = parts.pop()

        for raw in parts:
            if first_line and raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
            first_line = False
            if raw.endswith(b"\r"):
                raw = raw[:-1]
            line_no += 1
            if not raw:
                continue  # 空行（含连续换行产生的空行）忽略
            process_line(raw, line_no, threshold, totals, counts, out)

    # EOF：最后一段若有内容，就是没有换行符收尾的未完成行。
    leftover = carry
    if leftover and first_line and leftover.startswith(b"\xef\xbb\xbf"):
        leftover = leftover[3:]
    if leftover.endswith(b"\r"):
        leftover = leftover[:-1]
    if leftover:
        sys.stderr.buffer.write(
            ("warning: truncated input: %d byte(s) of an unfinished line "
             "were not processed\n" % len(carry)).encode("utf-8")
        )
        sys.stderr.buffer.flush()
    return carry


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="流式 JSONL 结算筛选：按账户累计金额，达到阈值即结算清零。"
    )
    parser.add_argument("threshold", help="结算阈值（十进制数，累计 >= 阈值时结算）")
    parser.add_argument(
        "file",
        nargs="?",
        default=None,
        help="JSONL 输入文件；省略则从标准输入读取",
    )
    parser.add_argument(
        "--read-size",
        type=int,
        default=65536,
        help="每次读取的最大字节数（默认 65536），用于模拟任意切分",
    )
    args = parser.parse_args(argv)

    try:
        threshold = Decimal(args.threshold)
    except InvalidOperation:
        sys.stderr.buffer.write(
            ("error: invalid threshold %r\n" % args.threshold).encode("utf-8")
        )
        return 2

    if args.file:
        stream = open(args.file, "rb")
        close = True
    else:
        stream = sys.stdin.buffer
        close = False

    try:
        run(threshold, stream, sys.stdout.buffer, args.read_size)
    finally:
        if close:
            stream.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
