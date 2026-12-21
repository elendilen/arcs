# ARCS

ARCS 研究宽条带 Clay 修复中的任务组织与调度。当前阶段先搭建真实文件读写、Redis 网络传输、整体解码与独立校验的修复系统，提供 FIFO 基线和通用策略接口；暂不训练或调用模型。

编码参数固定四个校验块，支持逐组验证 `8+4、12+4、16+4、20+4、24+4、28+4、32+4、36+4`。8+4 至 32+4 默认每块 8 MiB，36+4 默认每块 32 MiB。ARCS 基线实验统一用 32 MiB，独立的 HyperParaRC 实验用 2 MiB。目录沿用 NCBlob 的布局，编码在 `ec/`，依赖在 `lib/`，执行在 `core/`，任务和通信在 `task/`、`protocol/`。构建不依赖本机存放在 `reference/` 的参考工程副本。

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

## 运行完整修复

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

## 代码与版本范围

仓库包含 ARCS 系统源码、随源码构建的依赖、配置示例、运行脚本和测试。运行生成的数据、个人配置、原参考工程、研究资料和实验记录保留在本地。原开发环境的研究资料入口为 `README.local.md`。

`source_manifest.json` 记录了源文件的来源及摘要。完整的 `script/check_sources.py` 来源核对需要原开发环境的参考归档，常规构建和测试可独立完成。
