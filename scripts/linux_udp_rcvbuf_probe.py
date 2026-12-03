#!/usr/bin/env python3
"""Linux loopback (127.0.0.1) empirical probe for IPv4 UDP SO_RCVBUF behavior.

Covers Task 1 verification scenarios:
  - Kernel sysctl baseline (rmem_default, rmem_max, udp_rmem_min, etc.)
  - Scenario 1: Per-socket SO_RCVBUF readback, isolation (8 KiB vs 128 KiB),
                and boundary / clamping / 2x doubling rules.
  - Scenario 2: Batch numbered datagrams read ONLY after sending finishes
                (1024 B payloads & 128 B small payloads, plus /proc/net/udp
                sk_rmem_alloc & drops inspection).
  - Scenario 3: Shrinking SO_RCVBUF (128 KiB -> 8 KiB) while queued payload
                exceeds the 8 KiB tier (and > 64 KiB): verifying immediate
                readback, over-quota admission rejection, intact ordered drain
                of already-queued packets, and post-drain enforcement of the
                8 KiB capacity on a repeated batch.
"""

from __future__ import annotations

import errno
import os
import platform
import socket
import struct
import sys
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

LOOPBACK = "127.0.0.1"
MAGIC = 0x55445031  # "UDP1"
HEADER_FMT = ">II"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
TAIL_FMT = ">I"
TAIL_SIZE = struct.calcsize(TAIL_FMT)

SETTLE_DELAY_SEC = 0.05
POST_DRAIN_CHECK_SEC = 0.01


