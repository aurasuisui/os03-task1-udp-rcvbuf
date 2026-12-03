# Linux 回环接口 (`127.0.0.1`) IPv4 UDP `SO_RCVBUF` 实测基线附录

> 实测时间：2026-12-03 16:37 (UTC+8)
> 执行环境：Linux `6.18.33.2-microsoft-standard-WSL2` (`x86_64`)，`Python 3.10.12`
> 复现脚本：[scripts/linux_udp_rcvbuf_probe.py](../scripts/linux_udp_rcvbuf_probe.py)

---

## 1. 复现命令

在仓库根目录（Linux 或 WSL2 环境）运行自包含脚本即可完整复现本附录的全部实测数据：

```bash
python3 scripts/linux_udp_rcvbuf_probe.py
```

---

## 2. 内核环境与 Sysctl 基线

| 参数 / 项 | 实测值 | 说明 |
|---|---|---|
| `uname -r` | `6.18.33.2-microsoft-standard-WSL2` | x86_64 Linux 内核 |
| `/proc/sys/net/core/rmem_default` | `212992` (208 KiB) | 新建 UDP 套接字初始 `sk_rcvbuf` 默认值 |
| `/proc/sys/net/core/rmem_max` | `4194304` (4 MiB) | 非特权 `SO_RCVBUF` 单次请求上限（读回上限为 `2 * rmem_max = 8388608`） |
| `/proc/sys/net/core/wmem_default` | `212992` | 发送缓冲区默认值 |
| `/proc/sys/net/core/wmem_max` | `4194304` | 发送缓冲区上限 |
| `/proc/sys/net/ipv4/udp_rmem_min` | `4096` | UDP 内存压力下每套接字最小接收预留 |
| `/proc/sys/net/ipv4/udp_mem` | `525993 701325 1051986` | 全局 UDP 内存页阈值（min / pressure / max） |

---

## 3. 核心实测汇总表

### 3.1 场景 1：按套接字 `SO_RCVBUF` 读回、独立性与边界规则

#### 3.1.1 双套接字独立性（8 KiB vs 128 KiB）

| 步骤 | 操作 | `sock_A` 读回值 | `sock_B` 读回值 | 独立性结论 |
|---|---|---:|---:|---|
| 0 | 创建两个 IPv4 UDP 套接字（未设置） | `212992 B` | `212992 B` | 均等于 `rmem_default`（初始化不额外翻倍） |
| 1 | `A = 8192` (8 KiB), `B = 131072` (128 KiB) | `16384 B` (16 KiB) | `262144 B` (256 KiB) | 各自按 `2x` 生效 |
| 2 | 修改 `A -> 16384` (16 KiB) | `32768 B` (32 KiB) | `262144 B` (256 KiB) | `B` 保持不变 |
| 3 | 还原 `A -> 8192` (8 KiB) | `16384 B` (16 KiB) | `262144 B` (256 KiB) | `B` 保持不变 |
| 4 | 修改 `B -> 65536` (64 KiB) | `16384 B` (16 KiB) | `131072 B` (128 KiB) | `A` 保持不变 |
| 5 | 还原 `B -> 131072` (128 KiB) | `16384 B` (16 KiB) | `262144 B` (256 KiB) | `A` 保持不变 |

#### 3.1.2 边界值、下限/上限钳制与 `2x` 规则实测

