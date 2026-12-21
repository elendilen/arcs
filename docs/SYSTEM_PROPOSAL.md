# 新 ARCS 系统方案：支持至 36+4

更新日期：2026-12-11。状态：已实施，通过本机多逻辑节点 TCP 修复验收。实际模块、流程图和检查结果见 [实现说明](IMPLEMENTATION.md)。[Baseline](../experiments/001_baseline/ANALYSIS.md) 与 [profile](../experiments/002_profile/ANALYSIS.md) 已完成，共用 48 次、每块 32 MiB 的已校验修复；旧 8 MiB 的 42 次记录保留。

## 目标与已经确认的条件

直接以 `arcs/` 为项目根目录，主体目录沿用 NCBlob 的 `core/`、`task/`、`protocol/`、`ec/`、`lib/` 和 `common/`。编码代码保留在 `ec/`，Jerasure、GF-Complete 和 Rust 存储等依赖保留在 `lib/`。新增 `reference/`，将 NCBlob 和 reexp 作为参考代码归档到其中。参考 NCBlob 的实际文件读写和 Redis 网络通信，构建可校验、可观测、调度策略可替换的 Clay 修复系统。reexp 提供统计设计参考，不继承其阻塞收命令的等待方式。

当前需求固定 4 个校验块，最高 36 个数据块。采用已批准的最小快速幂补丁：指数归零后跳过无用平方，保留原有编码算法。**继续使用现有 Jerasure 和 GF-Complete，不修改它们的实现，也不接入 ISA-L。** 暂不更换 WiseCode，也不扩展 64 位长度链。

2026-12-09 完成至 32+4 的七组本机联网验收，摘要见 [原系统验收](../test/validation.json)；2026-12-11 新增 36+4 的三个故障位置验收，均通过，见 [扩展验收](../test/validation_36.json)。真实多机性能仍未测试。旧实验详细记录已按用户 2026-12-11 的要求删除，不影响工作代码和系统验收记录。

| 项目 | 首版方案 |
|---|---|
| 编码 | Clay，固定 `m=4`、`d=n−1` |
| 目标参数梯度 | `8+4、12+4、16+4、20+4、24+4、28+4、32+4、36+4`；逐组通过系统正确性检查后启用 |
| 块大小 | 36+4 至少 32 MiB；当前性能实验全部统一 32 MiB，旧 8 MiB 结果单独保留 |
| 最大配置 | 40 个块，39 个帮助块，α=1,048,576 |
| 最大配置读取要求 | 32 MiB 块下每帮助块提供 8 MiB，共 312 MiB；实际磁盘访问量另测 |
| 故障范围 | 每条带缺失一个块；支持单条带或多条带同时修复 |
| 第一版策略 | FIFO 与固定并发，保留通用智能体接口 |

不默认支持所有 `k≤36` 的组合。非四整倍数参数涉及补齐结构，后续按需要另验。以上是系统能力范围，具体性能实验矩阵另行审核。

## ARCS 与 NCBlob、reexp 的关系

**ARCS 复用 NCBlob 的编码和实际执行机制，改造任务与通信边界，建立面向修复实验的轻量控制层。** NCBlob 原工程同时处理 Blob 数据组织、编码写入、元数据管理、数据读取和故障修复；ARCS 首版只保留研究需要的“准备条带、修复缺失块、记录过程、比较调度策略”这条路径。

修复的基本做法相同：协调器下发命令，帮助节点读取 Clay 指定的部分数据，通过 Redis 传给修复节点，修复节点收齐后整体解码并写回。这里的 Redis 既传命令，也承载帮助数据，并非只用来发控制消息。ARCS 首版沿用这一做法，不重新设计 Clay 数学算法，也不把每个子分片变成独立网络任务。

| 对比项 | NCBlob 现有代码 | ARCS 首版方案 |
|---|---|---|
| 系统范围 | Blob 构建、读取、修复和多种编码共用一套工程 | 聚焦 Clay 修复，其他应用分支不编入 |
| 数据位置管理 | 完整元数据与 PG（放置组，用来决定块放在哪些节点） | 静态清单，明确每个块的位置、大小和校验摘要 |
| 修复执行 | 帮助节点打包；修复节点逐个取数、收齐后解码 | 保留这一执行顺序，加入任务关联、失败处理与阶段记录 |
| 编码参数 | Clay 库有通用参数逻辑，但外围 α 查询写死了少数组合 | 保留编码库，修正外围查询，逐组验证至 36+4 |
| 调度入口 | 批量修复流程内控制线程池及等待队列，没有通用策略接口 | 独立策略接口，先实现 FIFO（先来先服务）与固定并发 |
| 完成含义 | 写入后回传简单 ACK（完成通知），文件层未显式同步 | 恢复文件同步后，返回带请求编号的成功或失败结果 |
| 实验观测 | 原有日志；reexp 增加部分资源统计 | 统一记录端到端时间、各阶段事件和进程资源 |

