# 复现记录：Linux 回环对照与 ChenlongOS 修改前后实测报告

> **任务**：让普通 IPv4 UDP 套接字的 `SO_RCVBUF` 按套接字生效
> **实测日期**：2026-12-03 (UTC+8)
> **代码基线与交付版本**：
> - `tgoskits` 上游基线：[`MF-B/tgoskits@ee5248cdf`](https://github.com/MF-B/tgoskits/tree/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958)
> - `tgoskits` 修改后：[`aurasuisui/tgoskits@15f6dd057`](https://github.com/aurasuisui/tgoskits/commit/15f6dd057a6489455dfbb6fc21244e35053eff4a)（分支 [`task1-udp-rcvbuf`](https://github.com/aurasuisui/tgoskits/tree/task1-udp-rcvbuf) · [对比 diff](https://github.com/aurasuisui/tgoskits/compare/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958...task1-udp-rcvbuf) · 离线补丁：[patches/tgoskits-task1.patch](../patches/tgoskits-task1.patch)）
> - `smoltcp` 依赖版本：[`aurasuisui/smoltcp@28e84e9e9`](https://github.com/aurasuisui/smoltcp/commit/28e84e9e919b3b5b92981505e28e039b853d6de5)（父提交 [`MF-B/smoltcp@d02258d`](https://github.com/MF-B/smoltcp/tree/d02258d63bfc2a13da22d2bc3a6bc0d8de19ffb0) · 分支 [`udp-dynamic-rx-budget`](https://github.com/aurasuisui/smoltcp/tree/udp-dynamic-rx-budget) · 离线补丁：[patches/smoltcp-dynamic-rx.patch](../patches/smoltcp-dynamic-rx.patch)）

---

## 1. 复现环境与运行命令

### 1.1 环境摘要

| 项目 | 实测配置 |
|---|---|
| Linux 回环与宿主测试环境 | Linux `6.18.33.2-microsoft-standard-WSL2` (`x86_64`, Ubuntu 22.04) |
| Linux 内核相关 sysctl | `rmem_default = 212992`、`rmem_max = 4194304`、`udp_rmem_min = 4096` |
| Rust 工具链（`rust-toolchain.toml`） | `nightly-2026-11-13`（`rustc 1.102.0-nightly`，含 `x86_64-unknown-none` 与 `clippy`） |
| 辅助工具 | `Python 3.10.12`、`gcc 11.4.0` |

### 1.2 复现命令

#### (1) Linux 回环接口（`127.0.0.1`）对照实验

在本交付仓库根目录执行：

```bash
python3 scripts/linux_udp_rcvbuf_probe.py
```

#### (2) 获取代码（克隆公开分支或从基线应用离线补丁）

```bash
# 方式 A：直接克隆公开提交分支
git clone https://github.com/aurasuisui/tgoskits.git -b task1-udp-rcvbuf
cd tgoskits

# 方式 B：从上游基线应用本仓库补丁
git clone https://github.com/MF-B/tgoskits.git
cd tgoskits
git checkout ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958
git am /path/to/os03-task1-udp-rcvbuf/patches/tgoskits-task1.patch
```

> `Cargo.toml` 与 `Cargo.lock` 已将 `[patch.crates-io] smoltcp` 精确锁定至公开可访问的 `https://github.com/aurasuisui/smoltcp.git`（rev `28e84e9e919b3b5b92981505e28e039b853d6de5`），无需手工拼装依赖即可直接执行 `--locked` 测试；如需离线审查或独立复现 `smoltcp` 改动，可在 `MF-B/smoltcp@d02258d` 上应用 [patches/smoltcp-dynamic-rx.patch](../patches/smoltcp-dynamic-rx.patch)。

#### (3) 运行 `ax-net` 专项回归采集与全量宿主单测

```bash
# 1. 运行任务一 8 项专项测试并输出 V1/V2/V3 实测汇总
cargo test --locked -p ax-net --features host-test --lib rcvbuf -- --nocapture

# 2. 运行任务一规定的 ax-net 全部宿主单测（原有 169 + 新增 8 = 177 tests）
cargo test --locked -p ax-net --features host-test --lib

# 3. 验证裸机 no_std 目标编译与 clippy 零告警
cargo check --locked -p ax-net --target x86_64-unknown-none
cargo clippy --locked -p ax-net --features host-test --lib -- -D warnings
```

#### (4) 运行 `smoltcp` 依赖侧独立单测与 `no_std` 检查（可选复核）

```bash
git clone https://github.com/aurasuisui/smoltcp.git -b udp-dynamic-rx-budget
cd smoltcp
AXNET_FEATURES="alloc,log,async,medium-ethernet,medium-ip,proto-ipv4,proto-ipv6,multicast,iface-max-multicast-group-count-32,auto-icmp-echo-reply,packetmeta-id,socket-raw,socket-icmp,socket-udp,socket-tcp,socket-dhcpv4,socket-dns,iface-max-addr-count-8,proto-ipv4-fragmentation,fragmentation-buffer-size-65536,reassembly-buffer-size-65536,reassembly-buffer-count-32,assembler-max-segment-count-32"

cargo test --lib socket::udp
cargo test --lib --no-default-features --features "$AXNET_FEATURES" socket::udp
cargo check --no-default-features --features "medium-ethernet,proto-ipv4,socket-udp"
rustup run nightly-2026-11-13 cargo check --target x86_64-unknown-none --no-default-features --features "$AXNET_FEATURES"
```

---

## 2. 核心对照汇总表（Linux vs ChenlongOS 修改前 vs ChenlongOS 修改后）

> **测试口径一致性说明**：
> - 所有批量收包用例均采用相同的带序号报文格式（前 8 字节 `seq: u32` + `MAGIC 0x55445031`，中间确定性字节填充，尾 4 字节 `!seq` 校验），**所有接收端均在发送全部结束后才开始读取**，并逐包校验序号严格连续递增与载荷零损坏。
> - ChenlongOS 宿主测试采用基于 [`router.rs#L2869`](https://github.com/MF-B/tgoskits/blob/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958/net/ax-net/src/router.rs#L2869) 拓扑的 FIFO（`push_back`）内存以太网网卡，驱动真实 `ax_net::udp::UdpSocket`，并显式断言发端与链路层 `tx_dropped == 0`、`rx_dropped == 0`，保证全部丢包均发生在接收套接字 `SO_RCVBUF` 边界。

### 2.1 读回值、独立性与批量实收核心对照表

| 场景 / 批次 | 请求值 (`SO_RCVBUF`) | Linux 6.18 回环实测<br>（读回 / 实收包数 / 有效载荷） | ChenlongOS 修改前 (`ee5248cdf`)<br>（读回 / 实收包数 / 有效载荷） | ChenlongOS 修改后 (`15f6dd057`)<br>（读回 / 实收包数 / 有效载荷） |
|---|---:|---|---|---|
| 默认新建套接字 | 未设置 | `212,992 B` (`rmem_default`) | `65,536 B` | `65,536 B` |
| **V1 读回与隔离（小档）** | **`8 KiB` (`8,192`)** | **`16,384 B`**（严格 `2x`，独立） | `65,536 B`（`setsockopt` 返回成功但失效） | **`16,384 B`**（严格 `2x`，与大档完全独立） |
| V1 读回对照（中档） | `64 KiB` (`65,536`) | `131,072 B`（严格 `2x`） | `65,536 B`（失效） | **`131,072 B`**（严格 `2x`） |
| **V1 读回与隔离（大档）** | **`128 KiB` (`131,072`)** | **`262,144 B`**（严格 `2x`，独立） | `65,536 B`（`setsockopt` 返回成功但失效） | **`262,144 B`**（严格 `2x`，与小档完全独立） |
| **V2 `200 × 1024 B`** (`204,800 B`) | **`8 KiB` (`8,192`)** | `16,384 B` / **7 包** / **7,168 B** (`0..6`) | `65,536 B` / **64 包** / **65,536 B** (`0..63`) | `16,384 B` / **10 包** / **10,240 B** (`0..9`) |
| V2 `200 × 1024 B` 对照 | `64 KiB` (`65,536`) | `131,072 B` / **56 包** / **57,344 B** (`0..55`) | `65,536 B` / **64 包** / **65,536 B** (`0..63`) | `131,072 B` / **85 包** / **87,040 B** (`0..84`) |
| **V2 `200 × 1024 B`** (`204,800 B`) | **`128 KiB` (`131,072`)** | `262,144 B` / **113 包** / **115,712 B** (`0..112`, **> 64 KiB**) | `65,536 B` / **64 包** / **65,536 B**（**卡死 64 KiB**） | `262,144 B` / **170 包** / **174,080 B** (`0..169`, **>> 64 KiB**) |
| 小包开销 `200 × 128 B` (`25,600 B`) | `8 KiB` / `128 KiB` | `17` 包 (`2,176 B`) / `200` 包 (`25,600 B`) | `200` 包 (`25,600 B`) / `200` 包 (`25,600 B`) | **`25` 包 (`3,200 B`) / `200` 包 (`25,600 B`)** |
| 小包突发 `500 × 128 B` (`64,000 B`) | `8 KiB` / `128 KiB` | `17` 包 (`2,176 B`) / `273` 包 (`34,944 B`) | `256` 包 (`32,768 B`) / `256` 包（**卡死 256 槽**） | **`25` 包 (`3,200 B`) / `409` 包 (`52,352 B`)**（**突破 256 槽**） |

> **实收包数差异解释**：Linux 6.18 按 `skb->truesize` 记账（`1024 B` 报文约 `2304 B/pkt`，`128 B` 报文约 `960 B/pkt`）；ChenlongOS 新实现按 `payload.len() + 512 B`（覆盖 `QueuedPacket` + `VecDeque` 摊销槽 + 堆分配器开销）记账（`1024 B` 报文 `1536 B/pkt`，`128 B` 报文 `640 B/pkt`）。两者同属“有效载荷 + 单包结构开销 <= 有效 `SO_RCVBUF`”模型，且在相同档位下均满足：小档受限、大档显著多收且单次排队载荷远超 `64 KiB`（`174,080 B = 170 KiB`）。

### 2.2 V1 边界钳制与隔离对照

- **下限拐点**：`req = 0 / 1 / 1024 / 1152 -> 2304 B`，`req = 1153 -> 2306 B`（Linux 6.18 与 ChenlongOS 修改后**逐字节完全一致**）。
- **上限钳制**：`req = 4,194,304 (4 MiB) / 4,194,305 / usize::MAX -> 8,388,608 B (8 MiB)`；系统调用层 `opt.rs` `SockBufSize` 将负 `i32`（如 `-1` / `INT32_MIN`）按 `(val as u32) as usize` 转换，同样返回成功并钳制至 `8 MiB`，与 Linux 6.18 一致。
- **双套接字独立性**：同时创建 `sock_a`（`8 KiB -> 16384 B`）与 `sock_b`（`128 KiB -> 262144 B`），来回调整 `sock_a`（`16 KiB` / `8 KiB`）或 `sock_b`（`64 KiB` / `128 KiB`），另一套接字读回值与容量均保持不变；同时实测 `TcpSocket`（`256 KiB`）与 `RawSocket`（`64 KiB`）`set_option` / `get_option` 行为零回归。

---

## 3. 缩容用例（V3）分阶段实测对照（`128 KiB -> 8 KiB`）

在已排队有效载荷远超小档容量（且超过 `64 KiB`）时，**读取前**将套接字从 `128 KiB`（读回 `262,144 B`）缩容至 `8 KiB`（读回 `16,384 B`）：

| 子场景与阶段 | 操作 | Linux 6.18 实测结果 | ChenlongOS 修改后 (`15f6dd057`) 实测结果 | 验收结论 |
|---|---|---|---|---|
| **3A 预填充** | `128 KiB` 档发送 `80 × 1024 B`（`81,920 B > 64 KiB`），不读 | `80` 包全部入队（`rxq=184,320 B`, `drops=0`） | `80` 包全部入队（`used=122,880 B <= 262,144 B`） | PASS |
| **3A 读前缩容 + 探测** | 调 `SO_RCVBUF = 8192`，并补发 `10` 个超额探测包（`seq 1000..1009`） | 读回立即变 `16,384 B`，`rxq` 不变（`delta=0`） | 读回立即变 `16,384 B`，**`10/10` 探测包立即丢弃**（`probes_leaked=0`） | PASS |
| **3A 排空校验** | 读空缩容前队列 | 原序无损读出 **`80` 包 / `81,920 B`**（`0..79`, `corrupt=0`） | 原序无损读出 **`80` 包 / `81,920 B`**（`0..79`, `corrupt=0`, `rx_buffer_used=0`） | PASS |
| **3A 读空重发** | 读空后重发同一批 `80 × 1024 B` 再读 | 实收 **`7` 包 / `7,168 B`**（`0..6`, `new_drops=73`） | 实收 **`10` 包 / `10,240 B`**（`0..9`，与新建 `8 KiB` 档一致） | PASS |
| **3B 满载预填充** | `128 KiB` 档发送 `200 × 1024 B`（打满大档），不读 | `113` 包入队（`115,712 B`, `drops=87`） | `170` 包入队（`174,080 B`, `0..169`） | PASS |
| **3B 读前缩容 + 探测** | 调 `SO_RCVBUF = 8192`，读前补发 `10` 个探测包（`seq 1000..1009`） | 读回 `16,384 B`，**`10/10` 探测包立即丢弃**（`drops +10`） | 读回 `16,384 B`，**`10/10` 探测包立即丢弃**（`probes_leaked=0`） | PASS |
| **3B 排空校验** | 读空缩容前队列 | 原序无损读出 **`113` 包 / `115,712 B`**（`0..112`, `0` 探测包混入） | 原序无损读出 **`170` 包 / `174,080 B`**（`0..169`, `0` 探测包混入, `rx_buffer_used=0`） | PASS |
| **3B 读空重发** | 读空后重发同一批 `200 × 1024 B` 再读 | 实收 **`7` 包 / `7,168 B`**（`0..6`, `new_drops=193`） | 实收 **`10` 包 / `10,240 B`**（`0..9`，与新建 `8 KiB` 档一致） | PASS |

---

## 4. 原始命令输出摘录（全部为真实执行日志）

### 4.1 Linux 6.18 回环实测摘录（完整输出见 [docs/linux-baseline.md](linux-baseline.md)）

```text
/proc/sys/net/core/rmem_default = 212992
/proc/sys/net/core/rmem_max = 4194304
Set A=8192, B=131072 : sock_A=16384 B, sock_B=262144 B
Lower clamp exact knee: SOCK_MIN_RCVBUF=2304 B; req=1152 -> 2304 B, req=1153 -> 2306 B (2*1153=2306)
8 KiB trial 1          | req=   8192 | rb=  16384 | sent=200 (204800 B, err=0) | recv=  7 (  7168 B) | seq=0..6   | rxq_pre=  16128 B | drops=193 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0
64 KiB (ref) trial 1   | req=  65536 | rb= 131072 | sent=200 (204800 B, err=0) | recv= 56 ( 57344 B) | seq=0..55  | rxq_pre= 129024 B | drops=144 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0
128 KiB trial 1        | req= 131072 | rb= 262144 | sent=200 (204800 B, err=0) | recv=113 (115712 B) | seq=0..112 | rxq_pre= 260352 B | drops= 87 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0
8 KiB 500x128          | req=   8192 | rb=  16384 | sent=500 ( 64000 B, err=0) | recv= 17 (  2176 B) | seq=0..16  | rxq_pre=  16320 B | drops=483 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0
128 KiB 500x128        | req= 131072 | rb= 262144 | sent=500 ( 64000 B, err=0) | recv=273 ( 34944 B) | seq=0..272 | rxq_pre= 262080 B | drops=227 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0
3A [2] Shrunk to 8 KiB BEFORE reading: immediate getsockopt=16384 B, rx_queue=184320 B (delta=0), kernel_drops=0
3A [3] Drained pre-shrink queue: recv=80 pkts (81920 B), seq=0..79, strictly_ordered=True, contiguous_from_0=True, corrupt=0
3A [4] Re-sent same batch after drain: recv=7 pkts (7168 B), seq=0..6, new_drops=73
3B [2b] Sent 10 over-quota probe pkts (seq 1000..1009, err=0) BEFORE drain: rx_queue=260352 B (delta=0), kernel_drops=97 (delta=+10)
3B [3] Drained pre-shrink queue: recv=113 pkts (115712 B), seq=0..112, strictly_ordered=True, contiguous_from_0=True, corrupt=0, over_quota_probes_admitted=0
3B [4] Re-sent same batch after drain: recv=7 pkts (7168 B), seq=0..6, new_drops=193
```

### 4.2 ChenlongOS 修改前基线实测（`ee5248cdf` 未改动生产代码）

```text
running 1 test
=== PRE-FIX CHENLONGOS BASELINE (ee5248cdf) ===
default_readback=65536
req=8192   readback=65536
req=131072 readback=65536
batch=200x1024B tier=8KiB   pkts=64 bytes=65536 seq=Some(0)..=Some(63)
batch=200x1024B tier=128KiB pkts=64 bytes=65536 seq=Some(0)..=Some(63)
batch=200x128B  tier=8KiB   pkts=200 bytes=25600
batch=200x128B  tier=128KiB pkts=200 bytes=25600
batch=500x128B  tier=8KiB   pkts=256 bytes=32768 seq=Some(0)..=Some(255)
batch=500x128B  tier=128KiB pkts=256 bytes=32768 seq=Some(0)..=Some(255)
test udp::rcvbuf_tests::rcvbuf_prefix_baseline_measurement ... ok

test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 169 filtered out; finished in 0.11s
```

### 4.3 ChenlongOS 修改后专项实测与完整宿主单测（`15f6dd057`）

```text
$ cargo test --locked -p ax-net --features host-test --lib rcvbuf -- --nocapture
running 8 tests
test udp::rcvbuf_tests::effective_rcvbuf_clamps_and_doubles_like_linux ... ok
test udp::rcvbuf_tests::empty_queue_admits_single_max_ipv4_datagram_then_enforces_limit ... ok
=== V2 POST-FIX CHENLONGOS BATCH RESULTS ===
default_readback=65536
req=8192   readback=16384
req=65536  readback=131072
req=131072 readback=262144
batch=200x1024B tier=8KiB   pkts=10 bytes=10240 seq=0..=9
batch=200x1024B tier=64KiB  pkts=85 bytes=87040 seq=0..=84
batch=200x1024B tier=128KiB pkts=170 bytes=174080 seq=0..=169
batch=200x128B  tier=8KiB   pkts=25 bytes=3200
batch=200x128B  tier=128KiB pkts=200 bytes=25600
batch=500x128B  tier=8KiB   pkts=25 bytes=3200 seq=0..=24
batch=500x128B  tier=128KiB pkts=409 bytes=52352 seq=0..=408
test udp::rcvbuf_tests::rcvbuf_batch_capacity_exceeds_64k_on_large_tier ... ok
=== V3 POST-FIX CHENLONGOS SHRINK RESULTS ===
test udp::rcvbuf_tests::rcvbuf_grow_preserves_queued_packets ... ok
shrink_3A batch=80x1024B readback_after_shrink=16384 preserved_pkts=80 preserved_bytes=81920 probes_leaked=0 post_drain_pkts=10 post_drain_bytes=10240
shrink_3B batch=200x1024B readback_after_shrink=16384 preserved_pkts=170 preserved_bytes=174080 probes_leaked=0 post_drain_pkts=10 post_drain_bytes=10240
test udp::rcvbuf_tests::rcvbuf_shrink_preserves_queued_packets_and_enforces_new_limit ... ok
test udp::rcvbuf_tests::small_packet_and_zero_byte_flood_bounded_by_overhead ... ok
=== V1 ISOLATION === default=65536 req=8192->16384 req=131072->262144 isolated=ok
test udp::rcvbuf_tests::two_udp_sockets_keep_independent_rcvbuf_settings ... ok
test udp::rcvbuf_tests::udp_recv_flags_and_shutdown_zero_regression ... ok

test result: ok. 8 passed; 0 failed; 0 ignored; 0 measured; 169 filtered out; finished in 0.28s
```

### 4.4 全量宿主单测（3 轮连续稳定性）、裸机 `no_std` 与 Clippy 门禁

```text
# Run 1/3: cargo test --locked -p ax-net --features host-test --lib
test result: ok. 177 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 5.13s

# Run 2/3: cargo test --locked -p ax-net --features host-test --lib
test result: ok. 177 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 4.91s

# Run 3/3: cargo test --locked -p ax-net --features host-test --lib
test result: ok. 177 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 4.88s

# Bare-metal no_std check: cargo check --locked -p ax-net --target x86_64-unknown-none
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 13.70s

# Clippy: cargo clippy --locked -p ax-net --features host-test --lib -- -D warnings
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 13.89s

# smoltcp 依赖仓独立测试与 no_std 检查 (rev 28e84e9e919b3b5b92981505e28e039b853d6de5)
# cargo test --lib socket::udp (default)        : 41 passed; 0 failed (0.03s)
# cargo test --lib socket::udp (ax-net features): 14 passed; 0 failed (0.02s)
# cargo test --lib (full smoltcp suite)         : 667 passed; 0 failed (0.65s)
# cargo check (no_std + alloc / no_std without alloc / x86_64-unknown-none): all Finished OK
```
