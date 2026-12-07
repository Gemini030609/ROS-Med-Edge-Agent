#!/usr/bin/env python3
"""
test_zero_copy_bridge.py — 验证 C++ → Python numpy 零拷贝桥梁

测试内容:
  1. ZeroCopyBuffer 创建/销毁
  2. produce() → consume_as_numpy() 数据完整性
  3. OWNDATA=False 验证 (numpy 不自有数据 — 零拷贝)
  4. 多帧环缓冲区 (ring buffer) 测试
  5. GC 安全: 销毁 buffer 后 numpy 仍可访问
  6. 超时返回 None 的测试

依赖:
  med_agent_cpp (需要先 colcon build && source install/setup.bash)
"""

import gc
import unittest
import numpy as np

try:
    from med_agent_cpp import ZeroCopyBuffer
except ModuleNotFoundError as exc:
    if exc.name == "med_agent_cpp":
        raise unittest.SkipTest(
            "med_agent_cpp extension is not built in this Python environment; "
            "build the med_agent_cpp ROS package before running zero-copy tests"
        ) from exc
    raise


def test_basic_write_read():
    """写入 1000 个 int16 samples, 验证读取一致"""
    buf = ZeroCopyBuffer(max_frames=4)
    src = np.arange(1000, dtype=np.int16)
    buf.produce(src)

    result = buf.consume_as_numpy(timeout_ms=500)
    assert result is not None, "no data received"
    assert result.shape == (1000,), f"wrong shape: {result.shape}"
    assert result[0] == 0 and result[-1] == 999, "data corrupted"
    print("[PASS] basic_write_read")


def test_zero_copy_proof():
    """OWNDATA=False 证明 numpy array 没有拷贝数据"""
    buf = ZeroCopyBuffer(max_frames=2)
    buf.produce(np.arange(100, dtype=np.int16))
    result = buf.consume_as_numpy()
    owns = result.flags["OWNDATA"]  # True=numpy allocated, False=external
    assert not owns, f"expected OWNDATA=False (zero-copy), got {owns}"
    print("[PASS] zero_copy_proof (OWNDATA=False)")


def test_ring_buffer_overflow():
    """环缓冲区只有 2 slot, 写入 5 帧后只能读最新的 2 帧"""
    buf = ZeroCopyBuffer(max_frames=2)
    for i in range(5):
        buf.produce(np.arange(i * 10, i * 10 + 10, dtype=np.int16))

    assert buf.queue_size == 2, f"expected 2, got {buf.queue_size}"

    a1 = buf.consume_as_numpy()
    a2 = buf.consume_as_numpy()
    # Overflow retains the two newest frames and playback consumes them FIFO.
    vals = [a1[0], a2[0]]
    assert vals == [30, 40], f"unexpected frame order: {a1[0]}, {a2[0]}"
    print("[PASS] ring_buffer_overflow")


def test_timeout():
    """消费空队列应超时返回 None"""
    buf = ZeroCopyBuffer(max_frames=2)
    result = buf.consume_as_numpy(timeout_ms=100)
    assert result is None, f"expected None, got {type(result)}"
    print("[PASS] timeout")


def test_lifecycle_safety():
    """销毁 buffer 后 numpy array 仍可安全访问"""
    buf = ZeroCopyBuffer(max_frames=2)
    buf.produce(np.array([42, 43, 44], dtype=np.int16))
    result = buf.consume_as_numpy()

    del buf
    gc.collect()

    # result 虽然依赖的 buffer 已销毁, 但其 capsule 持有 shared_ptr,
    # 数据不会被释放. 所以可以安全访问.
    assert result[0] == 42
    assert result[2] == 44
    print("[PASS] lifecycle_safety (buffer destroyed, array still valid)")
    del result
    gc.collect()


def test_stats():
    """验证 produced/consumed 计数器"""
    buf = ZeroCopyBuffer(max_frames=4)
    buf.produce(np.arange(100, dtype=np.int16))
    buf.produce(np.arange(200, dtype=np.int16))
    assert buf.produced_count == 2
    buf.consume_as_numpy()
    assert buf.consumed_count == 1
    buf.consume_as_numpy()
    assert buf.consumed_count == 2
    print("[PASS] stats (produced=2, consumed=2)")


if __name__ == "__main__":
    test_basic_write_read()
    test_zero_copy_proof()
    test_ring_buffer_overflow()
    test_timeout()
    test_lifecycle_safety()
    test_stats()
    print("\n========================================")
    print("ALL TESTS PASSED — ZeroCopyBridge Works!")
    print("========================================")
    print("\nKey takeaway:")
    print("  numpy OWNDATA=False → array's buffer IS C++ memory")
    print("  capsule destructor releases data when Python GC runs")
    print("  No segfaults — lifecycle management is correct")
