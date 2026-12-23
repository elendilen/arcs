# ARCS

ARCS 研究宽条带 Clay 修复中的任务组织与调度。集中式路径提供 FIFO 基线、文件读写、Redis 网络传输、整体解码和独立校验。新增的 [HyperParaRC 单块修复多智能体路径](docs/HYPER_AGENTS.md)支持完整计算图上的离线搜索，也能共享对称模板并在单块修复过程中调整组间、组内和节点调度，目标是缩短从接到请求到写回确认的时间。首版采用规则驱动的智能体，未训练或调用模型。

集中式路径固定四个校验块，支持逐组验证 `8+4、12+4、16+4、20+4、24+4、28+4、32+4、36+4`。8+4 至 32+4 默认每块 8 MiB，36+4 默认每块 32 MiB。ARCS 基线实验统一用 32 MiB，实验 005 的 HyperParaRC 用 2 MiB，实验 007 和 008 默认用 8 MiB，实验 009 用 256 MiB，实验 010 统一用 16 KiB 子包，块长 256 MiB 至 4 GiB。目录沿用 NCBlob 的布局，编码在 `ec/`，依赖在 `lib/`，执行在 `core/`，任务和通信在 `task/`、`protocol/`。构建不依赖本机存放在 `reference/` 的参考工程副本。

## 构建

需要 CMake、C/C++20 编译器、Rust/Cargo、Boost 头文件、hiredis 开发包、OpenSSL 开发包，以及与已安装 `librados` 匹配的 Ceph 开发头文件。Rust 存储没有外部 crate，构建时从源码离线编译，不使用原工程的预编译包。

