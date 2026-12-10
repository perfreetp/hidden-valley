#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""telemetry_windows.py — 流式稀疏遥测窗口汇总工具

输入格式(每行一条,空白分隔):
    <源名> <时刻> <数值>                 数据记录
    <源名> PERIOD <时刻> <新采样周期>    采样周期变更声明
    # 注释行 / 空行                      忽略

语义:
  * 每个源独立维护滚动窗口,窗长固定为 --window W(默认 60),初始按 epoch 对齐。
  * 窗口内应有样本数 = 窗口实际时长 / 当时采样周期(四舍五入)。
  * 窗口"凑齐"的判定:出现超出窗口终点的新记录、周期变更声明、或输入结束。
    被跨过的空窗口也会输出,样本数 0,缺失数 = 应有数。
  * 周期变更在声明时刻 T 生效:
      - 终点 <= T 的窗口正常结算;
      - 包含 T 的未满窗口按旧周期结算(应有数按旧周期、实际时长 [ws,T) 折算),
        输出带 flags=["period-change"] 与旧周期版本号;
      - 之后窗口从 T 重新锚定,按新周期计算应有数,周期版本号 +1。
  * 时刻早于当前窗口起点的记录(含变更声明)为迟到:只计入迟到数,不重开窗口。
  * 坏行(字段数错、数值非法、周期非正、NaN/Inf)报源名与行号到 stderr,继续处理。
  * 输入结束时,每个源的未满窗口按当前周期输出,flags=["partial"](未满)。
  * 逐行处理、不缓存记录,任意切分输入与整块读结果一致。

输出(stdout,JSON Lines):
  窗口: {"type":"window","source","start","end","count","min","max","mean",
         "expected","missing","period","version"[,"flags"]}
  汇总: {"type":"summary","source","windows","missing","late","bad_lines"}
        每个源一行,最后一行 source="*TOTAL*" 为总计。
