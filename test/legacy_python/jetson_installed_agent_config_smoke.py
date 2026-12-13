"""Start AgentNode with the package's installed production parameters."""

import json
import os
from pathlib import Path
import tempfile

import rclpy
from ament_index_python.packages import get_package_share_directory

from med_agent.agent_node import AgentNode


def main():
    params = Path(get_package_share_directory("med_agent")) / "config" / "med_agent_config.yaml"
    with tempfile.TemporaryDirectory(prefix="med-agent-installed-config-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "--params-file", str(params)])
        agent = AgentNode()
        try:
            result = {
                "device": "192.168.0.100",
                "test": "installed AgentNode production parameters",
                "params_file": str(params),
                "long_memory_loaded": agent.long_memory is not None,
                "cascade_enabled": agent.cerebellum.cascade_enabled,
                "rag_loaded": agent.knowledge_base is not None,
                "graph_loaded": bool(agent.knowledge_base and agent.knowledge_base._knowledge_graph),
                "stream_enabled": agent.stream_enabled,
                "scope": "Node startup and wiring; no model generation or live sensor input",
            }
            Path(__file__).with_name("jetson_installed_agent_config_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("INSTALLED_AGENT_CONFIG_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not all(result[key] for key in (
                "long_memory_loaded", "cascade_enabled", "rag_loaded",
                "graph_loaded", "stream_enabled",
            )):
                raise SystemExit(1)
        finally:
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