CMake 会在系统头文件路径和 `.deps/clay_limit_ceph/usr/include` 中查找 Ceph 头文件。若未找到，请在配置时添加 `-DARCS_CEPH_INCLUDE_DIR=/path/to/include`，指定包含 `rados/buffer.h` 的目录。

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure
```

本机联网验证需要 Redis。在 Ubuntu 上可运行以下脚本，下载软件包、校验 SHA-256 并解压到项目的 `.deps/redis/` 目录。脚本不会安装系统服务。

```bash
python3 script/bootstrap_redis.py
```

## 运行 HyperParaRC 单块调度的正确性检查

这条路径单独构建。需要实验 005 固定版本的 HyperParaRC 源码、本地 Redis 和实验 008 的计算依赖。请先看[依赖、架构图、搜索与固定策略回放](docs/HYPER_AGENTS.md)。下列命令只验证三套分工能否正确修复同一个块。

```bash
python3 -B script/build_hyper_agents.py -j 4
python3 -B script/run_hyper_agents.py verify --k 12 --lost 0 --block-mib 1 --work-dir build/runs/agents-check
```

上述离线搜索入口最高支持 32+4、每块 256 MiB。`--gbps 10` 按逻辑节点的收发方向分别限速，默认 `--gbps 0` 使用未限速的本机回环。执行 `build/hyper_agents/hyper_pacing_test` 可以校准两种条件下的传输速率。

## 运行分层多智能体调度

同一请求内按批次反馈，支持每块至多 4 GiB。默认每个逻辑节点的收、发方向各限 10 Gbps，计算子包 16 KiB。先看[结构和内存条件](docs/HYPER_AGENTS.md)。

```bash
python3 -B script/build_hyper_team.py -j 6
build/hyper_agents/hyper_team_test
python3 -B script/run_hyper_team.py --k 20 --block-mib 256 --packet-kib 16 --modes RG --work-dir build/runs/team-check
```

## 运行 FIFO 集中式修复

```bash
python3 script/run_local.py --k 8 --work-dir build/runs/quick8
python3 script/run_local.py --k 36 --timeout 1800 --work-dir build/runs/quick36
```

36+4 的 α=1,048,576，最小块为 32 MiB。该命令自动使用 4 GiB Worker 与 8 GiB 准备／协调器准入预算；32 MiB 的性能实验则各组统一使用 8 GiB。预算是估计门限，实际峰值另记。

输出目录必须是新目录，防止覆盖已有数据。脚本准备编码条带，启动独立的 Redis 与 Worker，将故障块移出 Worker 数据目录，然后运行协调器。修复完成后，脚本从恢复文件读取实际字节，与独立保留的原块逐字节及 SHA-256 比对，最后关闭自己启动的进程。配置、命令、日志、阶段记录和校验结果都保存在输出目录。

这些命令验证的是**本机多个逻辑节点通过真实 TCP/Redis 修复**。它们共享物理 CPU、网卡和磁盘，耗时不能直接解释为真实多机集群性能。36+4 保留了大量细粒度文件读取，验证可能需要数分钟；请求有明确超时，失败结果也会保存。

完整验收脚本覆盖八组参数各三个故障位置、同机多个块的并发修复，以及缺帮助块、超时和内存不足三个失败场景。可用下面的命令复查；输出目录同样必须是新目录：

```bash
python3 script/validate_system.py --work-dir build/validation/my_acceptance
```

## 仓库内容

`main` 保存系统代码、配置模板、测试、研究文档，以及实验 001 至 010 的方案、脚本、报告、图表和精简结果。构建产物、原始数据块、完整运行日志、本机配置和参考工程副本留在原开发环境。仅查看报告和图表无需下载原始数据。

历史报告中的归档路径保持原样。指向实验 001、002 的服务器环境记录、实验 005 的上游源码与控制器日志的链接仅在完整归档中可用。依赖逐节点日志的分析还需要原始记录。实验 005 使用 [HyperParaRC 的指定提交](https://github.com/ukulililixl/hyperpararc/tree/ab52bcbfba2448f7cefa9f184ebc83e8ee1c6d1c)，若需复现实验，应将该版本的源码放在 `experiments/005_hyperpararc/source/HyperParaRC/`。实验观测修改见 [observations.patch](experiments/005_hyperpararc/results/build/hyper/observations.patch)。

## 阅读入口

这里保留正式实验的全部报告和图表。实验 001 的 `results/pilot/` 是预试验，正式的 32 MiB 结果在 `results/block32_mib/`。

- [技术总览](docs/TECHNICAL.md)：main idea、当前状态和重要变更。
- [系统方案](docs/SYSTEM_PROPOSAL.md)：范围、修复流程、与 NCBlob 的关系及文件复用清单。
- [实现说明](docs/IMPLEMENTATION.md)：运行模块、数据格式、修复过程和关键代码入口。
- [100+4 研究报告](docs/RESEARCH_100_4.md)：宽条带、α 与编码约束的理论背景。
- [WiseCode 的修复原理与 ARCS 的研究机会](docs/WISECODE_COMPARISON.md)（[实验前的讨论稿 PDF](dist/ARCS-WiseCode.pdf)）用架构图和单块故障示例讲解修复过程，分析优劣及七个候选对比指标。
- [智能体调度的五种方案](docs/AGENT_DESIGN_PROPOSAL.md)（[PDF](dist/ARCS-Agent-Design.pdf)）对照五种调度决策，说明各自适用的模型、预期效果和主要风险。
- [实验 001 完整报告](experiments/001_baseline/report.md)（[PDF](experiments/001_baseline/report.pdf)）：每块统一 32 MiB，8+4 至 36+4 的总修复时间基线。
- [实验 002 完整报告](experiments/002_profile/report.md)（[PDF](experiments/002_profile/report.pdf)）：同一批修复的耗时分解与八组参数的堆叠条形图。
- [实验 003 完整报告](experiments/003_decode_profile/report.md)（[PDF](experiments/003_decode_profile/report.pdf)）：检查库内微解码、索引树和重复矩阵准备的开销。
- [实验 004 完整报告](experiments/004_parallel_scheduling/report.md)（[PDF](experiments/004_parallel_scheduling/report.pdf)）比较并行解码中的领取开销、分配策略和端到端收益。
- [实验 005 完整报告](experiments/005_hyperpararc/report.md)（[PDF](experiments/005_hyperpararc/report.pdf)）测量 HyperParaRC 在线分配子块计算的时间，附[调度占比图](experiments/005_hyperpararc/results/analysis/figures/scheduling_share.png)和[耗时分解图](experiments/005_hyperpararc/results/analysis/figures/repair_seconds.png)。
- [实验 006 完整报告](experiments/006_wisecode/report.md)（[PDF](experiments/006_wisecode/report.pdf)）比较 WiseCode 独立复现与 Clay 在 20+4、32+4 的存储开销、单块写回时间与整节点吞吐。
- [实验 007 完整报告](experiments/007_parallel_repair/report.md)（[PDF](experiments/007_parallel_repair/report.pdf)）比较 WiseCode 和 Clay + HyperParaRC 在线并行修复。含[单块与整节点对照](experiments/007_parallel_repair/results/analysis/figures/comparison.png)、[耗时分解](experiments/007_parallel_repair/results/analysis/figures/hyper_time.png)及[复现步骤](experiments/007_parallel_repair/PLAN.md)。
- [实验 008 完整报告](experiments/008_symmetry/report.md)（[PDF](experiments/008_symmetry/report.pdf)）在改进图访问的 HyperParaRC 全图基线上比较单对称、双对称、模板下发与 WiseCode。含[调度增长](experiments/008_symmetry/results/analysis/figures/02_growth.png)、[整节点修复](experiments/008_symmetry/results/analysis/figures/05_node.png)和[复现步骤](experiments/008_symmetry/PLAN.md)。
- [实验 009 单块修复与多智能体调度](experiments/009_agent_repair/ANALYSIS.md)（[PDF](experiments/009_agent_repair/report.pdf)）实测 20+4 至 32+4 的 256 MiB 单块修复。含[每方向 10 Gbps 与不限速对照](experiments/009_agent_repair/results/analysis/figures/latency.png)、[请求分解](experiments/009_agent_repair/results/analysis/figures/breakdown.png)和[逐节点分层时间](experiments/009_agent_repair/results/analysis/nodes.csv)。
- [实验 010 分层多智能体与单块内反馈](experiments/010_hierarchical/ANALYSIS.md)（[PDF](experiments/010_hierarchical/report.pdf)）比较完整图、静态模板、就绪执行和动态改派。包含[逐阶段对照](experiments/010_hierarchical/results/analysis/figures/latency.png)、[各批任务峰值](experiments/010_hierarchical/results/analysis/figures/pressure.png)及[独立复测方案](experiments/010_hierarchical/GUARD.md)。

工作代码的来源和补丁见 `source_manifest.json`。完整运行 `script/check_sources.py` 需要原开发环境的参考归档。新实验统一放在 `experiments/<编号>/`。

每份完整报告包含目的、设计、结果与结论，PDF 已嵌入中文字体和所有实验图片，下载单个 PDF 即可阅读。原方案与详细分析仍保留在各目录的 `PLAN.md`、`ANALYSIS.md`。修改 `report.md` 后，可运行以下命令重新导出 PDF，不会重新运行实验：

```bash
python3 experiments/export_reports.py 001_baseline 002_profile 003_decode_profile
python3 experiments/004_parallel_scheduling/scripts/export_pdf.py
python3 experiments/005_hyperpararc/scripts/export_pdf.py
# 实验 006 从经核对的 ANALYSIS.md 生成报告和 PDF
python3 experiments/006_wisecode/scripts/report.py
# 实验 007 可直接用公开的逐轮数据重画图表并导出报告
python3 experiments/007_parallel_repair/scripts/analyze.py
python3 experiments/007_parallel_repair/scripts/report.py
# 实验 008 从公开结果重画六张图，导出报告并核对口径
python3 experiments/008_symmetry/scripts/figures.py
python3 experiments/008_symmetry/scripts/report.py
python3 experiments/008_symmetry/scripts/verify_results.py
```

导出依赖可安装在项目本地 `.deps/reporting/`，详见 [导出脚本](experiments/export_reports.py)。前三份报告的摘要见 `experiments/report_exports.json`，实验 004 至 008 的摘要见各自的 `results/report_export.json`。