reexp 是在这份 NCBlob 主体上增加实验配置和统计的版本，许多核心文件相同。**以 NCBlob 作为统一代码来源，reexp 主要提供统计参考，不把两套同名模块混合拼接。** reexp 中等待异步任务完成的部分会阻塞收命令流程，首版不继承这一变化。

这些适配会影响运行行为，因此新系统的结果应标为“ARCS 的 NCBlob 派生实现”，不能直接作为原版 NCBlob 的性能。比较策略时使用同一套 ARCS 执行层，只更换策略，避免把协议、写回同步等变化算成智能体收益。

## 修复流程与调度位置

```mermaid
flowchart TD
    M["数据清单与修复请求"] --> CHECK["参数／预算预检：支持至 36+4，最大配置每块至少 32 MiB"]
    CHECK --> S["协调器：选择修复请求和在途数量"]
    P["策略接口：首版 FIFO，后续接智能体"] -.-> S
    S --> C["Clay 查询合法帮助子片，生成修复命令"]
    C --> H["帮助节点：真实读取并打包"]
    C --> T["修复节点：领取恢复命令"]
    H --> R["帮助节点的 Redis 数据队列"]
    R -->|"经真实网络拉取"| T
    T --> D["输入收齐后，执行一次整体 Clay 解码"]
    D --> W["写入恢复文件并同步"]
    W --> E["返回带任务编号的成功或失败结果"]
    E --> S
    E --> V["独立校验恢复文件，汇总阶段记录"]
```

协调器根据清单查找健康块的位置，按 Clay 要求派发命令。帮助节点读取所需子片，修复节点从各帮助节点取数，装配后整体解码，写入独立恢复文件并完成文件同步。故障原块只保留作事后校验，不进入修复输入。

首版保留 NCBlob 的帮助节点聚合与整体解码语义，固定并记录读取组织方式，先形成可对照基线。α 不会被直接展开为同样数量的网络命令或模型调用。同条带“部分输入到齐就开始中间解码”不属于首版能力。

**首版调度接口面向完整修复请求，控制跨条带顺序和并发。** 它不能据此声称已经调度 Clay 内部子分片计算。观察实验如果表明读取或发送批次值得调度，再单独设计批次级动作。接口不限定强化学习、小模型或大模型；当前不训练、不调用模型，后续接入也不能阻塞网络收发和完成事件处理。

## 项目结构与复用范围

```text
arcs/
├── AGENTS.md               协作与实验规范
├── README.md               构建、运行与阅读入口
├── CMakeLists.txt          项目构建入口
├── source_manifest.json    复用代码来源与补丁记录
├── coordinator.cc          协调器启动入口
├── data_worker.cc          Worker 启动入口
├── reference/
│   ├── NCBlob/             原始参考，归档后不修改
│   └── reexp/tbr/          实验参考，归档后不修改
├── core/
│   ├── coord_core.cc/.hh    轻量协调器：请求、清单、派发与完成处理
│   ├── worker_core.cc/.hh   读取、取数、解码和写回
│   └── store_core.hpp      本地文件存储接口
├── task/                   集中式 Clay 修复任务生成
├── protocol/               修复命令、Redis 通信和结果消息
├── ec/                     编码核心及外围调用适配
│   ├── clay/               Clay 实现与已验证补丁
│   ├── jerasure/           Jerasure 编码适配
│   └── include/            编码接口与头文件
├── lib/
│   ├── ec/jerasure/        Jerasure 底层库，保持原样
│   ├── ec/gf-complete/     有限域运算库，保持原样
│   ├── rust_part/          精简后的本地文件存储及语言桥接
│   ├── thread_pool/        线程池依赖
│   └── json/               JSON 与 MessagePack 编解码依赖
├── common/                 必要数据类型与共享缓冲
├── scheduler/              FIFO、并发控制和通用智能体接口
├── metrics/                事件、阶段时间和资源记录
├── configs/                节点配置、数据清单与修复请求
├── script/                 数据生成、启动、校验与结果汇总
├── test/                   编码、通信与完整修复检查
├── docs/                   现有研究报告、方案及后续实现说明
├── experiments/            各实验的 PLAN、ANALYSIS、数据与结果
│   ├── 001_baseline/       初始方案：原始记录、总修复时间和分析
│   ├── 002_profile/        复用 baseline 数据：阶段分解与堆叠条形图
│   └── migration_001_split.json 旧目录与当前文件的摘要及路径映射
├── .deps/                  项目本地依赖，不纳入源码版本管理
└── build/                  构建产物，不纳入源码版本管理
```

