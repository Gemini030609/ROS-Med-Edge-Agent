# 固定大小 PCM 音频帧 —— 专为 Loaned Messages 零拷贝优化
# 固定数组 int16[32000] 意味着:
#   - 序列化后大小固定 (~64KB), Fast-DDS SHM 可预分配精确空间
#   - borrow_loaned_message() 借出的 buffer 直接就是这块空间
#   - take_loaned_message() 拿到的指针直接指向共享内存
#   - 绕过所有 std::vector 堆分配和 memcpy
int16[32000] pcm_data         # 2秒 @ 16kHz (64000 bytes)
int32 sample_rate              # 采样率
int32 channels                 # 声道数
int32 actual_size              # 实际有效采样数 (≤32000)
int64 timestamp_ns             # 采集时间戳
