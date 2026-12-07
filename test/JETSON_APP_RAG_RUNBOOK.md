# Jetson 应用 RAG/知识图谱配对实验

本实验只使用普通用户权限和临时目录，不修改活动知识库、ROS 配置或模型文件。以下命令中的 `<JETSON_IP>` 替换为设备当前 IP。

## 1. 只读核对设备

```bash
ssh jetson@<JETSON_IP> 'hostname; uname -m; printf "ROS_HOME=%s\n" "${ROS_HOME:-$HOME/.ros}"; find "${ROS_HOME:-$HOME/.ros}/med_agent_runtime/rag_active" -maxdepth 2 -type f -o -type l 2>/dev/null | sort; find "$HOME/Desktop/med-agent_ws/src/med_agent/knowledge_base" -maxdepth 1 -type f -printf "%f\n" 2>/dev/null | sort'
```

确认结果中包含 `aarch64`。如果存在活动知识库，实验必须使用活动目录中的 `documents` 和同目录的 `medical_graph.json`。活动目录没有图谱时，应记录为图谱未启用。

## 2. 传输脚本和输入

在设备上准备临时目录。

```bash
ssh jetson@<JETSON_IP> 'mkdir -p /tmp/med-agent-app-rag'
```

从 Windows 工作区传输脚本和输入。

```bash
scp test/run_jetson_app_rag_generation.py \
    test/run_app_graph_retrieval.py \
    test/run_app_retrieval_ablation.py \
    test/cascade_medical_benchmark_v2.json \
    jetson@<JETSON_IP>:/tmp/med-agent-app-rag/
```

## 3. 启动模型服务

在 Jetson 已有的 `llama-server` 目录启动服务，模型路径和实际参数必须写入结果元数据。示例命令如下。

```bash
./llama-server -m "$HOME/Desktop/models/medgemma1.5-4B-Q4_K_S/<MODEL>.gguf" \
  -ngl 99 -c 2048 -t 4 --port 18080
```

不要在实验记录中把示例模型名当成实际模型名。服务启动后仅在设备本机检查。

```bash
curl -fsS http://127.0.0.1:18080/health
```

## 4. 建立临时 SSH 隧道

在 Windows 单独终端执行并保持运行。

```powershell
ssh -N -L 18080:127.0.0.1:18080 jetson@<JETSON_IP>
```

## 5. 运行三条件配对实验

活动知识库目录通过 `--kb-dir` 传入。若设备存在活动目录，应使用活动目录中的 `documents`。脚本会复制该目录到临时目录再建索引。

```bash
python3 /tmp/med-agent-app-rag/run_jetson_app_rag_generation.py \
  --kb-dir "$HOME/.ros/med_agent_runtime/rag_active/documents" \
  --dataset /tmp/med-agent-app-rag/cascade_medical_benchmark_v2.json \
  --output /tmp/med-agent-app-rag/jetson_app_rag_generation.json \
  --model '<实际 GGUF 文件名>' \
  --server-config '-ngl 99 -c 2048 -t 4 --port 18080' \
  --endpoint http://127.0.0.1:18080/v1/chat/completions \
  --backend auto --top-k 3 --max-tokens 220
```

该脚本会对 15 道文档题和 15 道应用图谱题分别运行无检索、文档 RAG、RAG+图谱三种条件，并保存逐题回答、上下文哈希、检索命中、截断和延迟。

## 6. 回传结果

```bash
scp jetson@<JETSON_IP>:/tmp/med-agent-app-rag/jetson_app_rag_generation.json test/
scp jetson@<JETSON_IP>:/tmp/med-agent-app-rag/jetson_app_rag_generation.jsonl test/
```

结果必须同时核对 `hostname`、`architecture`、数据集 SHA-256、知识库文件哈希、图谱哈希、模型文件名和服务参数。字面任务通过率只能作为受限任务判分，不能写成医学准确率。

## 7. 构建后零拷贝检查

如果本次设备工作区已经构建 `med_agent_cpp`，在设备上加载 ROS 工作区后运行：

```bash
cd "$HOME/Desktop/med-agent_ws"
source install/setup.bash
python3 -m unittest discover -s test -p 'test_zero_copy_bridge.py'
```

若扩展尚未构建，测试会明确报告缺少 `med_agent_cpp`，该状态不能记为零拷贝通过。扩展构建和音频设备依赖属于设备工程环境，不需要为 RAG 配对实验执行 `sudo`。
