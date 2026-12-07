"""Run one real local Qwen ROS turn against the active document-derived graph."""

import json
import os
from pathlib import Path
import tempfile
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from utils.power_policy import LlamaServerManager


ROOT = Path(__file__).resolve().parents[1]
ACTIVE_DOCUMENTS = Path.home() / ".ros/med_agent_runtime/rag_active/documents"
PORT = 19105
QUESTION = "高血压患者通常有哪些症状？请根据本地检索资料简要回答。"


def main():
    os.environ["MED_AGENT_WS"] = str(ROOT)
    os.environ["MED_AGENT_OFFLINE_HOST"] = f"http://127.0.0.1:{PORT}"
    os.environ["MED_AGENT_KB_DIR"] = str(ACTIVE_DOCUMENTS)
    manager = LlamaServerManager(port=PORT, workspace_root=str(ROOT))
    if manager.is_running() or manager._pid_hint():
        raise SystemExit(f"isolated port {PORT} is occupied")

    result = {
        "device": "192.168.0.100",
        "test": "real local Qwen ROS answer using active document-derived graph",
        "question": QUESTION,
        "active_documents": str(ACTIVE_DOCUMENTS),
        "port": PORT,
        "scope": "One synthetic text question, active document KB and provenance-checked derived graph; no clinical accuracy or patient measurement",
    }
    launched = False
    with tempfile.TemporaryDirectory(prefix="med-agent-active-rag-qwen-") as temp:
        os.environ["ROS_HOME"] = temp
        os.environ["MED_AGENT_RAG_INDEX_DIR"] = str(Path(temp) / "rag-index")
        agent = observer = executor = None
        try:
            launched = manager.start_async()
            result["model_ready"] = launched and manager.wait_until_ready(timeout_sec=90)
            if not result["model_ready"]:
                raise RuntimeError("isolated local Qwen service did not become ready")
            rclpy.init(args=[
                "--ros-args",
                "-p", "rag_enabled:=true",
                "-p", "rag_top_k:=3",
                "-p", "enable_cloud_routing:=false",
                "-p", "power_l2_enabled:=false",
                "-p", "long_memory_enabled:=false",
                "-p", "stream_enabled:=false",
                "-p", "cascade_enabled:=false",
            ])
            agent = AgentNode()
            observer = Node("active_rag_qwen_turn_observer")
            seen = {"answer": [], "sources": [], "route": [], "done": [], "speech": []}
            observed_at = {key: [] for key in seen}
            def watch(key):
                def callback(msg):
                    seen[key].append(msg.data)
                    observed_at[key].append(time.monotonic())
                return callback
            for topic, key in (
                ("/text_response", "answer"), ("/rag_sources", "sources"),
                ("/edge_route_decision", "route"), ("/task_done", "done"),
                ("/tts_sentence_input", "speech"),
            ):
                observer.create_subscription(
                    String, topic, watch(key), 20)
            publisher = observer.create_publisher(String, "/asr_result", 10)
            executor = SingleThreadedExecutor()
            executor.add_node(agent)
            executor.add_node(observer)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.1)
            if agent.knowledge_base is None:
                raise RuntimeError("AgentNode did not load the active KnowledgeBase")
            graph_loaded = agent.knowledge_base._knowledge_graph is not None
            provenance_mode = agent.knowledge_base._graph_derived_from_documents
            turn_started = time.monotonic()
            publisher.publish(String(data=QUESTION))
            deadline = time.monotonic() + 150
            while not seen["done"] and time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.2)
            turn_elapsed_ms = round((time.monotonic() - turn_started) * 1000, 2)
            for _ in range(8):
                executor.spin_once(timeout_sec=0.05)
            sources = json.loads(seen["sources"][-1]) if seen["sources"] else {}
            source_phases = [json.loads(message).get("phase") for message in seen["sources"]]
            confidence_details = agent.knowledge_base.calculate_confidence(QUESTION)
            result.update({
                "graph_loaded": graph_loaded,
                "provenance_mode": provenance_mode,
                "task_done": bool(seen["done"]),
                "turn_elapsed_ms": turn_elapsed_ms,
                "answer_present": bool(seen["answer"] and seen["answer"][-1].strip()),
                "source_phases": source_phases,
                "first_source_ms": round((observed_at["sources"][0] - turn_started) * 1000, 2)
                if observed_at["sources"] else None,
                "first_answer_ms": round((observed_at["answer"][0] - turn_started) * 1000, 2)
                if observed_at["answer"] else None,
                "answer_excerpt": seen["answer"][-1][:300] if seen["answer"] else "",
                "route_target": json.loads(seen["route"][-1]).get("target") if seen["route"] else None,
                "backend_used": sources.get("execution_target"),
                "confidence": sources.get("confidence"),
                "confidence_score": sources.get("confidence_score"),
                "graph_score": confidence_details.get("graph_score"),
                "confidence_details": confidence_details,
                "sources": sources.get("sources", []),
                "graph_matches": len(agent.knowledge_base._last_graph_results),
                "speech_chunks": [x for x in seen["speech"] if x != "__STREAM_END__"],
            })
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if agent and getattr(agent, "_stream_thread", None) and agent._stream_thread.is_alive():
                agent._stream_cancelled.set()
                agent._stream_thread.join(timeout=5)
            if executor:
                for node in (observer, agent):
                    if node:
                        executor.remove_node(node)
            for node in (observer, agent):
                if node:
                    node.destroy_node()
            if rclpy.ok():
                rclpy.try_shutdown()
            result["test_server_stopped"] = manager.stop() if launched else True
            result["test_port_closed"] = not manager.is_running()

    source_types = [item.get("type") for item in result.get("sources", [])]
    result["passed"] = bool(
        result.get("model_ready") and result.get("graph_loaded")
        and result.get("provenance_mode") and result.get("task_done")
        and result.get("answer_present") and result.get("route_target") == "local"
        and result.get("backend_used") == "local" and result.get("graph_matches", 0) > 0
        and result.get("graph_score") == 0.0 and "graph" in source_types
        and "vector" in source_types and result.get("test_port_closed")
        and result.get("source_phases") == ["retrieved", "complete"]
        and result.get("first_source_ms", float("inf")) < result.get("first_answer_ms", 0)
    )
    output = Path(__file__).with_name("jetson_active_rag_qwen_turn_result.json")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("ACTIVE_RAG_QWEN_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