坏行报告(stderr): BAD <输入名>:<行号> source=<源名>: <原因>
"""

import argparse
import json
import math
import sys


def r6(x):
    """输出浮点统一保留 6 位小数,避免浮点噪声;内部状态保持全精度。"""
    return round(x, 6)


class SourceState:
    __slots__ = (
        "period", "version", "ws", "we",
        "count", "mn", "mx", "total",
        "windows", "missing", "late", "bad",
    )

    def __init__(self, period):
        self.period = period      # 当前采样周期
        self.version = 1          # 周期版本号,每次变更 +1
        self.ws = None            # 当前窗口起点(None = 尚无有效事件)
        self.we = None            # 当前窗口终点
        self.count = 0
        self.mn = None
        self.mx = None
        self.total = 0.0
        self.windows = 0          # 已输出窗口数
        self.missing = 0          # 缺失样本总数
        self.late = 0             # 迟到记录数
        self.bad = 0              # 坏行数

    def reset_window(self):
        self.count = 0
        self.mn = None
        self.mx = None
        self.total = 0.0


class Aggregator:
    def __init__(self, window_len, init_period, out, err):
        if window_len <= 0:
            raise ValueError("窗口长度必须为正")
        if init_period <= 0:
            raise ValueError("初始采样周期必须为正")
        self.W = window_len
        self.P0 = init_period
        self.out = out
        self.err = err
        self.states = {}

    # ---- 内部 ----

    def _state(self, src):
        st = self.states.get(src)
        if st is None:
            st = self.states[src] = SourceState(self.P0)
        return st

    def _emit_window(self, src, st, end, flags):
        duration = end - st.ws
        expected = int(duration / st.period + 0.5)   # 应有数按当时周期折算
        missing = max(0, expected - st.count)
        rec = {
            "type": "window",
            "source": src,
            "start": r6(st.ws),
            "end": r6(end),
            "count": st.count,
            "min": r6(st.mn) if st.count else None,
            "max": r6(st.mx) if st.count else None,
            "mean": r6(st.total / st.count) if st.count else None,
            "expected": expected,
            "missing": missing,
            "period": r6(st.period),
            "version": st.version,
        }
        if flags:
            rec["flags"] = flags
        self.out.write(json.dumps(rec, ensure_ascii=False) + "\n")
        st.windows += 1
        st.missing += missing

    def _ensure_window(self, st, ts):
        if st.ws is None:
            st.ws = math.floor(ts / self.W) * self.W
            st.we = st.ws + self.W

    def _close_upto(self, src, st, ts):
        """关闭所有终点 <= ts 的窗口(含被跨过的空窗口)。"""
        while st.we <= ts:
            self._emit_window(src, st, st.we, [])
            st.ws = st.we
            st.we = st.ws + self.W
            st.reset_window()

    # ---- 事件 ----

    def add_data(self, src, ts, val):
        st = self._state(src)
        self._ensure_window(st, ts)
        if ts < st.ws:                 # 旧时刻记录:只计迟到,不重开窗口
            st.late += 1
            return
        self._close_upto(src, st, ts)
        st.count += 1
        st.total += val
        st.mn = val if st.mn is None or val < st.mn else st.mn
        st.mx = val if st.mx is None or val > st.mx else st.mx

    def add_period_change(self, src, ts, new_period):
        st = self._state(src)
        self._ensure_window(st, ts)
        if ts < st.ws:                 # 过期的变更声明,按迟到处理
            st.late += 1
            return
        self._close_upto(src, st, ts)
        if ts > st.ws:
            # 未满窗口按旧周期结算,标明周期版本
            self._emit_window(src, st, ts, ["period-change"])
            st.ws = ts
            st.we = st.ws + self.W
            st.reset_window()
        st.period = new_period
        st.version += 1

    def bad(self, src, label, lineno, reason):
        st = self._state(src)
        st.bad += 1
        self.err.write("BAD %s:%d source=%s: %s\n" % (label, lineno, src, reason))

    def finish(self):
        """输入结束:各源未满窗口按当前周期输出并标 partial,然后汇总。"""
        tot_windows = tot_missing = tot_late = tot_bad = 0
        for src in sorted(self.states):
            st = self.states[src]
            if st.ws is not None:
                self._emit_window(src, st, st.we, ["partial"])
            rec = {
                "type": "summary",
                "source": src,
                "windows": st.windows,
                "missing": st.missing,
                "late": st.late,
                "bad_lines": st.bad,
            }
            self.out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            tot_windows += st.windows
            tot_missing += st.missing
            tot_late += st.late
            tot_bad += st.bad
        self.out.write(json.dumps({
            "type": "summary",
            "source": "*TOTAL*",
            "windows": tot_windows,
            "missing": tot_missing,
            "late": tot_late,
            "bad_lines": tot_bad,
        }, ensure_ascii=False) + "\n")


def _num(text, what):
    try:
        v = float(text)
    except ValueError:
        raise ValueError("非法%s %r" % (what, text))
    if not math.isfinite(v):
        raise ValueError("%s不是有限数 %r" % (what, text))
    return v


def process(agg, lines, label="<stdin>"):
    """逐行处理输入流;只依赖当前行与内部状态,与输入如何切分无关。"""
    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        src = parts[0]
        try:
            if len(parts) == 3:
                ts = _num(parts[1], "时刻")
                val = _num(parts[2], "数值")
                agg.add_data(src, ts, val)
            elif len(parts) == 4 and parts[1].upper() == "PERIOD":
                ts = _num(parts[2], "时刻")
                new_period = _num(parts[3], "采样周期")
                if new_period <= 0:
                    raise ValueError("采样周期必须为正")
                agg.add_period_change(src, ts, new_period)
            else:
                raise ValueError("无法识别的记录格式(应为 3 字段数据行或 PERIOD 声明)")
        except ValueError as e:
            agg.bad(src, label, lineno, str(e))


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="流式稀疏遥测窗口汇总:按源划分时间窗口,输出窗口摘要与缺失/迟到/坏行统计。")
    ap.add_argument("files", nargs="*",
                    help="输入文件,可多个(默认读标准输入;'-' 也表示标准输入)")
    ap.add_argument("--window", type=float, default=60.0,
                    help="窗口长度,默认 60")
    ap.add_argument("--period", type=float, default=10.0,
                    help="初始采样周期,默认 10")
    args = ap.parse_args(argv)

    try:
        agg = Aggregator(args.window, args.period, sys.stdout, sys.stderr)
    except ValueError as e:
        ap.error(str(e))

    try:
        sys.stdout.reconfigure(line_buffering=True)   # 流式输出,随算随出
    except Exception:
        pass

    if not args.files:
        process(agg, sys.stdin, "<stdin>")
    else:
        for path in args.files:
            if path == "-":
                process(agg, sys.stdin, "<stdin>")
            else:
                with open(path, "r", encoding="utf-8") as f:
                    process(agg, f, path)
    agg.finish()
    return 0


if __name__ == "__main__":
    sys.exit(main())
