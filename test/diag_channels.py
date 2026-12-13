import json, os, subprocess, time, rclpy
from rclpy.node import Node
from std_msgs.msg import String
class P(Node):
    def __init__(s):
        super().__init__("diag_channels")
        s.ev=[]
        for t in ("/health_alert_local_voice","/health_alert_family_push","/health_alert_emergency_contact","/proactive_health_alert"):
            s.create_subscription(String,t,lambda m,t=t: s.ev.append((t,m.data)),10)
        s.v=s.create_publisher(String,"/vital_sample",10)
    def send(s,v):
        s.v.publish(String(data=json.dumps({"metric":"sbp","ts":time.time(),"value":v})))
        rclpy.spin_once(s,timeout_sec=0.05)
def main():
    os.environ["ROS_DOMAIN_ID"]="231"
    ws=os.environ.get("MED_AGENT_WS","/home/jetson/Desktop/med-agent_ws")
    home="/tmp/diag-home"; os.makedirs(home,exist_ok=True)
    env=os.environ.copy(); env.update({"ROS_DOMAIN_ID":"231","ROS_HOME":home,"MED_AGENT_WS":ws})
    b=ws+"/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node"
    pr=subprocess.Popen([b,"--ros-args","-p","rules_path:="+ws+"/src/med_agent/config/medication_safety_rules.json","-p","audit_log_path:="+home+"/audit.jsonl"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    rclpy.init(); n=P()
    try:
        time.sleep(2)
        for _ in range(15): n.send(120.0)
        for v in (128.0,138.0,139.0,141.0): n.send(v)
        end=time.time()+4
        while time.time()<end: rclpy.spin_once(n,timeout_sec=0.1)
        for t,d in n.ev:
            if t!="/proactive_health_alert" or True:
                print(t, d[:120])
        print("COUNTS", {t:sum(1 for x,_ in n.ev if x==t) for t in ("/health_alert_local_voice","/health_alert_family_push","/health_alert_emergency_contact","/proactive_health_alert")})
    finally:
        n.destroy_node(); rclpy.shutdown(); pr.terminate()
main()