| 请求值 (`i32`, 字节) | `setsockopt` 状态 | `getsockopt` 读回值 (字节) | 读回 / 请求 | 区间说明 |
|---:|---|---:|---:|---|
| `-2147483648` (`INT32_MIN`) | `OK` | `8388608` | N/A | Linux 内核按 `u32` 与 `rmem_max` 取 `min`，负数回绕为极大无符号数并钳制至 `2 * rmem_max` |
| `-1024` | `OK` | `8388608` | N/A | 同上（无 `EINVAL`） |
| `-1` | `OK` | `8388608` | N/A | 同上（无 `EINVAL`） |
| `0` | `OK` | `2304` | N/A | 下限钳制 `SOCK_MIN_RCVBUF = 2304 B` |
| `1` | `OK` | `2304` | `2304.0000x` | 下限钳制 |
| `1024` | `OK` | `2304` | `2.2500x` | 下限钳制 |
| `1151` | `OK` | `2304` | `2.0017x` | 下限钳制 |
| `1152` | `OK` | `2304` | `2.0000x` | 下限精确拐点（`2 * 1152 = 2304`） |
| `1153` | `OK` | `2306` | `2.0000x` | 离开下限，严格 `2x` |
| `2048` | `OK` | `4096` | `2.0000x` | 线性 `2x` 区 |
| `2304` | `OK` | `4608` | `2.0000x` | 线性 `2x` 区 |
| `4096` | `OK` | `8192` | `2.0000x` | 线性 `2x` 区 |
| `8192` (8 KiB) | `OK` | `16384` | `2.0000x` | **验收小档** |
| `16384` (16 KiB) | `OK` | `32768` | `2.0000x` | 线性 `2x` 区 |
| `32768` (32 KiB) | `OK` | `65536` | `2.0000x` | 线性 `2x` 区 |
| `65536` (64 KiB) | `OK` | `131072` | `2.0000x` | 线性 `2x` 区（对照档） |
| `131072` (128 KiB) | `OK` | `262144` | `2.0000x` | **验收大档** |
| `262144` (256 KiB) | `OK` | `524288` | `2.0000x` | 线性 `2x` 区 |
| `1048576` (1 MiB) | `OK` | `2097152` | `2.0000x` | 线性 `2x` 区 |
| `4194303` (`rmem_max - 1`) | `OK` | `8388606` | `2.0000x` | 线性 `2x` 区 |
| `4194304` (`rmem_max`) | `OK` | `8388608` | `2.0000x` | 上限精确拐点 |
| `4194305` (`rmem_max + 1`) | `OK` | `8388608` | `2.0000x` (clamped) | 上限钳制 `2 * rmem_max` |
| `8388608` (`2 * rmem_max`) | `OK` | `8388608` | `1.0000x` | 上限钳制 `2 * rmem_max` |
| `2147483647` (`INT32_MAX`) | `OK` | `8388608` | `0.0039x` | 上限钳制 `2 * rmem_max` |

---

### 3.2 场景 2：批量带序号报文（发送全部结束后才开始读取）

> 报文格式：8 字节大端头（`seq: u32` + `magic: 0x55445031`）+ 确定性字节填充 + 4 字节尾校验（`!seq`），每包逐字节校验完整性与顺序。
> 发送完成后等待 50 ms 使回环收包全部入队/丢弃，再读取 `/proc/net/udp` 的 `rx_queue`（即 `sk_rmem_alloc`）与 `drops`，最后非阻塞排空接收队列。

| 批次 | 档位 (请求值) | `getsockopt` 读回值 | 发送包数 / 字节 | 实收包数 | 实收有效载荷 | 序号范围 | 排空前 `rx_queue` | 内核 `drops` | 单包平均 `truesize` | 保序/连续/校验 |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|---|
| `200 x 1024 B` (3 轮一致) | **8 KiB (`8192`)** | `16384 B` | 200 / 204,800 B | **7** | **7,168 B** (7 KiB) | `0..6` | `16128 B` | 193 | `2304.0 B` | 严格递增 / 连续 / 0 损坏 |
| `200 x 1024 B` (3 轮一致) | 64 KiB 对照 (`65536`) | `131072 B` | 200 / 204,800 B | **56** | **57,344 B** (56 KiB) | `0..55` | `129024 B` | 144 | `2304.0 B` | 严格递增 / 连续 / 0 损坏 |
| `200 x 1024 B` (3 轮一致) | **128 KiB (`131072`)** | `262144 B` | 200 / 204,800 B | **113** | **115,712 B** (113 KiB) | `0..112` | `260352 B` | 87 | `2304.0 B` | 严格递增 / 连续 / 0 损坏 |
| `200 x 128 B` | **8 KiB (`8192`)** | `16384 B` | 200 / 25,600 B | **17** | **2,176 B** | `0..16` | `16320 B` | 183 | `960.0 B` | 严格递增 / 连续 / 0 损坏 |
| `200 x 128 B` | 64 KiB 对照 (`65536`) | `131072 B` | 200 / 25,600 B | **136** | **17,408 B** | `0..135` | `130560 B` | 64 | `960.0 B` | 严格递增 / 连续 / 0 损坏 |
| `200 x 128 B` | **128 KiB (`131072`)** | `262144 B` | 200 / 25,600 B | **200** | **25,600 B** | `0..199` | `192000 B` | 0 | `960.0 B` | 严格递增 / 连续 / 0 损坏 |
| `500 x 128 B` | **8 KiB (`8192`)** | `16384 B` | 500 / 64,000 B | **17** | **2,176 B** | `0..16` | `16320 B` | 483 | `960.0 B` | 严格递增 / 连续 / 0 损坏 |
| `500 x 128 B` | 64 KiB 对照 (`65536`) | `131072 B` | 500 / 64,000 B | **136** | **17,408 B** | `0..135` | `130560 B` | 364 | `960.0 B` | 严格递增 / 连续 / 0 损坏 |
| `500 x 128 B` | **128 KiB (`131072`)** | `262144 B` | 500 / 64,000 B | **273** | **34,944 B** | `0..272` | `262080 B` | 227 | `960.0 B` | 严格递增 / 连续 / 0 损坏 |

