# 实验 007　WiseCode 和 Clay 都并行修复时，谁更快？

比较单块等待时间和整节点恢复吞吐。区分在线生成分工和实际搬运、计算、写回的时间，判断 ARCS 还有多少调度优化空间。

| 项目 | 约定 |
|---|---|
| 数据 | 沿用实验 006 的 20+4、32+4，8 MiB/块，同一批数据，分别生成校验。两种编码各有两个备用节点 |
| 单块 | 丢第 0 块或第 k−4 块。WiseCode 分别测部分并行 PPR 和流水线 RP。Clay 运行 HyperParaRC 在线分工 |
| 整节点 | 节点 0 丢 8 个不同条带，共 64 MiB。WiseCode 用带权 RepairBoost，条带内直接修复。Clay 用 HyperParaRC 联合分工与重新分工。两侧每批两条带 |
| 计时 | 本机 TCP 回环，预读健康文件，三轮交替。请求到达后建图、分工和组织传输，直到最后一个目标同步写回。记录端到端时间、在线准备时间及实际执行区间，重叠只算一次。单列中位数和范围 |
| 校验 | 不把故障块交给修复端。核对每个助手读取量、每个节点实发实收、输出逐字节和 SHA-256。用 20+4 对照上游逐顶点分工，保留失败记录 |

WiseCode 按[论文第 6.2 节](https://www.usenix.org/system/files/osdi26-cai.pdf#page=11)独立复现。[HyperParaRC](https://github.com/ukulililixl/hyperpararc/tree/ab52bcbfba2448f7cefa9f184ebc83e8ee1c6d1c) 只改实验副本的容量和图访问路径，保留分工和重调规则。按研究目标对单块也在线求解。没有预存分工，没有部署智能体。结果适用于本机共同执行层，不能当作两套原版集群的成绩。

## 实际修复路径

```text
收到修复请求
├─ WiseCode 单块   选择兄弟块中转，普通助手均分给中转和目标
│                   ├─ PPR  各自算出完整的部分结果，再分轮合并
│                   └─ RP   每算出 32 KiB 就沿链转发，下游边收边算
├─ WiseCode 整节点 两条带一批，带权 RepairBoost 每轮匹配发送方和接收方
│                   └─ 两个备用节点各收一个条带的输入，在本地直接解码
└─ Clay            HyperParaRC 生成依赖图，在线分工、重调并检查是否回退
                    └─ 各助手按依赖层交换子块并计算，备用节点拼回完整块
所有路径           目标写回 8 MiB，fdatasync 完成，最后一个工作线程返回
```

- WiseCode 来自实验 006 的编码和系数。每个兄弟块读 8 MiB，每个普通助手读 2 MiB。单块时 20+4 有一个中转，32+4 有两个，中转和目标各分到 11 个普通助手。利用线性把逆矩阵乘入各助手列，局部结果异或即为原块。[PPR](https://engineering.purdue.edu/dcsl/publications/papers/2016/final_erasurecodedrepair_eurosys16_cameraready.pdf) 在当前规模只需一或两轮整块合并。[RP](https://www.usenix.org/conference/atc17/technical-sessions/presentation/li-runhui) 每片含同一行四个输出各 8 KiB。普通助手先发送本组输入，流水线发生在中转和目标之间。
- 整节点参考 [WiseCode 第 7.3 节](https://www.usenix.org/system/files/osdi26-cai.pdf#page=12) 采用条带内直接修复。按 [RepairBoost 第 3.3 节](https://www.usenix.org/system/files/atc21-lin.pdf#page=8) 逐轮做最大匹配。用 2 MiB 为单位实现权重，兄弟块占四份，其他块一份。每轮同一节点至多发送一份、接收一份。权重离散方式和同分顺序属于本实验的实现选择。
- Clay 直接调用 HyperParaRC 的 Encode、Decode、BalanceSolution 批次与重调逻辑。两个参数的 α 分别是 4,096 和 262,144。实验副本将矩阵容量扩至 36，避开第 32,767 号子块和接收端的编号冲突，跳过快速幂最后一次无用平方。无短化时去掉恒等映射，紧凑存储图和目标位集，保留拓扑顺序、候选顺序及原始比较函数。不同请求都重新建图，同一节点请求内 8 个条带共享刚建好的依赖结构，每条带重新定分工。单块也执行在线分工和调整，区别于[论文](https://www.cse.cuhk.edu.hk/~pclee/www/pubs/tos25hyperpararc.pdf)的离线单块方案。
- 同一进程中每个逻辑节点有独立工作线程和数据缓冲，计划元数据共享，全部跨节点修复载荷走预建的 TCP 回环连接。两边均按连续区间读取并合并网络消息。数据预热、套接字创建、编码和最终核验不计时。执行包含线程启动、读取、TCP 通信、计算和写回。下一批规划可与上一批执行重叠，图中重叠区间计给执行。未模拟独立主机带宽、控制消息序列化、Redis 或 gRPC。不能用实验 006 和本轮的差值推算单一策略加速比。

## 复现

在 ARCS 根目录操作。按 [README](../../README.md) 准备实验 005 的指定源码和实验 006 的 WiseCode 两组输入。需要 Linux、G++ 17 标准支持、Jerasure、GF-Complete、ISA-L、hiredis 以及本机 TCP 权限。源码原始摘要、实验副本摘要和适配脚本见[来源清单](source/source_manifest.json)。

```bash
D=experiments/007_parallel_repair
python3 "$D/scripts/build.py"
python3 "$D/scripts/prepare.py"
python3 "$D/scripts/verify.py"
python3 "$D/scripts/run.py"
python3 "$D/scripts/audit.py"
python3 "$D/scripts/analyze.py"
python3 "$D/scripts/report.py"
```

只重画本轮图表可使用仓库里的精简数据，从 analyze.py 开始。每轮新进程，新建只含健康块的输入目录。单次超时上限 1,800 秒，运行目录在 results/runs/ 下，失败不自动替换。