`reference/` 保存完整参考，不作为 ARCS 的工作源码目录。实际工作代码放在根目录的 `core/`、`task/`、`protocol/`、`ec/` 等目录，依赖放在 `lib/`；只接收需要的文件，不依赖编译整个参考工程。根目录不再设置统一的 `src/`、`third_party/` 或单独的 Rust 存储目录。

这套布局尽量保留来源文件的位置和名称，便于对照 NCBlob 阅读；`scheduler/` 和 `metrics/` 是 ARCS 新增的模块。目录相似不代表照搬整个系统，下面的文件复用范围和修复流程保持不变。

### 哪些文件直接复用

下表来源路径均相对已归档的 `reference/NCBlob/`，目标路径相对项目根目录。**直接复用指复制后保持源码内容不变，只在外部构建规则中配置路径和依赖。** 编码核心及外围适配均放在 `ec/`，底层依赖放在 `lib/`，尽量保留来源的相对路径。

| 来源文件或目录 | 放置位置 | 保留内容 |
|---|---|---|
| `lib/ec/jerasure/`、`lib/ec/gf-complete/` | 同名相对目录 | 底层运算源码、头文件及许可证；不修改算法 |
| `ec/jerasure/erasure_code_jerasure.cc`、`ec/jerasure/erasure_code_jerasure.hh`、`ec/jerasure/erasure_code_jerasure_factory.cc` | `ec/jerasure/` | Clay 使用的 Jerasure 适配和工厂 |
| `ec/clay/erasure_code_clay.hh`、`ec/clay/erasure_code_clay_factory.cc` | `ec/clay/` | Clay 类型定义和创建入口 |
| `ec/erasure_code.cc`、`ec/include/erasure_code.hh`、`ec/include/erasure_code_intf.hpp`、`ec/include/erasure_code_factory.hpp` | 同名相对路径 | 编码基类、缓冲处理和统一接口；未使用的工厂声明可以保留，不因此引入其实现 |
| `ec/str_util.cc`、`ec/str_util.hh`、`ec/include/exception.hpp` | 同名相对路径 | 编码所需解析及断言辅助 |
| `lib/thread_pool/include/BS_thread_pool.hpp` | 同名相对路径 | 线程池实现；线程数量由 ARCS 配置 |
| `common/shared_vec.hpp`、`common/span.hpp` | `common/` | 共享字节缓冲和字节视图；仅在实际调用处纳入 |

编码核心仍依赖 Ceph 的 `rados/buffer.h` 等头文件和 `librados`。这部分依赖保留并固定版本，不因为只使用 Clay 就删除。Jerasure 作为 Clay 的内部组件保留，不代表首版要提供独立 RS 实验。

### 哪些文件修改后复用

这里的修改都作用于 ARCS 的工作副本，`reference/` 中的原文件保持不变。不会把整份 Worker、任务或通信文件标成“原样复用”。

