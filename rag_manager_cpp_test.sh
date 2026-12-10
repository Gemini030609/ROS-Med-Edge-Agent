#!/usr/bin/env bash
set -eo pipefail
WS=/home/jetson/Desktop/med-agent_ws
ROOT="$WS/.cpp_migration_sync/rag_manager_test"
BIN="$WS/install/med_agent_cpp/lib/med_agent_cpp/rag_manager_cpp_node"
rm -rf "$ROOT"
mkdir -p "$ROOT/valid" "$ROOT/invalid"
cat > "$ROOT/valid/metadata.yaml" <<'EOF'
version: test-1
embedding_model: lexical-test
embedding_dimension: 384
EOF
cat > "$ROOT/invalid/metadata.yaml" <<'EOF'
version: test-2
embedding_model: lexical-test
embedding_dimension: 768
EOF
source /opt/ros/humble/setup.bash
source "$WS/install/setup.bash"
export ROS_DOMAIN_ID=83
"$BIN" --ros-args -p active_path:="$ROOT/active" -p staging_path:="$ROOT/staging" -p backup_dir:="$ROOT/backups" >/tmp/rag_manager_cpp_test.log 2>&1 &
pid=$!
cleanup(){ kill "$pid" 2>/dev/null || true; rm -rf "$ROOT"; }
trap cleanup EXIT
sleep 2
ros2 service call /rag_manager/switch interfaces/srv/KBSwitch "{new_kb_path: '$ROOT/valid'}" | tee /tmp/rag_manager_valid_call.log
test "$(readlink -f "$ROOT/active")" = "$ROOT/valid"
ros2 service call /rag_manager/switch interfaces/srv/KBSwitch "{new_kb_path: '$ROOT/invalid'}" | tee /tmp/rag_manager_invalid_call.log
test "$(readlink -f "$ROOT/active")" = "$ROOT/valid"
grep -q 'embedding dimension must be 384' /tmp/rag_manager_invalid_call.log
cat /tmp/rag_manager_cpp_test.log
