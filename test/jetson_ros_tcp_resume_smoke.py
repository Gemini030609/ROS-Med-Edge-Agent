"""Drop an OpenAI-compatible TCP stream after its first token, then resume on Qwen."""

import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from utils.dynamic_router import RouteDecision


QUESTION = "请总结最近一周的健康记录，并说明作息、步行和压力之间可能的关系。"
PREFIX = "先核对一周记录。"


class DroppedStream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", "1000000")
        self.end_headers()
        event = {"id": "chatcmpl-test", "object": "chat.completion.chunk",
                 "created": 0, "model": "deepseek-chat",
                 "choices": [{"index": 0, "delta": {"content": PREFIX},
                              "finish_reason": None}]}
        self.wfile.write(("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode())
        self.wfile.flush()
        time.sleep(0.25)
        self.connection.shutdown(socket.SHUT_RDWR)
        self.connection.close()

    def log_message(self, format, *args):
        pass


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-tcp-resume-") as temp:
        os.environ["ROS_HOME"] = temp
        server = ThreadingHTTPServer(("127.0.0.1", 19097), DroppedStream)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        rclpy.init(args=["--ros-args", "-p", "rag_enabled:=false",
                         "-p", "power_l2_enabled:=false", "-p", "stream_enabled:=true"])
        agent = AgentNode()
        observer = Node("ros_tcp_resume_smoke")
        seen = {"text": [], "route": [], "sources": [], "done": [], "speech": []}
        for topic, key, depth in (
            ("/text_response", "text", 10),
            ("/edge_route_decision", "route", 10),
            ("/rag_sources", "sources", 10),
            ("/task_done", "done", 10),
            ("/tts_sentence_input", "speech", 20),
        ):
            observer.create_subscription(
                String, topic, lambda msg, dest=key: seen[dest].append(msg.data), depth)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        agent.model_client.online_base_url = "http://127.0.0.1:19097/v1"
        agent.model_client.online_api_key = "test-only-local-server"
        agent.router.route = lambda **kwargs: RouteDecision(
            target="cloud", reason="isolated TCP interruption test",
            complexity="complex", complexity_score=0.8, privacy_level="medium",
            network_quality="excellent", require_sanitize=True,
            allow_cloud=True, force_local=False)
        agent.edge.decide = lambda: {
            "network_quality": "excellent", "network_status": "online",
            "streaming_mode": True, "model_tier": "local_small",
            "rag_top_k": 0, "graph_enabled": False, "max_history_turns": 0,
            "max_tokens": 96, "resource_level": "normal", "memory_available_mb": 2048,
            "latency_ms": 100,
        }
        agent.network_monitor.get_network_quality = lambda: "excellent"
        try:
            started = time.monotonic()
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data=QUESTION))
            while not seen["done"] and time.monotonic() - started < 85:
                executor.spin_once(timeout_sec=0.2)
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)
            route = json.loads(seen["route"][-1]) if seen["route"] else {}
            sources = json.loads(seen["sources"][-1]) if seen["sources"] else {}
            answer = seen["text"][-1] if seen["text"] else ""
            speech = [s for s in seen["speech"] if s != "__STREAM_END__"]
            state = agent.state_sync.get_public_status()
            result = {
                "device": "192.168.0.100",
                "test": "real local HTTP stream cut at TCP layer; real Qwen ROS continuation",
                "cloud_endpoint": "isolated OpenAI-compatible loopback server, not DeepSeek",
                "cloud_prefix": PREFIX,
                "route_target": route.get("target"),
                "backend_used": sources.get("execution_target"),
                "handoffs": sources.get("handoffs", []),
                "prefix_occurrences": answer.count(PREFIX),
                "answer_length": len(answer),
                "speech_chunks": len(speech),
                "speech_started_before_final_gate": len(speech) > 1,
                "streaming_used_for_speech": sources.get("streaming_used"),
                "conversation_turns": state.get("conversation_turns"),
                "wal_replay_error": state.get("wal_replay_error"),
                "task_done": bool(seen["done"]),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            }
            result["passed"] = (
                result["task_done"] and result["route_target"] == "cloud"
                and result["backend_used"] == "local"
                and result["prefix_occurrences"] == 1
                and result["answer_length"] > len(PREFIX)
                and result["speech_chunks"] == 1
                and result["streaming_used_for_speech"] is False
                and result["conversation_turns"] == 1
                and result["wal_replay_error"] is None
                and any("cloud" in h and "local" in h for h in result["handoffs"])
            )
            Path(__file__).with_name("jetson_ros_tcp_resume_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("TCP_RESUME_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
