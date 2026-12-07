#!/bin/bash
# Called by systemd at boot. Don't run directly.
set -e

source /opt/ros/humble/setup.bash
source /home/jetson/Desktop/med-agent_ws/med-agent/bin/activate
source /home/jetson/Desktop/med-agent_ws/install/setup.bash

export ROS_HOME=/home/jetson/Desktop/med-agent_ws/.ros
profile="${MED_AGENT_PROFILE:-voice}"
case "$profile" in
    voice|vision|full) ;;
    *) echo "MED_AGENT_PROFILE must be voice, vision, or full" >&2; exit 2 ;;
esac

# Wait until llama-server is actually listening
echo "Waiting for llama-server on port 9099..."
ready=0
for i in $(seq 1 120); do
    if curl -s --connect-timeout 1 http://localhost:9099/health > /dev/null 2>&1; then
        echo "llama-server ready after ${i}s"
        ready=1
        break
    fi
    sleep 1
done
if [ "$ready" -ne 1 ]; then
    echo "llama-server did not become ready" >&2
    exit 1
fi

echo "Launching Med-Agent ROS2 nodes (cpu_affinity on for Orin soft-realtime)..."
exec ros2 launch med_agent med_agent.launch.py profile:="$profile" cpu_affinity:=true