**关键验证**：
- `200 x 1024 B` 三轮独立试验结果完全一致：8 KiB 档实收 **7 包（7,168 B）**，128 KiB 档实收 **113 包（115,712 B = 113 KiB > 64 KiB）**，大档实收量显著大于小档且远超 64 KiB。
- 实收包数精确满足 $\lfloor \text{sk\_rcvbuf} / \text{truesize} \rfloor$：
  - 1024 B 报文：`truesize = 2304 B`（payload 1024 B + `sk_buff`/slab 开销 1280 B）；$\lfloor 16384/2304 \rfloor = 7$，$\lfloor 131072/2304 \rfloor = 56$，$\lfloor 262144/2304 \rfloor = 113$。
  - 128 B 小报文：`truesize = 960 B`（payload 128 B + 开销 832 B，占有效载荷 7.5 倍）；$\lfloor 16384/960 \rfloor = 17$，$\lfloor 131072/960 \rfloor = 136$，$\lfloor 262144/960 \rfloor = 273$。

---

### 3.3 场景 3：已排队有效载荷超过小档容量时缩容（128 KiB -> 8 KiB）

#### 3A：零丢包预填充 `80 x 1024 B`（80 KiB > 64 KiB，且 >> 8 KiB 档）后缩容

| 阶段 | 操作 | `getsockopt` 读回 | `/proc/net/udp` `rx_queue` | 实收包数 / 有效载荷 | 序号与完整性 |
|---|---|---:|---:|---:|---|
| `[1]` | 128 KiB 档发送 `80 x 1024 B`（不读） | `262144 B` | `184320 B` (`drops=0`) | — | 80 包全部排队（81,920 B > 64 KiB） |
| `[2]` | **读前**调用 `setsockopt(SO_RCVBUF, 8192)` | **`16384 B`**（立即生效） | **`184320 B`** (`delta=0`, `drops=0`) | — | 已排队数据**零丢弃** |
| `[3]` | 排空缩容前已入队报文 | `16384 B` | 排空后 `0 B` | **80 包 / 81,920 B** | `0..79`，严格保序、连续、0 损坏 |
| `[4]` | 读空后重发同一批 `80 x 1024 B` 再读 | `16384 B` | 排空前 `16128 B` (`new_drops=73`) | **7 包 / 7,168 B** | `0..6`，严格保序、连续、0 损坏（小档已生效） |

#### 3B：满载预填充 `200 x 1024 B` + 缩容后读前超额准入探测

| 阶段 | 操作 | `getsockopt` 读回 | `/proc/net/udp` `rx_queue` / `drops` | 实收包数 / 有效载荷 | 结论 |
|---|---|---:|---:|---:|---|
| `[1]` | 128 KiB 档发送 `200 x 1024 B`（不读） | `262144 B` | `rxq=260352 B`, `drops=87` | — | 113 包入队（115,712 B > 64 KiB） |
| `[2]` | **读前**调用 `setsockopt(SO_RCVBUF, 8192)` | **`16384 B`** | `rxq=260352 B (delta=0)`, `drops=87` | — | 读回立即变为小档，已排队报文零丢弃 |
| `[2b]` | **读前**再发 10 个探测包（`seq 1000..1009`） | `16384 B` | `rxq=260352 B (delta=0)`, `drops=97 (+10)` | — | 因 `rx_queue > 16384`，**新到达报文立即按新上限拒绝** |
| `[3]` | 排空缩容前队列 | `16384 B` | 排空后 `0 B` | **113 包 / 115,712 B** (`0..112`) | 原 113 包全数保序完好，探测包入队数为 `0` |
| `[4]` | 读空后重发同一批 `200 x 1024 B` 再读 | `16384 B` | 排空前 `16128 B`, `new_drops=193` | **7 包 / 7,168 B** (`0..6`) | 与新建 8 KiB 套接字实测结果完全一致 |

