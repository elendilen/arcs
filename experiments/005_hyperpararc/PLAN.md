# 实验 005　HyperParaRC 在线并行修复

**问题**　单块故障发生后，现场决定子块由哪个节点计算，占端到端修复时间的多少？条带变宽时，这一步会不会成为瓶颈？

复测 [HyperParaRC](https://github.com/ukulililixl/hyperpararc/tree/ab52bcbfba2448f7cefa9f184ebc83e8ee1c6d1c) 默认 `balance` 的 `PARALLEL_TUNING` 路径。每次重新建图、分工、组装命令、跨进程传输和计算，最后在备用节点写回。只测在线分工，不读预计算方案，也不重放任务。

| Clay 参数 | α | 每块大小 | 故障块编号（从 0 开始） | 每位置次数 |
|---|---:|---:|---|---:|
| 8+4 | 64 | 2 MiB | 0、4 | 3 |
| 12+4 | 256 | 2 MiB | 0、8 | 3 |
| 16+4 | 1,024 | 2 MiB | 0、12 | 3 |
| 20+4 | 4,096 | 2 MiB | 0、16 | 3 |
| 24+4 | 16,384 | 2 MiB | 0、20 | 1 次探索 |

同一条带每次只丢一块。选两个数据块位置，对比读取区间较少与较多的情况。沿用此前 HyperParaRC 实验的 2 MiB 块，重新编码。每轮清空运行环境，预读健康块，各节点使用独立进程和 Redis，通过本机 TCP 回环通信。每个试次绑 8 个物理核，多个试次使用不同核组。单试次进程 RSS 总计上限 4 GiB，20+4 限 3,600 秒，其余 1,200 秒。

从控制器接到请求计到备用节点写回并同步完成。**调度占比**按初次分工及后续调整函数实际耗时除以总时间。另列建图等准备、分工周边处理、命令组装、派发与执行。执行可以和派发重叠，不累加各节点耗时。图中标明总时间和占比。若分工本身超过一半，足以说明这条路径上它是主要瓶颈。

每轮检查原块未进入输入、健康块实际读取量、修复结果与原块逐字节一致、时间线完整。保留失败或超时日志，未完成的样本只报告进度和下界。结论限于本机运行的这一实现和参数。

## 复核和复现

原仓库的 [ParaCoordinator.cc](source/HyperParaRC/src/ParaCoordinator.cc#L30) 选择 `PARALLEL_TUNING`。[BalanceSolution.cc](source/HyperParaRC/src/sol/BalanceSolution.cc#L61) 在选择模式前会先打开 XML。运行目录中名为 `offline` 的文件夹只有不含分工的 XML 表头。实际命令为 `ParaCoordinator balance <故障节点编号> standby`，从首次分工开始现场求解。每次均核对模式值及轨迹。准备阶段的图探针仅校验 Clay 所需输入，输出统计量，不把图或分工交给修复进程。

- [源码快照](source/HyperParaRC) 保持原样。[构建脚本](scripts/build_hyper.py) 只改实验副本，差异见 [observations.patch](results/build/hyper/observations.patch)。适配独立 Redis 端口、添加时间戳、文件同步和一致性检查。构建复用了历史实验中的诊断入口，运行器清除外部实验环境变量，强制在线模式。
- [数据与参数](results/run/protocol.json) 记录编码和规模。输入为固定种子的随机数据，用 HyperParaRC 自带的 Clay 编码生成。每轮真实在线重建依赖图。每个节点的收、发、计算线程组大小各为 1，批大小为 1，单次仅 1 条带。不同试次并行运行，分配的核不重叠，仍共享内存和文件系统。
- [运行原始记录](results/run/matrix) 按轮次及故障位置存放。`case.json` 是参数，`result.json` 是结果。`controller/stages.bin` 存控制器时间戳，`node-*/trace.bin` 存子块读、算、发、收和写回事件。[字段定义](scripts/trace.hh)统一使用本机单调时钟。首次分工取 21 到 22，调整时逐对累加 23 到 24。时间分母为 1 到 7。派发耗时 4 到 5 仅供参考，已包含在派发与执行中。
- [分析脚本](scripts/analyze.py) 复查每个输入文件摘要、逐块读取偏移、收发配对、参与计算的节点和输出字节。各阶段时间取组内算术平均，调度占比用调度时间总和除以修复时间总和，另给出单次占比范围。图的数值取自 [groups.csv](results/analysis/groups.csv)，逐次数据见 [trials.csv](results/analysis/trials.csv)。

在当前实验目录重新做分析与导出，无需启动网络服务。

```bash
python3 scripts/test_analyze.py
python3 scripts/analyze.py
python3 scripts/figures.py
python3 scripts/export_pdf.py
```

如需重新测量，在项目的 `experiments/` 内用新目录复制本实验的 `scripts/` 与 `source/`，保留原始记录。需要与本机兼容的 CMake、C++、hiredis、ISA-L、Jerasure、GF-Complete 和项目本地 Redis。运行器按本机双路拓扑分核，换机器时须先核对 CPU 编号。下列命令从新实验目录执行。

```bash
python3 scripts/build_hyper.py
python3 scripts/prepare.py
python3 scripts/run.py --suite smoke
python3 scripts/run.py --suite matrix
```
