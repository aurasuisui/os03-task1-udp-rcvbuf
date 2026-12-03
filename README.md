# ChenlongOS / `ax-net` 任务一交付仓库：让 IPv4 UDP 接收缓冲区（`SO_RCVBUF`）按套接字生效

本仓库归档 ChenlongOS（`MF-B/tgoskits` `ax-net`）**任务一：让 UDP 接收缓冲区按套接字生效**的全部三项交付物，包含公开可访问的源码提交链接、可离线应用的完整补丁、Linux 回环对照脚本、复现记录与实现说明。

- **上游基线**：[`MF-B/tgoskits@ee5248cdf`](https://github.com/MF-B/tgoskits/tree/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958) · [内存网卡参考用例 `router.rs#L2869`](https://github.com/MF-B/tgoskits/blob/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958/net/ax-net/src/router.rs#L2869)
- **依赖基线**：[`MF-B/smoltcp@d02258d`](https://github.com/MF-B/smoltcp/tree/d02258d63bfc2a13da22d2bc3a6bc0d8de19ffb0)

---

## 1. 三项交付物索引

| 编号 | 交付项 | 在线链接与仓内文件 |
|---|---|---|
| **1** | **代码和回归测试**<br>（含可复现依赖版本） | • **`tgoskits` 源码提交**：[`aurasuisui/tgoskits@15f6dd057`](https://github.com/aurasuisui/tgoskits/commit/15f6dd057a6489455dfbb6fc21244e35053eff4a)（分支 [`task1-udp-rcvbuf`](https://github.com/aurasuisui/tgoskits/tree/task1-udp-rcvbuf) · [基线对比 diff](https://github.com/aurasuisui/tgoskits/compare/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958...task1-udp-rcvbuf)）<br>• **`smoltcp` 依赖版本**：[`aurasuisui/smoltcp@28e84e9e9`](https://github.com/aurasuisui/smoltcp/commit/28e84e9e919b3b5b92981505e28e039b853d6de5)（分支 [`udp-dynamic-rx-budget`](https://github.com/aurasuisui/smoltcp/tree/udp-dynamic-rx-budget) · [基线对比 diff](https://github.com/aurasuisui/smoltcp/compare/d02258d63bfc2a13da22d2bc3a6bc0d8de19ffb0...udp-dynamic-rx-budget)）<br>• **离线补丁**：[`patches/tgoskits-task1.patch`](patches/tgoskits-task1.patch) · [`patches/smoltcp-dynamic-rx.patch`](patches/smoltcp-dynamic-rx.patch) |
| **2** | **复现记录** | • 完整复现命令、三列实测对照表、缩容过程与全量宿主单测结果：[`docs/reproduction-report.md`](docs/reproduction-report.md)<br>• Linux 6.18 回环实测脚本与原始附录：[`scripts/linux_udp_rcvbuf_probe.py`](scripts/linux_udp_rcvbuf_probe.py) · [`docs/linux-baseline.md`](docs/linux-baseline.md) |
| **3** | **实现说明** | • 逐项回答原静默成功根因代码、每套接字内存限制机制与缩容报文/内存回收处理：[`docs/implementation-notes.md`](docs/implementation-notes.md) |

---

## 2. 仓库目录结构

```text
os03-task1-udp-rcvbuf/
├── README.md                          # 交付总览、验收汇总与快速复现指引
├── patches/
│   ├── tgoskits-task1.patch           # 基于 MF-B/tgoskits@ee5248cdf 的完整提交补丁
│   └── smoltcp-dynamic-rx.patch       # 基于 MF-B/smoltcp@d02258d 的依赖补丁
├── scripts/
│   └── linux_udp_rcvbuf_probe.py      # Linux 127.0.0.1 回环对照自包含实测脚本
└── docs/
    ├── reproduction-report.md         # 交付物 2：复现记录与对照表
    ├── implementation-notes.md        # 交付物 3：实现说明（三问详答）
    └── linux-baseline.md              # 附录：Linux 6.18 回环完整实测日志
```

---

## 3. 核心实测结果一览

| 验收场景 / 批次 | 请求值 (`SO_RCVBUF`) | Linux 6.18 回环实测<br>（读回 / 实收包数 / 有效载荷） | ChenlongOS 修改前 (`ee5248cdf`)<br>（读回 / 实收包数 / 有效载荷） | ChenlongOS 修改后 (`15f6dd057`)<br>（读回 / 实收包数 / 有效载荷） |
|---|---:|---|---|---|
| 默认新建套接字 | 未设置 | `212,992 B` (`rmem_default`) | `65,536 B` | `65,536 B` |
| **场景 1（小档独立读回）** | **`8 KiB` (`8,192`)** | **`16,384 B`** (`2x`) | `65,536 B`（失效） | **`16,384 B`**（严格 `2x`，独立隔离） |
| **场景 1（大档独立读回）** | **`128 KiB` (`131,072`)** | **`262,144 B`** (`2x`) | `65,536 B`（失效） | **`262,144 B`**（严格 `2x`，独立隔离） |
| **场景 2（`200 × 1024 B`，发完再读）** | **`8 KiB` (`8,192`)** | `16,384 B` / **7 包** / **7,168 B** | `65,536 B` / **64 包** / **65,536 B** | `16,384 B` / **10 包** / **10,240 B** |
| **场景 2（`200 × 1024 B`，发完再读）** | **`128 KiB` (`131,072`)** | `262,144 B` / **113 包** / **115,712 B** (`> 64 KiB`) | `65,536 B` / **64 包** / **65,536 B**（卡死 64 KiB） | `262,144 B` / **170 包** / **174,080 B** (**`170 KiB >> 64 KiB`**) |
| 小包突发（`500 × 128 B`） | `8 KiB` / `128 KiB` | `17` 包 / `273` 包 | `256` 包 / `256` 包（卡死 256 槽） | **`25` 包 (`3,200 B`) / `409` 包 (`52,352 B`)** |
| **场景 3（`128 KiB -> 8 KiB` 读前缩容）** | `80×1024 B` & `200×1024 B` | 读回立即变 `16,384 B`；10 超额探测包全丢；已排队 `80`/`113` 包全数原序无损读出；读空重发收 `7` 包 | 不生效 | **读回立即变 `16,384 B`；10 超额探测包 `0` 混入；已排队 `80` (`81,920 B`) / `170` (`174,080 B`) 包全数原序无损读出；读空重发收 `10` 包 (`10,240 B`)** |

- **全量宿主单测**：`cargo test --locked -p ax-net --features host-test --lib` 连续 3 轮均为 **`177 passed; 0 failed`**（原有 169 + 新增 8）；
- **裸机与静态检查**：`cargo check --locked -p ax-net --target x86_64-unknown-none` 通过；`cargo clippy --locked -p ax-net --features host-test --lib -- -D warnings` 零警告通过；
- **依赖单测**：`smoltcp` `cargo test --lib` **667 passed; 0 failed**（含 `socket::udp` 41/41 与 `ax-net` 特性集 14/14），`no_std`（有/无 `alloc`）与 `x86_64-unknown-none` 均编译通过。

---

## 4. 快速复现指引

### 方式 A：直接克隆公开提交分支运行（推荐）

```bash
git clone https://github.com/aurasuisui/tgoskits.git -b task1-udp-rcvbuf
cd tgoskits

# 1. 运行任务一 8 项专项测试并打印 V1/V2/V3 实测指标
cargo test --locked -p ax-net --features host-test --lib rcvbuf -- --nocapture

# 2. 运行全部 ax-net 宿主单测（177 tests）
cargo test --locked -p ax-net --features host-test --lib

# 3. 验证裸机 no_std 编译与 clippy 零告警
cargo check --locked -p ax-net --target x86_64-unknown-none
cargo clippy --locked -p ax-net --features host-test --lib -- -D warnings
```

### 方式 B：基于上游基线与本仓库离线补丁复现

```bash
# 1. 在上游 tgoskits 基线应用任务一补丁
git clone https://github.com/MF-B/tgoskits.git
cd tgoskits
git checkout ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958
git am /path/to/os03-task1-udp-rcvbuf/patches/tgoskits-task1.patch
cargo test --locked -p ax-net --features host-test --lib

# 2. （可选）单独在 MF-B/smoltcp 基线验证依赖补丁
git clone https://github.com/MF-B/smoltcp.git
cd smoltcp
git checkout d02258d63bfc2a13da22d2bc3a6bc0d8de19ffb0
git am /path/to/os03-task1-udp-rcvbuf/patches/smoltcp-dynamic-rx.patch
cargo test --lib socket::udp
```

### Linux 回环对照复现

```bash
python3 scripts/linux_udp_rcvbuf_probe.py
```