---

## 4. Linux 内核语义观察（对齐参考）

1. **读回与钳制公式**：
   - 初始新建套接字的 `getsockopt(SO_RCVBUF)` 返回默认容量本身（Linux 为 `rmem_default = 212992`），不会额外翻倍。
   - 调用 `setsockopt(SO_RCVBUF, val)` 后，Linux 6.18 的精确读回规律为：
     $$\text{readback} = \max\bigl(\text{SOCK\_MIN\_RCVBUF},\; 2 \times \min(\text{(u32)val},\; \text{rmem\_max})\bigr)$$
     其中本机实测 `SOCK_MIN_RCVBUF = 2304 B`，`rmem_max = 4194304 B`，上限读回为 `8388608 B`。
   - **未触及上下限时严格 `2x`**：`8192 -> 16384`、`65536 -> 131072`、`131072 -> 262144`（与 `socket(7)` 文档一致）。
   - **负值细节**：Linux 内核在 `sock_setsockopt()` 中用无符号 `min_t(u32, val, sysctl_rmem_max)` 钳制，负 `i32`（如 `-1`）回绕成极大无符号数并被钳制到 `2 * rmem_max` 且返回 `0`。
2. **`2x` 与 `truesize` 记账**：
   - Linux 对每个入队 UDP 报文扣除 `skb->truesize`（有效载荷 + `sk_buff`/内存块元数据开销），而非仅扣有效载荷字节数，从而天然防止小包洪水导致元数据内存爆炸。
3. **空队列首包放行**：
   - 另行探测确认：当 `SO_RCVBUF = 8192`（读回 `16384 B`）且接收队列为空时，发送单个 `16384 B` / `32768 B` / `65000 B` UDP 报文均能被 Linux 6.18 正常接收（对应 `net/ipv4/udp.c` `__udp_enqueue_schedule_skb` 空队列规则），确保小档套接字不会永久黑洞化单个合法大报文。
4. **缩容语义（非破坏性缩容）**：
   - `setsockopt(SO_RCVBUF)` 缩容只立即更新逻辑上限 `sk_rcvbuf`（`getsockopt` 立即读回新值），**绝不主动丢弃或截断已在接收队列中的旧报文**。
   - 当队列中已记账字节仍高于新 `sk_rcvbuf` 时，**后续新到达报文立即触发超限丢弃**（如 3B 阶段 `[2b]` 10/10 全部丢弃）。
   - 随着应用读取排空队列，旧报文按 FIFO 原序、原内容完整读出；排空后（或已用空间降至新上限以下后），新进入的报文严格按新的小档容量接纳。

---

## 5. 原始命令输出存档

以下为 2026-12-03 16:37 运行 `python3 scripts/linux_udp_rcvbuf_probe.py` 的完整真实输出（未做删改）：

