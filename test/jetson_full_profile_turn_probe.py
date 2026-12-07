"""Observe one turn against an already running full ROS profile."""

import argparse
import json
from pathlib import Path
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


DEFAULT_CLOUD_PROMPT = (
    "请对照说明连续一周作息、步行和压力管理的变化趋势，"
    "并解释这些因素之间可能存在的关系，再列出三个观察重点。"
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--expect", choices=("fast", "local", "cloud"), default="cloud")
    parser.add_argument("--prompt", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--wait-playback", action="store_true")
    parser.add_argument("--playback-timeout", type=float, default=45.0)
    parser.add_argument("--discovery-timeout", type=float, default=30.0)
    parser.add_argument("--response-timeout", type=float, default=45.0)
    args = parser.parse_args()
    prompt = args.prompt or (
        "提醒我喝水" if args.expect == "fast" else
        "请用两句话介绍睡眠卫生。" if args.expect == "local" else
        DEFAULT_CLOUD_PROMPT
    )

    rclpy.init()
    node = Node("full_profile_turn_probe")
    events = {name: [] for name in ("route", "sources", "text", "done", "speech", "playback")}
    started = None
    subscriptions = []

    def receive(name):
        def callback(message):
            elapsed = None if started is None else round(
                (time.monotonic() - started) * 1000, 2)
            events[name].append((elapsed, message.data))
        return callback

    topics = {
        "route": "/edge_route_decision",
        "sources": "/rag_sources",
        "text": "/text_response",
        "done": "/task_done",
        "speech": "/tts_sentence_input",
        "playback": "/tts_playback_done",
    }
    for name, topic in topics.items():
        subscriptions.append(node.create_subscription(
            String, topic, receive(name), 20))
    publisher = node.create_publisher(String, "/asr_result", 10)

    def has_endpoint(topic, kind):
        getter = (node.get_subscriptions_info_by_topic if kind == "subscription"
                  else node.get_publishers_info_by_topic)
        return any(item.node_name.lstrip("/") == "agent_node"
                   for item in getter(topic))

    try:
        required_outputs = ["text", "done"]
        if args.expect in ("local", "cloud"):
            required_outputs += ["route", "sources"]
        deadline = time.monotonic() + args.discovery_timeout
        ready = False
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
            ready = (has_endpoint("/asr_result", "subscription")
                     and all(has_endpoint(topics[name], "publisher")
                             for name in required_outputs))
            if ready:
                break
        if not ready:
            print("FULL_PROFILE_TURN=" + json.dumps({
                "stage": "discovery", "agent_subscription_found":
                has_endpoint("/asr_result", "subscription"),
                "agent_publishers_found": {
                    name: has_endpoint(topics[name], "publisher")
                    for name in required_outputs
                },
                "published": False,
            }, ensure_ascii=False))
            raise SystemExit(2)

        settle_until = time.monotonic() + 0.8
        while time.monotonic() < settle_until:
            rclpy.spin_once(node, timeout_sec=0.1)

        started = time.monotonic()
        publisher.publish(String(data=prompt))
        deadline = started + args.response_timeout
        while not events["done"] and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
        settle_until = time.monotonic() + 1.0
        while time.monotonic() < settle_until:
            rclpy.spin_once(node, timeout_sec=0.1)
        if args.wait_playback:
            playback_deadline = time.monotonic() + args.playback_timeout
            while not events["playback"] and time.monotonic() < playback_deadline:
                rclpy.spin_once(node, timeout_sec=0.2)

        route = json.loads(events["route"][-1][1]) if events["route"] else {}
        sources = json.loads(events["sources"][-1][1]) if events["sources"] else {}
        speech = [entry for entry in events["speech"]
                  if entry[1] != "__STREAM_END__"]
        result = {
            "stage": "response",
            "expected": args.expect,
            "published": True,
            "done": bool(events["done"]),
            "answer_present": bool(events["text"]),
            "route_target": route.get("target"),
            "route_reason": route.get("reason"),
            "complexity": route.get("complexity"),
            "complexity_score": route.get("complexity_score"),
            "privacy_level": route.get("privacy_level"),
            "network_quality": route.get("network_quality"),
            "backend_used": sources.get("execution_target"),
            "streaming_used": sources.get("streaming_used"),
            "confidence": sources.get("confidence"),
            "confidence_score": sources.get("confidence_score"),
            "first_text_ms": events["text"][0][0] if events["text"] else None,
            "first_speech_chunk_ms": speech[0][0] if speech else None,
            "speech_chunks": len(speech),
            "done_ms": events["done"][0][0] if events["done"] else None,
            "playback_status": events["playback"][-1][1] if events["playback"] else None,
            "playback_done_ms": events["playback"][-1][0] if events["playback"] else None,
            "answer_excerpt": events["text"][-1][1][:180] if events["text"] else "",
        }
        if args.output:
            Path(args.output).write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("FULL_PROFILE_TURN=" + json.dumps(result, ensure_ascii=False))
        if not result["done"] or not result["answer_present"]:
            raise SystemExit(1)
        if args.expect == "cloud" and (result["route_target"] != "cloud"
                                       or result["backend_used"] != "cloud"):
            raise SystemExit(1)
        if args.expect == "local" and (result["route_target"] != "local"
                                       or result["backend_used"] != "local"
                                       or not speech):
            raise SystemExit(1)
        if args.wait_playback and result["playback_status"] != "done":
            raise SystemExit(1)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