| 来源文件 | 复用到哪里 | 保留什么、为什么需要改 |
|---|---|---|
| `ec/clay/erasure_code_clay.cc` | `ec/clay/` | 仅应用已批准的快速幂补丁，跳过指数归零后的无用平方；其余 Clay 编解码、耦合变换和帮助子片选择保持原样 |
| `ec/ec_intf.cc`、`ec/include/ec_intf.hh` | 同名相对路径 | 提取 Clay 调用，裁掉 RS/NSYS 应用分支及完整元数据依赖；用真实 Clay 实例查询 α 和实际块大小，替换只支持少数组合的硬编码查询，增加参数预检 |
| `task/BlockTasks.cc`、`task/Tasks.hh` | `task/` | 提取集中式 Clay 任务生成，保留“按帮助节点打包命令”；改用静态清单、请求编号及节点端点，去掉其他编码和旧管线分支 |
| `protocol/BlockCommand.hh`、`protocol/BlockCommand.cc` | `protocol/` | 保留修复命令的字段组织和 MessagePack 序列化方式；补充运行/请求编号、节点端点、明确的块标识和恢复目标，协议会随之更新 |
| `core/worker_core.hh`、`core/worker_core.cc` | `core/` | 提取 `BlockWorker` 的读取、取数、计算和写回过程，保留异步收命令；裁掉无关分支，增加阶段记录、固定线程数、失败回传和任务隔离 |
| `protocol/comm.hh` | `protocol/` | 保留 hiredis 与 Redis 队列通路；端口和连接配置外置，使命名空间实际生效，加入有限超时，并用可关联请求的结果消息替代简单 ACK |
| `core/store_core.hpp` | `core/` | 保留 `LocalStore` 的范围读写入口，去掉缓存存储分支；增加文件同步接口，调整块标识映射，避免同条带多个块放在同一目录时互相覆盖 |
| `lib/rust_part/src/store_impl/local_filesystem.rs`、`lib/rust_part/src/ffi/local_file_system.rs` | 同名相对路径 | 保留真实文件读取和写入、C++/Rust 桥接；补充恢复文件同步。首版保持逐范围读取组织，不顺便做批量读取优化 |
| `lib/rust_part/` 中的模块声明、桥接与 Cargo 构建文件 | `lib/rust_part/` | 仅保留本地文件读写，薄 C ABI 替代多后端 cxx 桥接；从源码离线构建，无外部 crate，不沿用旧预编译包 |
| `common/channel.hpp` 的内部任务交接思路 | `core/worker_core.cc` | 用固定的读取池与修复池执行完整任务，直接替代原忙等通道；避免阶段间等待导致线程池耗尽，不再复制旧通道文件 |

几个关键修改有明确代码依据：α 的外围查询（本机归档 `reference/NCBlob/ec/ec_intf.cc`）写死了少数组合；Worker（本机归档 `reference/NCBlob/core/worker_core.cc`）的存储键只使用条带编号；本地文件写入（本机归档 `reference/NCBlob/lib/rust_part/src/store_impl/local_filesystem.rs`）只有 `write_all`，没有显式文件同步。这些是参数支持、正确性和完成语义所需的适配，不是提前加入新的调度优化。

### 哪些只参考，以及哪些需要新增

| 参考来源 | ARCS 的处理方式 |
|---|---|
| `coordinator.cc`、`core/coord_core.cc`、`core/coord_core.hh`、`core/coord_prof.cc`、`core/coord_prof.hh` | 保留根目录 `coordinator.cc` 和 `core/coord_core.cc`、`core/coord_core.hh` 的组织，参考派发与完成处理建设轻量协调器；不搬入原控制器的 Blob、PG、元数据库和 trace 功能 |
| `data_worker.cc` | 在根目录保留同名启动入口，参考原进程启动方式，使用 ARCS 配置 |
| `meta/meta.hpp` | 参考必要编号和块描述，在 `common/` 定义最小数据结构；不带入完整元数据对象 |
| `reexp/tbr/common/stat.hpp` | 参考资源统计思路，在 `metrics/` 实现结构化记录；进程 CPU 不解释为单请求 CPU，`ru_maxrss` 明确表示峰值内存 |
| NCBlob 的根 `CMakeLists.txt`、`ec/CMakeLists.txt`、`lib/ec/CMakeLists.txt` 及 Rust 构建规则 | 参考必要依赖和链接方式，新建 ARCS 构建入口，只构建选定源码，不要求先编译整个参考工程 |

协调器不能直接启用原来的 `repair_chunk()`：它当前在入口抛出不可达异常，后续还有重复消费完成通知和永久等待的问题。可参考的批量路径是 `repair_failure_domain()`，但其中的固定等待队列和简单 ACK 也需要由 ARCS 的请求管理替代。

ARCS 需要新增的内容是：静态数据清单、修复请求与结果类型、通用策略接口、FIFO 与并发/内存准入、阶段事件记录，以及数据生成、启动、故障注入和独立校验工具。请求和清单处理归 `core/`，公共类型归 `common/`，策略归 `scheduler/`，观测归 `metrics/`，通用工具归 `script/`，检查归 `test/`。各实验自己的方案、脚本、原始结果和分析仍放在对应 `experiments/<实验编号>/` 中。这些内容围绕已有执行层建设，不要求重写底层编码库。

### 哪些不纳入首版运行工程

