"""Verify CSI capture -> vision bridge -> local multimodal HTTP -> ROS result."""
from __future__ import annotations
import io, json, shlex, tarfile, textwrap
from pathlib import Path
import paramiko

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/med_agent"
REMOTE = "/tmp/med-agent-vision-pipeline-eval"

def archive():
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for rel in ("med_agent/__init__.py", "med_agent/image_capture_node.py", "med_agent/vision_bridge_node.py", "utils/skin_record_store.py", "utils/medication_ocr.py", "utils/rag"):
            p = PACKAGE / rel
            paths = p.rglob("*") if p.is_dir() else [p]
            for f in paths:
                if not f.is_file() or "__pycache__" in f.parts: continue
                info = t.gettarinfo(f, arcname=str(f.relative_to(PACKAGE)).replace("\\", "/")); info.mtime = 0
                with f.open("rb") as src: t.addfile(info, src)
        probe = textwrap.dedent('''
            import json, threading, time
            from http.server import BaseHTTPRequestHandler, HTTPServer
            class H(BaseHTTPRequestHandler):
                def do_POST(self):
                    n=int(self.headers.get("Content-Length",0)); body=self.rfile.read(n)
                    ok=b"data:image/jpeg;base64," in body
                    payload={"choices":[{"message":{"content":"[当前观察] 图像已收到，发现局部颜色变化，建议在相同光线下持续观察。"}}],"received_image":ok}
                    raw=json.dumps(payload,ensure_ascii=False).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(raw))); self.end_headers(); self.wfile.write(raw)
                def log_message(self,*a): pass
            http=HTTPServer(("127.0.0.1",19098),H); threading.Thread(target=http.serve_forever,daemon=True).start()
            import rclpy
            from rclpy.node import Node
            from std_msgs.msg import String
            class P(Node):
                def __init__(self):
                    super().__init__("vision_probe"); self.result=None
                    self.create_subscription(String,"/vision_analysis_result",lambda m:setattr(self,"result",json.loads(m.data)),10)
                    self.pub=self.create_publisher(String,"/capture_request",10)
            rclpy.init(); n=P(); time.sleep(1); n.pub.publish(String(data=json.dumps({"action":"capture","body_part":"face","count":1,"user_query":"请描述当前皮肤观察"})))
            end=time.time()+35
            while time.time()<end and n.result is None: rclpy.spin_once(n,timeout_sec=.2)
            print(json.dumps({"received":n.result is not None,"analysis":n.result},ensure_ascii=False)); n.destroy_node(); rclpy.try_shutdown(); http.shutdown()
        ''').encode()
        info=tarfile.TarInfo("probe.py"); info.size=len(probe); info.mtime=0; t.addfile(info,io.BytesIO(probe))
    return b.getvalue()

def main():
    import os
    pw=os.environ.get("MED_AGENT_JETSON_PASSWORD", "111111")
    c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy()); c.connect("192.168.0.100",username="jetson",password=pw,timeout=10)
    try:
        s=c.open_sftp(); s.putfo(io.BytesIO(archive()),REMOTE+".tar.gz"); s.close()
        cmd=(f"rm -rf {REMOTE}; mkdir -p {REMOTE}; tar -xzf {REMOTE}.tar.gz -C {REMOTE}; "
             "source /opt/ros/humble/setup.bash; source ~/Desktop/med-agent_ws/install/setup.bash; "
             f"export ROS_DOMAIN_ID=190 ROS_HOME={REMOTE}/.ros PYTHONPATH={REMOTE}:$PYTHONPATH; cd {REMOTE}; "
             "~/Desktop/med-agent_ws/med-agent/bin/python -m med_agent.image_capture_node >capture.log 2>&1 & p1=$!; "
             "~/Desktop/med-agent_ws/med-agent/bin/python -m med_agent.vision_bridge_node --ros-args -p llm_host:=http://127.0.0.1:19098 -p llm_timeout:=20.0 -p listen_asr:=false >vision.log 2>&1 & p2=$!; "
             "sleep 3; ~/Desktop/med-agent_ws/med-agent/bin/python probe.py; code=$?; kill $p1 $p2 2>/dev/null || true; exit $code")
        _,o,e=c.exec_command("bash -lc "+shlex.quote(cmd),timeout=55)
        out=o.read().decode("utf-8","replace")
        err=e.read().decode("utf-8","replace")
        print(out,end=""); print(err,end="")
        code=o.channel.recv_exit_status()
        result = None
        for line in reversed(out.splitlines()):
            try:
                candidate = json.loads(line)
                if isinstance(candidate, dict) and "received" in candidate:
                    result = candidate
                    break
            except json.JSONDecodeError:
                continue
        (ROOT / "test" / "jetson_vision_pipeline_result.json").write_text(
            json.dumps({"exit_code": code, "result": result, "stderr": err[-4000:]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"remote_exit_code={code}")
        return code
    finally: c.close()
if __name__=="__main__": raise SystemExit(main())
