#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""telemetry_windows 的单元测试:python test_telemetry_windows.py"""

import io
import json
import unittest

import telemetry_windows as tw


def run(lines, W=60.0, P=10.0):
    """跑一遍,返回 (窗口记录列表, 汇总记录列表, stderr 文本)。"""
    out, err = io.StringIO(), io.StringIO()
    agg = tw.Aggregator(W, P, out, err)
    tw.process(agg, lines, "test")
    agg.finish()
    recs = [json.loads(l) for l in out.getvalue().splitlines()]
    wins = [r for r in recs if r["type"] == "window"]
    sums = [r for r in recs if r["type"] == "summary"]
    return wins, sums, err.getvalue()


class TestWindows(unittest.TestCase):
    def test_full_window_stats(self):
        wins, sums, _ = run(["a 0 1", "a 5 2", "a 10 3", "a 61 4"])
        w = wins[0]
        self.assertEqual((w["start"], w["end"]), (0, 60))
        self.assertEqual(w["count"], 3)
        self.assertEqual((w["min"], w["max"], w["mean"]), (1, 3, 2))
        self.assertEqual(w["expected"], 6)          # 60/10
        self.assertEqual(w["missing"], 3)
        self.assertNotIn("flags", w)
        # 结尾未满窗口
        self.assertEqual(wins[-1]["flags"], ["partial"])
        self.assertEqual(wins[-1]["count"], 1)

    def test_empty_window_emitted_with_missing(self):
        wins, _, _ = run(["a 0 1", "a 130 2"])      # 跨过 [60,120)
        w = wins[1]
        self.assertEqual((w["start"], w["end"]), (60, 120))
        self.assertEqual(w["count"], 0)
        self.assertIsNone(w["min"])
        self.assertEqual(w["missing"], 6)

    def test_late_record_not_reopening(self):
        wins, sums, _ = run(["a 0 1", "a 61 2", "a 30 9", "a 10 8"])
        self.assertEqual(len(wins), 2)              # [0,60) + 结尾 partial
        self.assertEqual(wins[0]["count"], 1)       # 旧时刻未计入
        sa = [s for s in sums if s["source"] == "a"][0]
        self.assertEqual(sa["late"], 2)

    def test_period_change_settles_old_version(self):
        wins, sums, _ = run([
            "a 0 1", "a 10 2",
            "a PERIOD 25 20",
            "a 30 3", "a 86 4",
        ])
        w0 = wins[0]                                # 未满窗口按旧周期结算
        self.assertEqual((w0["start"], w0["end"]), (0, 25))
        self.assertEqual(w0["expected"], 3)         # int(25/10 + 0.5)
        self.assertEqual(w0["count"], 2)
        self.assertEqual(w0["missing"], 1)
        self.assertEqual(w0["version"], 1)
        self.assertEqual(w0["flags"], ["period-change"])
        w1 = wins[1]                                # 新周期窗口,从 25 重新锚定
        self.assertEqual((w1["start"], w1["end"]), (25, 85))
        self.assertEqual(w1["expected"], 3)         # 60/20
        self.assertEqual(w1["version"], 2)
        self.assertEqual(w1["count"], 1)            # t=30
        self.assertEqual(w1["missing"], 2)

    def test_period_change_at_boundary_no_settle(self):
        wins, _, _ = run(["a 0 1", "a PERIOD 60 5", "a 61 2"])
        self.assertEqual(wins[0]["end"], 60)
        self.assertNotIn("flags", wins[0])          # 恰在边界,正常结算
        self.assertEqual(wins[1]["version"], 2)
        self.assertEqual(wins[1]["expected"], 12)   # 60/5

    def test_stale_period_change_is_late(self):
        _, sums, _ = run(["a 0 1", "a 61 2", "a PERIOD 30 5"])
        sa = [s for s in sums if s["source"] == "a"][0]
        self.assertEqual(sa["late"], 1)

    def test_bad_lines_reported_and_skipped(self):
        wins, sums, err = run([
            "a 0 1",
            "a xx 2",           # 非法时刻
            "a 1",              # 字段数错
            "a PERIOD 10 -5",   # 周期非正
            "a nan 3",          # 非有限数
            "a 10 2",
        ])
        self.assertEqual(err.count("BAD"), 4)
        self.assertIn("source=a", err)
        self.assertIn(":2", err)                    # 行号
        sa = [s for s in sums if s["source"] == "a"][0]
        self.assertEqual(sa["bad_lines"], 4)
        self.assertEqual(wins[0]["count"], 2)       # 坏行不影响后续

    def test_eof_partial_marked(self):
        wins, _, _ = run(["a 0 1", "a 5 2"])
        w = wins[-1]
        self.assertEqual(w["flags"], ["partial"])
        self.assertEqual(w["count"], 2)
        self.assertEqual(w["missing"], 4)

    def test_summary_totals(self):
        _, sums, _ = run([
            "a 0 1", "a 61 2", "a 30 9",
            "b 0 5", "b bad line extra",
        ])
        total = [s for s in sums if s["source"] == "*TOTAL*"][0]
        sa = [s for s in sums if s["source"] == "a"][0]
        sb = [s for s in sums if s["source"] == "b"][0]
        self.assertEqual(total["windows"], sa["windows"] + sb["windows"])
        self.assertEqual(total["missing"], sa["missing"] + sb["missing"])
        self.assertEqual(total["late"], 1)
        self.assertEqual(total["bad_lines"], 1)

    def test_chunking_invariance(self):
        """任意切分与整块读一致:逐行处理,前缀输入的完整窗口是全体输入的前缀。"""
        lines = [
            "a 0 1", "b 3 9", "a 10 2", "a PERIOD 25 20",
            "b 70 8", "a 30 3", "a 86 4", "b 130 7", "a 30 5",
        ]
        full_wins, _, _ = run(lines)
        full_complete = [w for w in full_wins if "partial" not in w.get("flags", [])]
        for k in range(len(lines) + 1):
            wins_k, _, _ = run(lines[:k])
            complete_k = [w for w in wins_k if "partial" not in w.get("flags", [])]
            self.assertEqual(complete_k, full_complete[:len(complete_k)],
                             "前 %d 行的完整窗口与整块读不一致" % k)

    def test_multi_source_independent(self):
        wins, _, _ = run(["a 0 1", "b 0 100", "a 61 2", "b 61 200"])
        wa = [w for w in wins if w["source"] == "a"]
        wb = [w for w in wins if w["source"] == "b"]
        self.assertEqual(wa[0]["count"], 1)
        self.assertEqual(wb[0]["min"], 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