```text
=== SECTION 0: ENVIRONMENT & SYSCTL BASELINE ===
kernel_release : 6.18.33.2-microsoft-standard-WSL2
uname_full     : Linux HPsui 6.18.33.2-microsoft-standard-WSL2 #1 SMP PREEMPT_DYNAMIC Thu Jun 18 21:54:43 UTC 2026 x86_64
python_version : 3.10.12
/proc/sys/net/core/rmem_default = 212992
/proc/sys/net/core/rmem_max = 4194304
/proc/sys/net/core/wmem_default = 212992
/proc/sys/net/core/wmem_max = 4194304
/proc/sys/net/ipv4/udp_rmem_min = 4096
/proc/sys/net/ipv4/udp_mem = 525993	701325	1051986

=== SECTION 1: SCENARIO 1 — PER-SOCKET SO_RCVBUF READBACK, ISOLATION & BOUNDS ===
-- 1A. Two-Socket Isolation (8 KiB vs 128 KiB) --
Initial default  : sock_A=212992 B, sock_B=212992 B (rmem_default=212992)
Set A=8192, B=131072 : sock_A=16384 B, sock_B=262144 B
Change A->16384      : sock_A=32768 B, sock_B=262144 B (B_unchanged=True)
Revert A->8192       : sock_A=16384 B, sock_B=262144 B (B_unchanged=True)
Change B->65536      : sock_A=16384 B, sock_B=131072 B (A_unchanged=True)
Revert B->131072     : sock_A=16384 B, sock_B=262144 B (A_unchanged=True)

-- 1B. Boundary, Clamp, Doubling & Negative Value Probing --
 requested_i32 |     status |   readback_B |   ratio_vs_req
------------------------------------------------------------
   -2147483648 |         OK |      8388608 |            N/A
         -1024 |         OK |      8388608 |            N/A
            -1 |         OK |      8388608 |            N/A
             0 |         OK |         2304 |            N/A
             1 |         OK |         2304 |     2304.0000x
          1024 |         OK |         2304 |        2.2500x
          1151 |         OK |         2304 |        2.0017x
          1152 |         OK |         2304 |        2.0000x
          1153 |         OK |         2306 |        2.0000x
          2048 |         OK |         4096 |        2.0000x
          2304 |         OK |         4608 |        2.0000x
          4096 |         OK |         8192 |        2.0000x
          8192 |         OK |        16384 |        2.0000x
         16384 |         OK |        32768 |        2.0000x
         32768 |         OK |        65536 |        2.0000x
         65536 |         OK |       131072 |        2.0000x
        131072 |         OK |       262144 |        2.0000x
        262144 |         OK |       524288 |        2.0000x
       1048576 |         OK |      2097152 |        2.0000x
       4194303 |         OK |      8388606 |        2.0000x
       4194304 |         OK |      8388608 |        2.0000x
       4194305 |         OK |      8388608 |        2.0000x
       8388608 |         OK |      8388608 |        1.0000x
    2147483647 |         OK |      8388608 |        0.0039x

Lower clamp exact knee: SOCK_MIN_RCVBUF=2304 B; req=1152 -> 2304 B, req=1153 -> 2306 B (2*1153=2306)

=== SECTION 2: SCENARIO 2 — BATCH NUMBERED DATAGRAMS (READ AFTER SEND FINISHES) ===
-- 2A. Batch 200 x 1024 B (204,800 B total sent) --
8 KiB trial 1          | req=   8192 | rb=  16384 | sent=200 (204800 B, err=0) | recv=  7 (  7168 B) | seq=0..6 | rxq_pre=  16128 B | drops=193 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
8 KiB trial 2          | req=   8192 | rb=  16384 | sent=200 (204800 B, err=0) | recv=  7 (  7168 B) | seq=0..6 | rxq_pre=  16128 B | drops=193 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
8 KiB trial 3          | req=   8192 | rb=  16384 | sent=200 (204800 B, err=0) | recv=  7 (  7168 B) | seq=0..6 | rxq_pre=  16128 B | drops=193 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
64 KiB (ref) trial 1   | req=  65536 | rb= 131072 | sent=200 (204800 B, err=0) | recv= 56 ( 57344 B) | seq=0..55 | rxq_pre= 129024 B | drops=144 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
64 KiB (ref) trial 2   | req=  65536 | rb= 131072 | sent=200 (204800 B, err=0) | recv= 56 ( 57344 B) | seq=0..55 | rxq_pre= 129024 B | drops=144 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
64 KiB (ref) trial 3   | req=  65536 | rb= 131072 | sent=200 (204800 B, err=0) | recv= 56 ( 57344 B) | seq=0..55 | rxq_pre= 129024 B | drops=144 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
128 KiB trial 1        | req= 131072 | rb= 262144 | sent=200 (204800 B, err=0) | recv=113 (115712 B) | seq=0..112 | rxq_pre= 260352 B | drops= 87 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
128 KiB trial 2        | req= 131072 | rb= 262144 | sent=200 (204800 B, err=0) | recv=113 (115712 B) | seq=0..112 | rxq_pre= 260352 B | drops= 87 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0
128 KiB trial 3        | req= 131072 | rb= 262144 | sent=200 (204800 B, err=0) | recv=113 (115712 B) | seq=0..112 | rxq_pre= 260352 B | drops= 87 | avg_truesize=2304.0 B | ord=True contig0=True corrupt=0 rxq_post=0

-- 2B. Batch 200 x 128 B (25,600 B total sent — sk_buff overhead probe) --
8 KiB 200x128          | req=   8192 | rb=  16384 | sent=200 ( 25600 B, err=0) | recv= 17 (  2176 B) | seq=0..16 | rxq_pre=  16320 B | drops=183 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0 rxq_post=0
64 KiB (ref) 200x128   | req=  65536 | rb= 131072 | sent=200 ( 25600 B, err=0) | recv=136 ( 17408 B) | seq=0..135 | rxq_pre= 130560 B | drops= 64 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0 rxq_post=0
128 KiB 200x128        | req= 131072 | rb= 262144 | sent=200 ( 25600 B, err=0) | recv=200 ( 25600 B) | seq=0..199 | rxq_pre= 192000 B | drops=  0 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0 rxq_post=0

-- 2C. Batch 500 x 128 B (64,000 B total sent — saturate all tiers with small pkts) --
8 KiB 500x128          | req=   8192 | rb=  16384 | sent=500 ( 64000 B, err=0) | recv= 17 (  2176 B) | seq=0..16 | rxq_pre=  16320 B | drops=483 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0 rxq_post=0
64 KiB (ref) 500x128   | req=  65536 | rb= 131072 | sent=500 ( 64000 B, err=0) | recv=136 ( 17408 B) | seq=0..135 | rxq_pre= 130560 B | drops=364 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0 rxq_post=0
128 KiB 500x128        | req= 131072 | rb= 262144 | sent=500 ( 64000 B, err=0) | recv=273 ( 34944 B) | seq=0..272 | rxq_pre= 262080 B | drops=227 | avg_truesize= 960.0 B | ord=True contig0=True corrupt=0 rxq_post=0

=== SECTION 3: SCENARIO 3 — SHRINK WHILE QUEUED PAYLOAD > SMALL TIER ===
-- 3A (clean 80 KiB queued, no extra probes): initial 128 KiB, send 80 x 1024 B, shrink -> 8 KiB --
  [1] Filled at 128 KiB (rb=262144 B): sent=80 (81920 B, err=0), rx_queue=184320 B, kernel_drops=0
  [2] Shrunk to 8 KiB BEFORE reading: immediate getsockopt=16384 B, rx_queue=184320 B (delta=0), kernel_drops=0
  [3] Drained pre-shrink queue: recv=80 pkts (81920 B), seq=0..79, strictly_ordered=True, contiguous_from_0=True, corrupt=0, over_quota_probes_admitted=0, rx_queue_after_drain=0 B
  [4] Re-sent same batch after drain (SO_RCVBUF still 8 KiB, rb=16384 B): sent=80 (81920 B, err=0), rx_queue_pre_drain=16128 B, new_drops=73, recv=7 pkts (7168 B), seq=0..6, strictly_ordered=True, contiguous_from_0=True, corrupt=0, rx_queue_post_drain=0 B

-- 3B (200 x 1024 B batch + over-quota admission probe): initial 128 KiB, send 200 x 1024 B, shrink -> 8 KiB --
  [1] Filled at 128 KiB (rb=262144 B): sent=200 (204800 B, err=0), rx_queue=260352 B, kernel_drops=87
  [2] Shrunk to 8 KiB BEFORE reading: immediate getsockopt=16384 B, rx_queue=260352 B (delta=0), kernel_drops=87
  [2b] Sent 10 over-quota probe pkts (seq 1000..1009, err=0) BEFORE drain: rx_queue=260352 B (delta=0), kernel_drops=97 (delta=+10)
  [3] Drained pre-shrink queue: recv=113 pkts (115712 B), seq=0..112, strictly_ordered=True, contiguous_from_0=True, corrupt=0, over_quota_probes_admitted=0, rx_queue_after_drain=0 B
  [4] Re-sent same batch after drain (SO_RCVBUF still 8 KiB, rb=16384 B): sent=200 (204800 B, err=0), rx_queue_pre_drain=16128 B, new_drops=193, recv=7 pkts (7168 B), seq=0..6, strictly_ordered=True, contiguous_from_0=True, corrupt=0, rx_queue_post_drain=0 B
```
