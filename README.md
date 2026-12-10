# telemetry_windows — 流式稀疏遥测窗口汇总

逐行读取稀疏遥测记录,按源划分时间窗口,窗口凑齐即输出摘要;支持运行中采样周期变更、缺失统计、迟到记录与坏行容错。纯标准库,Python 3.7+。

## 用法

```sh
python telemetry_windows.py [--window 60] [--period 10] [输入文件 ...]
# 无文件参数(或 '-')时读标准输入:
type sample.txt | python telemetry_windows.py
```

- `--window W`:窗口长度(时间单位与输入时刻一致),默认 60
- `--period P`:各源初始采样周期,默认 10

## 输入格式(每行一条,空白分隔)

```
<源名> <时刻> <数值>                 数据记录
<源名> PERIOD <时刻> <新采样周期>    采样周期变更声明
# 注释 / 空行                        忽略
```

## 语义

- 每源独立维护滚动窗口(长度 W,初始按 epoch 对齐)。**应有样本数 = 窗口实际时长 / 当时采样周期**(四舍五入);实际不足时 `missing` 标出缺失个数。
- 窗口在以下时机结算输出:新记录越过窗口终点(被跨过的空窗口也输出,样本数 0)、周期变更、输入结束。
- **周期变更**在声明时刻 T 生效:包含 T 的未满窗口按**旧周期**折算结算,输出带 `flags:["period-change"]` 和旧 `version`;之后窗口从 T 重新锚定,按新周期算应有数,`version` +1。
- **迟到**:时刻早于当前窗口起点的记录(含过期变更声明)只计入 `late`,不重开窗口、不计入任何窗口。
- **坏行**(字段数错、数值非法、周期非正、NaN/Inf):向 stderr 报 `BAD <输入名>:<行号> source=<源名>: <原因>`,计入该源 `bad_lines`,继续处理。
- **输入结束**:每个源的未满窗口按当前周期输出,带 `flags:["partial"]`。
- 逐行处理、不缓存记录,**任意切分输入与整块读结果一致**(`check_chunking.py` 验证)。

## 输出(stdout,JSON Lines)

窗口摘要:

```json
{"type":"window","source":"temp","start":0.0,"end":45.0,"count":4,
 "min":20.5,"max":21.5,"mean":20.95,"expected":5,"missing":1,
 "period":10.0,"version":1,"flags":["period-change"]}
```

结束汇总(每源一行 + `*TOTAL*` 总计):

```json
{"type":"summary","source":"temp","windows":3,"missing":6,"late":1,"bad_lines":1}
```

## 文件

- `telemetry_windows.py` — 工具本体
- `test_telemetry_windows.py` — 单元测试(`python test_telemetry_windows.py`)
- `check_chunking.py` — 切分一致性端到端验证
- `sample.txt` — 演示输入
