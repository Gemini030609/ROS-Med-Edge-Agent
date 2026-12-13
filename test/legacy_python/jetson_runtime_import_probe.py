"""Report the modules and optional RAG backend visible to the ROS runtime."""

import importlib.util
import json
import os
import sys


def main():
    result = {
        "python": sys.executable,
        "python_version": sys.version.split()[0],
        "ros_distro": os.environ.get("ROS_DISTRO"),
        "pymilvus_available": importlib.util.find_spec("pymilvus") is not None,
    }
    try:
        from utils.rag import knowledge_base, knowledge_graph
        from med_agent import agent_node
        result["knowledge_base_module"] = knowledge_base.__file__
        result["knowledge_graph_module"] = knowledge_graph.__file__
        result["agent_node_module"] = agent_node.__file__
        result["passed"] = True
    except Exception as exc:
        result["import_error"] = f"{type(exc).__name__}: {exc}"
        result["passed"] = False
    print(json.dumps(result, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