| 来源文件或目录 | 不纳入的原因 |
|---|---|
| `ec/Lonse/` | NSYS 编码分支，与首版 Clay 修复无关 |
| `task/Tasks.cc`、`protocol/Command.hh`、`protocol/Command.cc`、`clay-config/` | 旧管线任务和命令路径；首版使用集中式块命令，不加载旧 `.bin` 计划 |
| `task/task_util.cc`、`task/task_util.hh` | 随机选择帮助块的辅助逻辑；当前 Clay 固定 `d=n−1` 不使用它 |
| `meta/meta_core.hpp`、`meta/meta_store.hpp`、`meta/ceph_hash.hpp`、`meta/serde.hpp` | 完整元数据库和 PG 放置系统由静态清单替代 |
| `trace/` | trace 回放与 Blob 合并不是本轮修复系统的目标 |
| `core/store_core.hpp` 中的缓存分支，Rust 的缓存、SQLite、mmap、Azure trace 模块 | 首版仅使用真实本地文件存储，不同时引入其他后端 |
| `client.cc`、旧测试、原工程 `script/` 内的机器专用脚本、机器专用 TOML 配置及旧构建产物 | 不作为可直接运行入口；ARCS 的 `script/` 和 `test/` 按新配置和验收要求建立，旧预编译 Rust 包不使用 |

不纳入指不复制到运行源码、不进入 ARCS 构建；完整原文件仍归档在 `reference/`。因此“裁掉无关内容”不会删除参考工程里的历史实现。

### 来源与目录迁移

`source_manifest.json` 记录来源路径、原始摘要、工作副本摘要及补丁。编码库的唯一计划修改是已验证的 Clay 快速幂补丁；其他库级调整如确有必要，先说明依据，再另行审核。

目录迁移已完成，参考工程的 7,858 个文件摘要与迁移前一致，记录在 `reference/migration_manifest.json`。旧实验 006 的目录和详细记录已按用户要求删除；根目录 `reference/`、现系统源码及 `build/validation/` 的系统验收记录保留。后续实验统一放在 `experiments/`，当前拆分为实验 001 baseline 和实验 002 profile：前者保存原始数据和总时间，后者复用同批数据分解耗时，两者都有 PLAN 和 ANALYSIS。旧记录内的路径不改写，由 `experiments/migration_001_split.json` 支持复查。

## 联网、资源与观测约定

先用本机多个工作进程、真实 TCP/Redis 验证通信和正确性，再在实际多机拓扑上做性能实验。两种环境使用同一套接口，但结果明确区分。

每个逻辑节点有独立编号、端点、数据目录和消息命名空间；块标识包含运行、条带和块编号，避免多个块放在同一物理机时覆盖。达到 36+4 不强制要求 40 台物理机，但逻辑节点数、物理机数及共享网卡和磁盘必须记录。首版注入单块缺失，不将同机多进程验证解释为整机故障容错。

固定每个 worker 的线程数，至少两个：读取线程池使用 `worker_threads−1` 个线程，修复线程池使用一个线程，收命令主循环独立运行，避免修复等待占满线程后无法处理本节点帮助读取。设置在途修复数和内存准入，避免每个逻辑 worker 默认创建全机数量的线程。任务结果必须能关联请求并报告失败；网络等待设置期限，首版失败明确终止和记录，不做复杂自动重试。

记录计划生成、策略选择、命令处理、排队、读取、数据传输、解码、写回和同步事件。修复总时间由协调器统一计量，节点阶段使用本地时钟；并行阶段与跨节点时间不能直接相加。Redis 操作成本、进程 CPU 与模型推理成本分别标识。

## 第一阶段交付与验收

第一阶段完成“生成并分布数据 → 指定块不可用 → 联网取回健康子片 → 整体修复 → 写回同步 → 独立校验”的完整闭环，以及可替换策略接口和阶段记录。

验收要求：

- 目标梯度逐组验证数据块和校验块修复，最高覆盖 36+4；不读取故障原块、不意外回退整块下载。
- 单请求及受控并发的多条带修复均正确，结果与输入按任务编号对应。
- 传输确实经过节点间通信，恢复文件逐字节与 SHA-256 校验正确；完成通知在写回同步后发送。
- 错误、超时及资源拒绝有明确记录；原库参考不变，补丁和构建来源可复查。
- 技术文档、代码阅读入口和实际流程图同步更新；未运行的新实验明确标注，既有实验记录不改写。

本阶段不承诺智能体收益。联网闭环之后，实验 001 已获准完成；新的性能实验、智能体动作和训练方案另行审核。