def read_proc_file(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError as exc:
        return f"<error: {exc}>"


def read_proc_net_udp(port: int) -> Optional[Tuple[int, int, int]]:
    """Return (tx_queue_bytes, rx_queue_bytes, drops) for 127.0.0.1:<port>."""
    target_local = f"0100007F:{port:04X}"
    try:
        with open("/proc/net/udp", "r", encoding="utf-8") as f:
            next(f)  # skip header
            for line in f:
                parts = line.split()
                if len(parts) >= 13 and parts[1].upper() == target_local:
                    tx_hex, rx_hex = parts[4].split(":")
                    return int(tx_hex, 16), int(rx_hex, 16), int(parts[12])
    except OSError:
        return None
    return None


def make_udp_socket(bind_loopback: bool = True) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if bind_loopback:
        sock.bind((LOOPBACK, 0))
    return sock


def set_rcvbuf_i32(sock: socket.socket, value: int) -> None:
    """Call setsockopt(SOL_SOCKET, SO_RCVBUF) with explicit C int32 payload."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, struct.pack("i", value))


def get_rcvbuf(sock: socket.socket) -> int:
    return sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)


def build_packet(seq: int, payload_size: int) -> bytes:
    assert payload_size >= HEADER_SIZE + TAIL_SIZE
    body_len = payload_size - HEADER_SIZE - TAIL_SIZE
    header = struct.pack(HEADER_FMT, seq, MAGIC)
    body = bytes(((seq * 13 + i) & 0xFF) for i in range(body_len))
    tail = struct.pack(TAIL_FMT, (~seq) & 0xFFFFFFFF)
    pkt = header + body + tail
    assert len(pkt) == payload_size
    return pkt


def verify_packet(data: bytes, expected_size: int) -> Tuple[bool, Optional[int]]:
    if len(data) != expected_size:
        return False, None
    seq, magic = struct.unpack_from(HEADER_FMT, data, 0)
    if magic != MAGIC:
        return False, None
    (tail_val,) = struct.unpack_from(TAIL_FMT, data, expected_size - TAIL_SIZE)
    if tail_val != ((~seq) & 0xFFFFFFFF):
        return False, seq
    expected = build_packet(seq, expected_size)
    return data == expected, seq


def send_batch(
    tx: socket.socket,
    dst: Tuple[str, int],
    packets: List[bytes],
) -> Tuple[int, int, int]:
    sent_pkts = 0
    sent_bytes = 0
    send_errors = 0
    for pkt in packets:
        try:
            n = tx.sendto(pkt, dst)
            sent_pkts += 1
            sent_bytes += n
        except OSError:
            send_errors += 1
    return sent_pkts, sent_bytes, send_errors


def drain_socket(rx: socket.socket, expected_size: int) -> Tuple[List[int], int, int]:
    """Drain all queued datagrams without blocking; return (seqs, total_bytes, corrupt_count)."""
    rx.setblocking(False)
    seqs: List[int] = []
    total_bytes = 0
    corrupt = 0

    def _drain_once() -> None:
        nonlocal total_bytes, corrupt
        while True:
            try:
                data = rx.recv(max(65535, expected_size + 64))
            except BlockingIOError:
                break
            total_bytes += len(data)
            ok, seq = verify_packet(data, expected_size)
            if ok and seq is not None:
                seqs.append(seq)
            else:
                corrupt += 1

    _drain_once()
    time.sleep(POST_DRAIN_CHECK_SEC)
    _drain_once()
    return seqs, total_bytes, corrupt


@dataclass
class BatchResult:
    req_rcvbuf: int
    readback_rcvbuf: int
    sent_pkts: int
    sent_bytes: int
    send_errors: int
    rx_queue_pre_drain: int
    drops_pre_drain: int
    recv_pkts: int
    recv_bytes: int
    corrupt_pkts: int
    first_seq: Optional[int]
    last_seq: Optional[int]
    strictly_increasing: bool
    contiguous_from_0: bool
    rx_queue_post_drain: int

    @property
    def avg_truesize(self) -> Optional[float]:
        if self.recv_pkts == 0:
            return None
        return self.rx_queue_pre_drain / self.recv_pkts


def run_batch_experiment(
    req_rcvbuf: int,
    num_pkts: int,
    payload_size: int,
    packets: List[bytes],
) -> BatchResult:
    rx = make_udp_socket(bind_loopback=True)
    tx = make_udp_socket(bind_loopback=False)
    try:
        set_rcvbuf_i32(rx, req_rcvbuf)
        readback = get_rcvbuf(rx)
        dst = rx.getsockname()
        port = dst[1]

        sent_pkts, sent_bytes, send_errors = send_batch(tx, dst, packets)
        time.sleep(SETTLE_DELAY_SEC)

        pre_stat = read_proc_net_udp(port)
        rx_q_pre = pre_stat[1] if pre_stat is not None else -1
        drops_pre = pre_stat[2] if pre_stat is not None else -1

        seqs, recv_bytes, corrupt = drain_socket(rx, payload_size)

        post_stat = read_proc_net_udp(port)
        rx_q_post = post_stat[1] if post_stat is not None else -1

        strictly_inc = all(seqs[i] < seqs[i + 1] for i in range(len(seqs) - 1))
        contig_0 = seqs == list(range(len(seqs)))

        return BatchResult(
            req_rcvbuf=req_rcvbuf,
            readback_rcvbuf=readback,
            sent_pkts=sent_pkts,
            sent_bytes=sent_bytes,
            send_errors=send_errors,
            rx_queue_pre_drain=rx_q_pre,
            drops_pre_drain=drops_pre,
            recv_pkts=len(seqs),
            recv_bytes=recv_bytes,
            corrupt_pkts=corrupt,
            first_seq=seqs[0] if seqs else None,
            last_seq=seqs[-1] if seqs else None,
            strictly_increasing=strictly_inc,
            contiguous_from_0=contig_0,
            rx_queue_post_drain=rx_q_post,
        )
    finally:
        rx.close()
        tx.close()


def section_0_env() -> Tuple[int, int]:
    print("=== SECTION 0: ENVIRONMENT & SYSCTL BASELINE ===")
    u = os.uname()
    print(f"kernel_release : {u.release}")
    print(f"uname_full     : {u.sysname} {u.nodename} {u.release} {u.version} {u.machine}")
    print(f"python_version : {platform.python_version()}")

    sysctls = [
        "/proc/sys/net/core/rmem_default",
        "/proc/sys/net/core/rmem_max",
        "/proc/sys/net/core/wmem_default",
        "/proc/sys/net/core/wmem_max",
        "/proc/sys/net/ipv4/udp_rmem_min",
        "/proc/sys/net/ipv4/udp_mem",
    ]
    vals = {}
    for path in sysctls:
        v = read_proc_file(path)
        vals[path] = v
        print(f"{path} = {v}")
    print()
    rmem_default = int(vals["/proc/sys/net/core/rmem_default"])
    rmem_max = int(vals["/proc/sys/net/core/rmem_max"])
    return rmem_default, rmem_max


def section_1_readback_isolation_and_bounds(rmem_default: int, rmem_max: int) -> None:
    print("=== SECTION 1: SCENARIO 1 — PER-SOCKET SO_RCVBUF READBACK, ISOLATION & BOUNDS ===")

    # 1A. Two-socket isolation
    print("-- 1A. Two-Socket Isolation (8 KiB vs 128 KiB) --")
    sock_a = make_udp_socket(bind_loopback=True)
    sock_b = make_udp_socket(bind_loopback=True)
    try:
        def_a = get_rcvbuf(sock_a)
        def_b = get_rcvbuf(sock_b)
        print(f"Initial default  : sock_A={def_a} B, sock_B={def_b} B (rmem_default={rmem_default})")

        set_rcvbuf_i32(sock_a, 8192)
        set_rcvbuf_i32(sock_b, 131072)
        rb_a1 = get_rcvbuf(sock_a)
        rb_b1 = get_rcvbuf(sock_b)
        print(f"Set A=8192, B=131072 : sock_A={rb_a1} B, sock_B={rb_b1} B")

        set_rcvbuf_i32(sock_a, 16384)
        rb_a2 = get_rcvbuf(sock_a)
        rb_b2 = get_rcvbuf(sock_b)
        print(f"Change A->16384      : sock_A={rb_a2} B, sock_B={rb_b2} B (B_unchanged={rb_b2 == rb_b1})")

        set_rcvbuf_i32(sock_a, 8192)
        rb_a3 = get_rcvbuf(sock_a)
        rb_b3 = get_rcvbuf(sock_b)
        print(f"Revert A->8192       : sock_A={rb_a3} B, sock_B={rb_b3} B (B_unchanged={rb_b3 == rb_b1})")

        set_rcvbuf_i32(sock_b, 65536)
        rb_a4 = get_rcvbuf(sock_a)
        rb_b4 = get_rcvbuf(sock_b)
        print(f"Change B->65536      : sock_A={rb_a4} B, sock_B={rb_b4} B (A_unchanged={rb_a4 == rb_a3})")

        set_rcvbuf_i32(sock_b, 131072)
        rb_a5 = get_rcvbuf(sock_a)
        rb_b5 = get_rcvbuf(sock_b)
        print(f"Revert B->131072     : sock_A={rb_a5} B, sock_B={rb_b5} B (A_unchanged={rb_a5 == rb_a3})")
    finally:
        sock_a.close()
        sock_b.close()

    # 1B. Boundary & clamp probing
    print()
    print("-- 1B. Boundary, Clamp, Doubling & Negative Value Probing --")
    probe_values = [
        -2147483648,
        -1024,
        -1,
        0,
        1,
        1024,
        1151,
        1152,
        1153,
        2048,
        2304,
        4096,
        8192,
        16384,
        32768,
        65536,
        131072,
        262144,
        1048576,
        rmem_max - 1,
        rmem_max,
        rmem_max + 1,
        rmem_max * 2,
        0x7FFFFFFF,
    ]
    print(f"{'requested_i32':>14} | {'status':>10} | {'readback_B':>12} | {'ratio_vs_req':>14}")
    print("-" * 60)
    for req in probe_values:
        s = make_udp_socket(bind_loopback=False)
        try:
            try:
                set_rcvbuf_i32(s, req)
                rb = get_rcvbuf(s)
                ratio = f"{rb / req:.4f}x" if req > 0 else "N/A"
                print(f"{req:>14d} | {'OK':>10} | {rb:>12d} | {ratio:>14}")
            except OSError as exc:
                err_name = errno.errorcode.get(exc.errno, str(exc.errno))
                rb = get_rcvbuf(s)
                print(f"{req:>14d} | {err_name:>10} | {rb:>12d} | {'(unchanged)':>14}")
        finally:
            s.close()

    # Exact lower-clamp knee probe (find smallest req > 0 whose readback > readback(0))
    s = make_udp_socket(bind_loopback=False)
    try:
        set_rcvbuf_i32(s, 0)
        min_rb = get_rcvbuf(s)
        lo, hi = 0, 8192
        while lo < hi:
            mid = (lo + hi) // 2
            set_rcvbuf_i32(s, mid)
            if get_rcvbuf(s) > min_rb:
                hi = mid
            else:
                lo = mid + 1
        set_rcvbuf_i32(s, lo - 1)
        rb_prev = get_rcvbuf(s)
        set_rcvbuf_i32(s, lo)
        rb_knee = get_rcvbuf(s)
        print()
        print(
            f"Lower clamp exact knee: SOCK_MIN_RCVBUF={min_rb} B; "
            f"req={lo - 1} -> {rb_prev} B, req={lo} -> {rb_knee} B (2*{lo}={2*lo})"
        )
    finally:
        s.close()
    print()


def format_batch_result(label: str, res: BatchResult) -> str:
    ts = f"{res.avg_truesize:.1f}" if res.avg_truesize is not None else "N/A"
    return (
        f"{label:<22} | req={res.req_rcvbuf:>7d} | rb={res.readback_rcvbuf:>7d} | "
        f"sent={res.sent_pkts:>3d} ({res.sent_bytes:>6d} B, err={res.send_errors}) | "
        f"recv={res.recv_pkts:>3d} ({res.recv_bytes:>6d} B) | "
        f"seq={res.first_seq}..{res.last_seq} | "
        f"rxq_pre={res.rx_queue_pre_drain:>7d} B | drops={res.drops_pre_drain:>3d} | "
        f"avg_truesize={ts:>6} B | "
        f"ord={res.strictly_increasing} contig0={res.contiguous_from_0} corrupt={res.corrupt_pkts} "
        f"rxq_post={res.rx_queue_post_drain}"
    )


def section_2_batch_capacity() -> None:
    print("=== SECTION 2: SCENARIO 2 — BATCH NUMBERED DATAGRAMS (READ AFTER SEND FINISHES) ===")

    # 2A. 200 x 1024 B across 8 KiB, 64 KiB (ref), 128 KiB (3 trials each for stability check)
    pkts_200x1024 = [build_packet(i, 1024) for i in range(200)]
    print("-- 2A. Batch 200 x 1024 B (204,800 B total sent) --")
    for tier_name, req in [("8 KiB", 8192), ("64 KiB (ref)", 65536), ("128 KiB", 131072)]:
        for trial in range(1, 4):
            res = run_batch_experiment(req, 200, 1024, pkts_200x1024)
            print(format_batch_result(f"{tier_name} trial {trial}", res))
    print()

    # 2B. Small-packet batch: 200 x 128 B
    pkts_200x128 = [build_packet(i, 128) for i in range(200)]
    print("-- 2B. Batch 200 x 128 B (25,600 B total sent — sk_buff overhead probe) --")
    for tier_name, req in [("8 KiB", 8192), ("64 KiB (ref)", 65536), ("128 KiB", 131072)]:
        res = run_batch_experiment(req, 200, 128, pkts_200x128)
        print(format_batch_result(f"{tier_name} 200x128", res))
    print()

    # 2C. Larger small-packet burst: 500 x 128 B (to saturate 128 KiB with small packets too)
    pkts_500x128 = [build_packet(i, 128) for i in range(500)]
    print("-- 2C. Batch 500 x 128 B (64,000 B total sent — saturate all tiers with small pkts) --")
    for tier_name, req in [("8 KiB", 8192), ("64 KiB (ref)", 65536), ("128 KiB", 131072)]:
        res = run_batch_experiment(req, 500, 128, pkts_500x128)
        print(format_batch_result(f"{tier_name} 500x128", res))
    print()


def run_shrink_case(
    case_name: str,
    batch_count: int,
    payload_size: int,
    probe_over_quota: bool,
) -> None:
    print(f"-- {case_name}: initial 128 KiB, send {batch_count} x {payload_size} B, shrink -> 8 KiB --")
    packets = [build_packet(i, payload_size) for i in range(batch_count)]
    rx = make_udp_socket(bind_loopback=True)
    tx = make_udp_socket(bind_loopback=False)
    try:
        set_rcvbuf_i32(rx, 131072)
        rb_before = get_rcvbuf(rx)
        dst = rx.getsockname()
        port = dst[1]

        # Step 1: Fill on 128 KiB tier without reading
        s1_pkts, s1_bytes, s1_err = send_batch(tx, dst, packets)
        time.sleep(SETTLE_DELAY_SEC)
        stat_before_shrink = read_proc_net_udp(port)
        rxq_before_shrink = stat_before_shrink[1] if stat_before_shrink else -1
        drops_before_shrink = stat_before_shrink[2] if stat_before_shrink else -1
        print(
            f"  [1] Filled at 128 KiB (rb={rb_before} B): sent={s1_pkts} ({s1_bytes} B, err={s1_err}), "
            f"rx_queue={rxq_before_shrink} B, kernel_drops={drops_before_shrink}"
        )

        # Step 2: Shrink BEFORE draining
        set_rcvbuf_i32(rx, 8192)
        rb_after_shrink = get_rcvbuf(rx)
        stat_after_shrink = read_proc_net_udp(port)
        rxq_after_shrink = stat_after_shrink[1] if stat_after_shrink else -1
        drops_after_shrink = stat_after_shrink[2] if stat_after_shrink else -1
        print(
            f"  [2] Shrunk to 8 KiB BEFORE reading: immediate getsockopt={rb_after_shrink} B, "
            f"rx_queue={rxq_after_shrink} B (delta={rxq_after_shrink - rxq_before_shrink}), "
            f"kernel_drops={drops_after_shrink}"
        )

        # Optional Step 2b: Probe admission of NEW packets while still over new quota
        probe_seqs_sent: List[int] = []
        if probe_over_quota:
            probe_seqs_sent = list(range(1000, 1010))
            probe_pkts = [build_packet(s, payload_size) for s in probe_seqs_sent]
            p_sent, _, p_err = send_batch(tx, dst, probe_pkts)
            time.sleep(SETTLE_DELAY_SEC)
            stat_after_probe = read_proc_net_udp(port)
            rxq_after_probe = stat_after_probe[1] if stat_after_probe else -1
            drops_after_probe = stat_after_probe[2] if stat_after_probe else -1
            print(
                f"  [2b] Sent {p_sent} over-quota probe pkts (seq 1000..1009, err={p_err}) BEFORE drain: "
                f"rx_queue={rxq_after_probe} B (delta={rxq_after_probe - rxq_after_shrink}), "
                f"kernel_drops={drops_after_probe} (delta=+{drops_after_probe - drops_after_shrink})"
            )

        # Step 3: Drain previously queued packets
        seqs1, bytes1, corrupt1 = drain_socket(rx, payload_size)
        stat_after_drain1 = read_proc_net_udp(port)
        rxq_after_drain1 = stat_after_drain1[1] if stat_after_drain1 else -1
        pre_shrink_seqs = [s for s in seqs1 if s < 1000]
        probe_admitted = [s for s in seqs1 if s >= 1000]
        ord1 = all(pre_shrink_seqs[i] < pre_shrink_seqs[i + 1] for i in range(len(pre_shrink_seqs) - 1))
        contig1 = pre_shrink_seqs == list(range(len(pre_shrink_seqs)))
        print(
            f"  [3] Drained pre-shrink queue: recv={len(pre_shrink_seqs)} pkts ({bytes1} B), "
            f"seq={pre_shrink_seqs[0] if pre_shrink_seqs else None}..{pre_shrink_seqs[-1] if pre_shrink_seqs else None}, "
            f"strictly_ordered={ord1}, contiguous_from_0={contig1}, corrupt={corrupt1}, "
            f"over_quota_probes_admitted={len(probe_admitted)}, rx_queue_after_drain={rxq_after_drain1} B"
        )

        # Step 4: Re-send exact same batch after draining empty
        stat_pre_resend = read_proc_net_udp(port)
        drops_pre_resend = stat_pre_resend[2] if stat_pre_resend else -1
        s2_pkts, s2_bytes, s2_err = send_batch(tx, dst, packets)
        time.sleep(SETTLE_DELAY_SEC)
        stat_post_resend = read_proc_net_udp(port)
        rxq_post_resend = stat_post_resend[1] if stat_post_resend else -1
        drops_post_resend = stat_post_resend[2] if stat_post_resend else -1

        seqs2, bytes2, corrupt2 = drain_socket(rx, payload_size)
        stat_final = read_proc_net_udp(port)
        rxq_final = stat_final[1] if stat_final else -1
        ord2 = all(seqs2[i] < seqs2[i + 1] for i in range(len(seqs2) - 1))
        contig2 = seqs2 == list(range(len(seqs2)))
        print(
            f"  [4] Re-sent same batch after drain (SO_RCVBUF still 8 KiB, rb={get_rcvbuf(rx)} B): "
            f"sent={s2_pkts} ({s2_bytes} B, err={s2_err}), "
            f"rx_queue_pre_drain={rxq_post_resend} B, new_drops={drops_post_resend - drops_pre_resend}, "
            f"recv={len(seqs2)} pkts ({bytes2} B), "
            f"seq={seqs2[0] if seqs2 else None}..{seqs2[-1] if seqs2 else None}, "
            f"strictly_ordered={ord2}, contiguous_from_0={contig2}, corrupt={corrupt2}, "
            f"rx_queue_post_drain={rxq_final} B"
        )
    finally:
        rx.close()
        tx.close()
    print()


def section_3_shrink() -> None:
    print("=== SECTION 3: SCENARIO 3 — SHRINK WHILE QUEUED PAYLOAD > SMALL TIER ===")
    # 3A: Clean zero-drop pre-fill of 80 x 1024 B = 81,920 B (> 64 KiB and >> 8 KiB tier)
    run_shrink_case("3A (clean 80 KiB queued, no extra probes)", 80, 1024, probe_over_quota=False)
    # 3B: Full 200 x 1024 B batch (same as Scenario 2) + over-quota probe packets before drain
    run_shrink_case("3B (200 x 1024 B batch + over-quota admission probe)", 200, 1024, probe_over_quota=True)


def main() -> int:
    rmem_default, rmem_max = section_0_env()
    section_1_readback_isolation_and_bounds(rmem_default, rmem_max)
    section_2_batch_capacity()
    section_3_shrink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
