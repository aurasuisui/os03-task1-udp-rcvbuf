# 实现说明：按套接字 UDP `SO_RCVBUF` 生效、内存限制与非破坏性缩容

> **说明范围**：逐项回答任务一要求的三项核心问题——① 原先哪段代码让设置返回成功且恒读回 `64 KiB`；② 新实现如何限制每个套接字的内存用量；③ 缩容时如何处理已排队报文与物理内存回收。
> **代码版本**：
> - `tgoskits`（基于 [`MF-B/tgoskits@ee5248cdf`](https://github.com/MF-B/tgoskits/tree/ee5248cdfa71cd0592d79fcd0d8fb7f2f6938958)）：[`aurasuisui/tgoskits@15f6dd057`](https://github.com/aurasuisui/tgoskits/commit/15f6dd057a6489455dfbb6fc21244e35053eff4a)（分支 [`task1-udp-rcvbuf`](https://github.com/aurasuisui/tgoskits/tree/task1-udp-rcvbuf) · 补丁 [patches/tgoskits-task1.patch](../patches/tgoskits-task1.patch)）
> - `smoltcp`（基于 [`MF-B/smoltcp@d02258d`](https://github.com/MF-B/smoltcp/tree/d02258d63bfc2a13da22d2bc3a6bc0d8de19ffb0)）：[`aurasuisui/smoltcp@28e84e9e9`](https://github.com/aurasuisui/smoltcp/commit/28e84e9e919b3b5b92981505e28e039b853d6de5)（分支 [`udp-dynamic-rx-budget`](https://github.com/aurasuisui/smoltcp/tree/udp-dynamic-rx-budget) · 补丁 [patches/smoltcp-dynamic-rx.patch](../patches/smoltcp-dynamic-rx.patch)）

---

## 1. 根因分析：原先哪段代码让 `setsockopt(SO_RCVBUF)` 返回成功且 `getsockopt` 恒返 64 KiB？

在基线 `MF-B/tgoskits@ee5248cdf` 中，普通 IPv4/IPv6 UDP 套接字的 `SO_RCVBUF` 静默失效由以下三处串联造成：

1. **`setsockopt` 静默返回成功（直接根因）**：
   - 系统调用层 `os/StarryOS/kernel/src/syscall/net/opt.rs:417, 882-891` 将 `(SOL_SOCKET, SO_RCVBUF)` 分发为 `SetSocketOption::ReceiveBuffer(&mut val)`，经 `ax_net::Socket::Udp` 转发至 `UdpSocket::set_option_inner`。
   - `net/ax-net/src/udp.rs:371-382` 的 `UdpSocket::set_option_inner` 仅在委托前特判了 `O::IpTos`（第 374-378 行），**没有拦截 `O::ReceiveBuffer`**，而是直接执行 `if self.general.set_option_inner(option)? { return Ok(true); }`（第 380 行）。
   - 于是请求落入 **`net/ax-net/src/general.rs:280-282`** 的 `GeneralOptions::set_option_inner`：
     ```rust
     O::SendBuffer(_) | O::ReceiveBuffer(_) => {
         // TODO(mivik): implement buffer size options
     }
     ```
     并在第 317 行返回 `Ok(true)`。**这就是应用程序申请 `8 KiB` 与 `128 KiB` 时两次 `setsockopt` 均返回 `0`（成功），但底层缓冲未发生任何改变的直接原因。**
2. **`getsockopt` 恒定读回 `64 KiB`**：
   - `GeneralOptions::get_option_inner` 不处理 `ReceiveBuffer`，返回 `Ok(false)`；随后 **`net/ax-net/src/udp.rs:354-356`** 的 `UdpSocket::get_option_inner` 将其硬编码为固定常量：
     ```rust
     O::ReceiveBuffer(size) => {
         **size = UDP_RX_BUF_LEN;
     }
     ```
   - `net/ax-net/src/consts.rs:20` 定义 `pub const UDP_RX_BUF_LEN: usize = 64 * 1024;`（`65536 B`）。
3. **底层接收环写死 `64 KiB / 256 槽`**：
   - **`net/ax-net/src/udp.rs:122-125`** `UdpSocket::new` 在全局 `SOCKET_SET` 中固定构造：
     ```rust
     smol::Socket::new(
         smol::PacketBuffer::new(vec![PacketMetadata::EMPTY; 256], vec![0; UDP_RX_BUF_LEN]),
         smol::PacketBuffer::new(vec![PacketMetadata::EMPTY; 256], vec![0; UDP_TX_BUF_LEN]),
     )
     ```
   - 既无法超过 `64 KiB` 有效载荷上限，也在小包突发（如 `500 × 128 B`）时被 `256` 个 `PacketMetadata` 槽提前截断（修改前实测恒收 `256` 包 / `32,768 B`）。

> **零回归处理**：`TcpSocket`、`RawSocket` 与 `unix::StreamTransport` 的 `set_option_inner` 仍依赖 `GeneralOptions::set_option_inner` 的兜底返回 `Ok(true)`。因此新实现**保留 `general.rs:280-282` 原样不动**，仅在 `UdpSocket::set_option_inner` 调用 `self.general.set_option_inner` **之前**（`udp.rs:384-388`）专门拦截 `O::ReceiveBuffer`，确保其他协议套接字行为零回归。

---

## 2. 架构选择与每套接字内存限制机制

### 2.1 为什么在 `smoltcp` 中新增按需预算的 `DynamicRxBuffer`

`tgoskits` 基线本身已通过根 `Cargo.toml:369` 的 `[patch.crates-io]` 使用定制版 `MF-B/smoltcp@d02258d`。该版本中 `smoltcp::socket::udp::Socket` 将 `rx_buffer`、`tx_buffer`、`rx_waker`、`tx_waker` 全部私有化，且 `PacketBuffer` 为整块预分配双环（payload 环与 metadata 环分离计数、无单包统一开销记账、回绕产生 padding 浪费）：

- 若仅在 `ax-net` 侧整对象替换 `smol::Socket`，由于无 TX 导出接口，扩/缩容或读空恢复时会**静默丢失全双工套接字 `tx_buffer` 中尚未发出的报文**，并引入 waker 重装与预分配问题；
- 若在 `ax-net` 侧用固定 `smol::Socket` 作暂存环 + 外部 `VecDeque` 并在 `Service::poll` 搬运，则要么每套接字仍常驻 `64 KiB` 暂存环（违背小档内存限制初衷），要么缩小暂存环导致破坏 `65507 B` 单包重组，且侵入 `Service::poll` 主循环并造成所有 UDP 包二次拷贝。

因此我们在 `smoltcp/src/socket/udp.rs` 中将 `Socket::rx_buffer` 抽象为内部枚举 `RxBuffer<'a>`：
- `RxBuffer::Ring(PacketBuffer<'a>)`：供既有 `Socket::new(...)` 使用，**100% 保持向后兼容**；
- `RxBuffer::Dynamic(DynamicRxBuffer)`（`#[cfg(feature = "alloc")]`，严格 `#![no_std]` 且零 `unsafe`）：供新增 `Socket::new_budgeted(rx_limit, per_packet_overhead, tx_buffer)` 使用，由 `ax-net::udp::UdpSocket::new()` 创建。

### 2.2 `SO_RCVBUF` 有效配额计算与 Linux 6.18 对齐

在 `net/ax-net/src/consts.rs:20-32` 中集中定义可审计的每套接字边界常量，在 `net/ax-net/src/udp.rs:917-929` 计算有效预算：

| 常量 / 项 | 取值 | 设计依据 |
|---|---|---|
| `UDP_RX_BUF_DEFAULT` | `65,536 B` (`64 KiB`) | 保持未显式设置 `SO_RCVBUF` 时的既有默认读回值（且按需分配，闲置 `0 B`） |
| `UDP_RX_BUF_MIN` | `2,304 B` | 严格对齐 Linux 6.18 实测下限 `SOCK_MIN_RCVBUF = 2304 B`（`req <= 1152 -> 2304`，`1153 -> 2306`） |
| `UDP_RX_BUF_MAX_REQ` | `4 MiB` (`4,194,304 B`) | 对齐 Linux `net.core.rmem_max = 4 MiB`，单套接字有效预算硬顶 `8 MiB`（`8,388,608 B`，远低于 128 MiB QEMU 堆，且安全落入 `i32` 范围） |
| `UDP_RX_PACKET_OVERHEAD` | `512 B` | 每包固定结构与分配器开销记账值 |

计算公式（`effective_udp_rx_buf_size`）：
$$\text{effective} = \max\bigl(\text{UDP\_RX\_BUF\_MIN},\; 2 \times \min(\text{requested},\; \text{UDP\_RX\_BUF\_MAX\_REQ})\bigr)$$

- 未触及上下限时严格遵循 Linux `2x` 规则：`8 KiB (8192) -> 16,384 B`、`64 KiB (65536) -> 131,072 B`、`128 KiB (131072) -> 262,144 B`。
- StarryOS 系统调用层 `os/StarryOS/kernel/src/syscall/net/opt.rs:358-370, 431` 同步新增 `conv::SockBufSize`（`(val as u32) as usize`），使负 `i32` 请求（如 `-1`）与 Linux `sock_setsockopt()` 一致回绕并钳制至上限 `8 MiB`，并清理第 431 行过时 `TODO` 注释。
- `UdpSocket::get_option_inner`（`udp.rs:358-360`）直接通过 `socket.rx_buffer_budget()` 读取该套接字独立预算；`UdpSocket::set_option_inner`（`udp.rs:384-388`）直接写入该套接字 `socket.set_rx_buffer_budget(effective)`。两项操作均仅短暂获取 `SOCKET_SET.inner` 锁，不引入额外睡眠锁，100% 遵守 `service.rs:8-57` 锁序且各套接字状态完全隔离。

### 2.3 每套接字实际内存限制的四重防护

`DynamicRxBuffer`（`smoltcp/src/socket/udp.rs:117-265`）通过四重机制将单套接字堆内存严格控制在预算内：

1. **按需分配（闲置 `0 B`）**：新建或空闲 UDP 套接字不再像原先那样立即预分配 `64 KiB + 256 × 72 B` 内存；即使申请 `128 KiB` 或 `4 MiB` 配额，在无报文排队时实际占用堆内存为 `0 B`。
2. **统一“有效载荷 + 每包固定开销”记账（防小包/0 字节洪水 OOM）**：
   - 每个入队数据报计费 $\text{cost}(L) = L + 512\text{ B}$，其中 `512 B` 覆盖 `QueuedPacket` 结构（`UdpMetadata` + `Vec<u8>` 头约 `96 B`）、`VecDeque` 2 倍扩容摊销槽（约 `192 B`）及堆分配器元信息与 slab/buddy 内碎片（约 `224 B`）。
   - `DynamicRxBuffer` 精确跟踪 `used_bytes`（累计 `cost`）与 `payload_bytes`（累计纯载荷，供 `recv_queue()` 返回）。
   - 当队列非空时（`smoltcp/src/socket/udp.rs:196-203`），严格要求 `used_bytes.checked_add(cost) <= Some(limit_bytes)`，超额立即静默丢包且不触发 `rx_waker.wake()`（避免满队列丢包唤醒风暴）。
   - 以 `8 KiB` 档（有效配额 `16,384 B`）为例：`0 B` 空包洪水最多入队 `32` 包，`128 B` 小包最多 `25` 包，`1024 B` 报文最多 `10` 包（`10,240 B`）；而 `128 KiB` 档（有效配额 `262,144 B`）可稳定排队 `170` 个 `1024 B` 报文（`174,080 B >> 64 KiB`）或 `409` 个 `128 B` 报文（突破原有 `256` 槽限制）。
3. **空队列首包放行（对齐 Linux 6.18 `__udp_enqueue_schedule_skb`）**：
   - 当队列完全为空（`self.queue.is_empty()`）时放行单个合法报文（单包本身仍受 IPv4 重组 `65,536 B` 上限约束），随后因 `used_bytes >= limit_bytes`，第二包立即触发超额拒绝。这样既对齐 Linux 实测行为，也确保 `8 KiB` 档或默认 `64 KiB` 档不会永久黑洞化单个 `65,507 B` 合法分片 UDP 报文；同时在最小档 `2304 B` 下，单个满 MTU 报文 `1472 + 512 = 1984 B <= 2304 B` 本身也完全落入预算内。
4. **无 Panic 精确内存预留（`try_reserve_exact` + `try_reserve(1)`）**：
   - 入队分配载荷使用 `buf.try_reserve_exact(payload.len())` 消除 `Vec` 2 倍扩容浪费，入队槽位使用 `self.queue.try_reserve(1)`（`smoltcp/src/socket/udp.rs:205-208`）；在物理堆耗尽时优雅丢包返回 `Err(())` 而非触发内核 OOM panic。

---

## 3. 缩容时如何处理已排队报文与物理内存回收

当套接字在队列中已积压大量报文（例如 `128 KiB` 档已排队 `80 × 1024 B = 80 KiB` 或满载 `170 × 1024 B = 170 KiB`，均远超 `8 KiB` 档）时调用 `setsockopt(SO_RCVBUF, 8192)`，处理流程严格对齐 Linux 非破坏性缩容语义：

1. **逻辑配额 `O(1)` 立即生效**：
   - `set_rx_buffer_budget(16384)`（`smoltcp/src/socket/udp.rs:185-191`）在 `SOCKET_SET.inner` 锁内原地更新 `self.limit_bytes = 16384` 并清空 `last_recv`。
   - 后续 `getsockopt(SO_RCVBUF)` **立即读回 `16,384 B`**；底层 `smol::Socket` 对象、`tx_buffer` 在途发包与已注册的 `rx_waker`/`tx_waker` 全部保持原样零扰动。
2. **已入队旧报文零丢弃、原序原内容保留**：
   - 不对 `self.queue` 做任何截断、丢弃或搬迁；缩容前已入队的全部报文（包括完整 `payload` 与 `UdpMetadata` 中的源端 `endpoint`、`local_address`、`PacketMeta` / `IP_RECVTOS`）仍按原 FIFO 顺序留在队列中，待应用调用 `try_recv()` 时逐包原序、原内容读出。
3. **超额期间新到达报文立即按新上限拒绝**：
   - 缩容后 `used_bytes`（例如 `122,880 B` 或 `261,120 B`）仍大于新 `limit_bytes`（`16,384 B`），且 `!queue.is_empty()`。
   - 此时 `Socket::process()` 中每次入队检查 `used_bytes + cost <= 16384` 均立即失败并丢弃新包（实测读前补发 `10` 个探测包 `seq 1000..1009`，`10/10` 被拒绝、`probes_leaked == 0`），不会混入或覆盖旧队列。
4. **逐包即时释放载荷 + `VecDeque` 槽数组延迟迟滞收缩**：
   - `UdpSocket::try_recv`（`net/ax-net/src/udp.rs:749-753`）对 `RecvFlags::PEEK` 保持 `socket.peek()` 零拷贝借用，对常规读取改用新增 **`socket.recv_with(deliver)`**（`smoltcp/src/socket/udp.rs:757-788`）。每读出一包，出队的 `QueuedPacket` 经 `deliver` 拷贝到用户缓冲区后即在 `recv_with` 末尾**显式 `drop(packet)` 立即释放其 `Vec<u8>` 堆内存**，并扣减 `used_bytes` 与 `payload_bytes`（绝不留存 `last_recv` 残留）。
   - 对于 `VecDeque<QueuedPacket>` 自身的槽数组，在 `maybe_shrink_queue_backing()`（`smoltcp/src/socket/udp.rs:248-259`）采用迟滞收缩策略兼顾内存回收与稳态性能：
     - **读空归零**：当 `queue.is_empty()` 且 `queue.capacity() > 0` 时调用 `queue.shrink_to_fit()`，将槽数组物理内存完全归还分配器；
     - **低水位阶梯收缩**：当 `queue.capacity() > 64 && queue.len() * 4 <= queue.capacity()` 时，收缩至 `(queue.len() * 2).max(16)`，防止从大档缩容后半满状态长期霸占大槽数组，也避免在临界点反复扩缩抖动。
   - 当队列读空（或 `used_bytes` 降至允许新包入队的新水位以下）后，再次发送同一批报文即完全受新的 `8 KiB` 配额约束（实测重发 `80 × 1024 B` / `200 × 1024 B` 均精确只收 `10` 包 / `10,240 B`，与新建 `8 KiB` 套接字一致）。

---

## 4. 代码改动总览

| 仓库与提交 | 文件 | 修改摘要 |
|---|---|---|
| [`aurasuisui/smoltcp@28e84e9e9`](https://github.com/aurasuisui/smoltcp/commit/28e84e9e919b3b5b92981505e28e039b853d6de5) | `src/socket/udp.rs`（`+826 / -16`） | 新增 `QueuedPacket`、`DynamicRxBuffer`、`RxBuffer<'a>`、`Socket::new_budgeted`、`set_rx_buffer_budget`、`rx_buffer_budget`、`rx_buffer_used`、`recv_with`；保留 `Socket::new` 完全兼容；仅成功入队唤醒 `rx_waker`；新增 7 项单元测试。 |
| [`aurasuisui/tgoskits@15f6dd057`](https://github.com/aurasuisui/tgoskits/commit/15f6dd057a6489455dfbb6fc21244e35053eff4a) | `Cargo.toml`（L369）、`Cargo.lock`（L7883） | 仅将 `[patch.crates-io] smoltcp` 1 行锁定至公开可复现 commit `28e84e9e919b3b5b92981505e28e039b853d6de5`。 |
| `aurasuisui/tgoskits` | `net/ax-net/src/consts.rs`（L20-32） | 定义 `UDP_RX_BUF_DEFAULT`、`UDP_RX_BUF_MIN = 2304`、`UDP_RX_BUF_MAX_REQ = 4 MiB`、`UDP_RX_PACKET_OVERHEAD = 512`。 |
| `aurasuisui/tgoskits` | `net/ax-net/src/udp.rs` | `UdpSocket::new` 切换 `new_budgeted`；`get_option_inner` 读 `rx_buffer_budget()`；`set_option_inner` 先于 `general` 拦截 `ReceiveBuffer` 并调用 `effective_udp_rx_buf_size`；`try_recv` 常规路径改用 `recv_with` 即时释内存；挂载测试模块 `udp_rcvbuf_tests`。 |
| `aurasuisui/tgoskits` | `net/ax-net/src/udp_rcvbuf_tests.rs`（新增） | 新增 8 项单元与 FIFO 内存以太网网卡回归测试，覆盖场景 1 边界与双套接字独立性、场景 2 `200×1024 B` & `200/500×128 B` 批量收包（突破 64 KiB 与 256 槽）、场景 3 3A/3B 缩容保序与超额拒收、扩容保序、0 字节/小包开销防护、空队列 `65507 B` 大包及 `PEEK`/`TRUNCATE`/`SHUT_RD`/`IP_RECVTOS` 零回归。 |
| `aurasuisui/tgoskits` | `os/StarryOS/kernel/src/syscall/net/opt.rs` | 新增 `conv::SockBufSize` 对齐 Linux 负值回绕上限语义，更新 `SO_RCVBUF` 分发项（L431）并清理过时 `TODO` 注释及补充单测断言。 |
