#!/usr/bin/env python3
"""Self-check suite for edge Agent routing / privacy / sync / confidence / dual-loop / web."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "med_agent"))
sys.path.insert(0, ROOT)

PASS = 0
FAIL = 0
ERRORS = []


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        msg = f"  FAIL  {name}" + (f" — {detail}" if detail else "")
        print(msg)
        ERRORS.append(msg)


def section(title: str):
    print(f"\n=== {title} ===")


def test_syntax():
    section("Syntax / import")
    import py_compile
    files = [
        "utils/privacy_barrier.py",
        "utils/dynamic_router.py",
        "utils/edge_cloud_state.py",
        "utils/semantic_checkpoint.py",
        "utils/power_policy.py",
        "utils/edge_adaptive.py",
        "utils/confidence_gate.py",
        "utils/cerebrum.py",
        "utils/cerebellum.py",
        "utils/session_lease.py",
        "utils/edge_telemetry.py",
        "utils/device_registry.py",
        "utils/scene_profile.py",
        "utils/output_router.py",
        "med_agent/agent_node.py",
        "med_agent/web_ui_node.py",
        "launch/med_agent.launch.py",
        "launch/med_agent_host.launch.py",
    ]
    for rel in files:
        path = os.path.join(ROOT, rel)
        try:
            py_compile.compile(path, doraise=True)
            check(f"compile {rel}", True)
        except Exception as e:
            check(f"compile {rel}", False, str(e))


def test_privacy():
    section("PrivacyBarrier")
    from utils.privacy_barrier import PrivacyBarrier
    p = PrivacyBarrier()

    s = p.sanitize("我叫张三，手机13812345678，身份证110101199001011234")
    check("phone redacted", "13812345678" not in s.text and "[手机号]" in s.text, s.text)
    check("id redacted", "110101199001011234" not in s.text and "[身份证号]" in s.text)
    check("name redacted", "张三" not in s.text and "[姓名]" in s.text)

    s2 = p.sanitize("今天血糖6.2mmol")
    check("vital generalized", "6.2" not in s2.text and "区间" in s2.text, s2.text)

    lvl = p.assess_privacy_level("看 /tmp/skin_face.jpg")
    check("media path critical", lvl == "critical", lvl)

    msgs, agg = p.sanitize_messages([
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * 80}},
            {"type": "text", "text": "帮我看看皮肤"},
        ]}
    ])
    check("multimodal image stripped", agg.blocked_raw_media, msgs[0]["content"][:40])


def test_router():
    section("DynamicRouter")
    from utils.privacy_barrier import PrivacyBarrier
    from utils.dynamic_router import DynamicRouter
    r = DynamicRouter(PrivacyBarrier())

    d = r.route("提醒我明天吃药", intent="reminder_set", network_quality="excellent")
    check("reminder → local", d.target == "local", d.reason)

    d = r.route(
        "请综合近一个月血糖记录写一份趋势总结并对比分析饮食影响",
        intent="health_report",
        network_quality="good",
    )
    check("complex report → cloud", d.target == "cloud" and d.require_sanitize, d.reason)

    d = r.route(
        "请综合近一个月血糖记录写一份趋势总结",
        intent="health_report",
        network_quality="weak",
    )
    check("weak net force local", d.target == "local" and d.force_local, d.reason)

    d = r.route(
        "我叫李四手机13900001111请写周报",
        intent="health_report",
        network_quality="excellent",
        context_text="身份证110101199001011234",
    )
    check("high PII not raw-cloud without barrier", d.target in ("local", "cloud"),
          f"target={d.target} privacy={d.privacy_level}")
    if d.target == "cloud":
        check("cloud requires sanitize", d.require_sanitize)
    else:
        check("or forced local by privacy", d.privacy_level in ("high", "critical") or d.force_local,
              d.privacy_level)

    d = r.route("拍一下脸看看皮肤", intent="skin_check", network_quality="excellent", has_media=True)
    check("skin media → local critical", d.target == "local" and d.privacy_level == "critical", d.reason)


def test_state_sync():
    section("EdgeCloudStateSync")
    from utils.edge_cloud_state import EdgeCloudStateSync
    td = tempfile.mkdtemp()
    s = EdgeCloudStateSync(td, lease_ttl_sec=5)
    tid = s.begin_task("总结血糖", "health_report", {"target": "cloud"}, context_extra="ctx")
    check("begin_task id", tid.startswith("task-"), tid)
    check("lease to cloud", s.get_public_status().get("lease_holder") == "cloud",
          str(s.get_public_status()))
    check("sync_mode wal", s.get_public_status().get("sync_mode") == "wal_lease_vc_checkpoint_saga_seqlog")
    st0 = s.get_public_status()
    check("saga routed after begin", st0.get("saga_phase") == "routed", str(st0))
    check("begin checkpoint", st0.get("partial_offset") == 0 and st0.get("partial_hash") == "",
          str(st0))
    s.append_partial("根据记录，")
    s.append_partial("整体")
    st1 = s.get_public_status()
    check("partial integrity", st1.get("partial_integrity_ok") is True, str(st1))
    check("partial offset tracks len", st1.get("partial_offset") == st1.get("partial_len"), str(st1))
    check("partial_log entries", st1.get("partial_log_len") == 2, str(st1))
    check("semantic topic", st1.get("semantic_topic") == "健康报告解读", str(st1))
    check("replay partial log", s.replay_partial_log() == "根据记录，整体", s.replay_partial_log())
    check("vector advanced", s.get_public_status()["vector"]["edge"] >= 1
          or s.get_public_status()["vector"]["cloud"] >= 1, str(s.get_public_status()["vector"]))
    s.switch_target("local", "weak_net")
    check("lease to edge after handoff", s.get_public_status().get("lease_holder") == "edge")
    check("saga handoff", s.get_public_status().get("saga_phase") == "handoff")
    resume = s.resume_prompt_suffix()
    check("resume prompt", "端云" in resume and "根据记录" in resume, resume[:100])
    check("resume has vc", "vc=edge:" in resume, resume[:120])
    check("resume idempotent offset", "partial_offset=" in resume, resume[:160])
    # Cloud delta merge (causal newer) with hash
    merged_text = "根据记录，整体平稳，注意饮食。"
    merge = s.merge_remote_delta({
        "delta": {
            "task_id": tid,
            "vector": {"edge": 0, "cloud": 99},
            "partial_response": merged_text,
            "partial_len": len(merged_text),
            "partial_hash": __import__("hashlib").sha256(merged_text.encode()).hexdigest()[:16],
        }
    })
    check("merge remote", merge.get("merged") is True, str(merge))
    # Seq-replay merge via partial_chunks
    base = s.replay_partial_log()
    extra = "，平稳"
    expected_after = base + extra
    next_vector = dict(s.get_public_status()["vector"])
    next_vector["cloud"] += 1
    chunk_merge = s.merge_remote_delta({
        "delta": {
            "task_id": tid,
            "vector": next_vector,
            "partial_chunks": [
                {"who": "cloud", "seq": next_vector, "text": extra},
            ],
            "partial_hash": __import__("hashlib").sha256(
                expected_after.encode()
            ).hexdigest()[:16],
        }
    })
    check("seq replay merge", chunk_merge.get("reason") == "seq_replay", str(chunk_merge))
    check("seq replay text", expected_after == s.replay_partial_log(), s.replay_partial_log())
    bad = s.merge_remote_delta({
        "delta": {
            "task_id": tid,
            "partial_response": "tampered",
            "partial_len": 8,
            "partial_hash": "deadbeefdeadbeef",
        }
    })
    check("reject hash mismatch", bad.get("reason") == "hash_mismatch", str(bad))
    # Saga compensate path
    s2c = EdgeCloudStateSync(tempfile.mkdtemp(), lease_ttl_sec=5)
    t2 = s2c.begin_task("续接", "general_chat", {"target": "cloud"})
    s2c.append_partial("半")
    cp = s2c.compensate_handoff("cloud_timeout")
    check("compensate checkpoint", cp is not None and cp.get("partial_offset") == 1, str(cp))
    check("compensate saga", s2c.get_public_status().get("saga_phase") == "compensate")
    check("compensate target local", s2c.get_public_status().get("execution_target") == "local")
    s2c.complete_task("半段续完。", "local")
    s.complete_task("根据记录，整体平稳。", "local")
    st = s.get_public_status()
    check("complete clears active", st["has_active_task"] is False, str(st))
    check("wal file exists", os.path.isfile(os.path.join(td, "edge_cloud_wal.jsonl")))
    s2 = EdgeCloudStateSync(td)
    check("persisted conversation", s2.get_public_status()["conversation_turns"] >= 1)
    check("vector persisted", isinstance(s2.get_public_status().get("vector"), dict))

    # Lease steal: expired cloud lease → edge acquire
    td2 = tempfile.mkdtemp()
    s3 = EdgeCloudStateSync(td2, lease_ttl_sec=0.05)
    s3.begin_task("x", "general_chat", {"target": "cloud"})
    import time as _t
    _t.sleep(0.08)
    ok = s3.acquire_lease("edge")
    check("edge steals expired lease", ok and s3.get_public_status()["lease_holder"] == "edge")


def test_power_policy_l2():
    section("PowerPolicy L2 deep_idle")
    import time as _t
    from utils.power_policy import PowerMode, PowerPolicy

    class FakeLlama:
        def __init__(self):
            self.running = True
            self.stopped = False
            self.started = False

        def is_running(self):
            return self.running

        def stop(self):
            self.stopped = True
            self.running = False
            return True

        def start_async(self):
            self.started = True
            self.running = True
            return True

    fake = FakeLlama()
    events = []
    p = PowerPolicy(
        enabled=True,
        deep_idle_sec=1.5,
        llama=fake,
        on_enter_deep_idle=lambda i: events.append(i.get("event")),
        on_wake=lambda i: events.append(i.get("event")),
    )
    p.touch()
    check("starts active", p.mode == PowerMode.ACTIVE, p.mode)
    _t.sleep(1.6)
    ev = p.tick("idle", busy=False)
    check("tick enters deep", ev and ev.get("event") == "enter_deep_idle", str(ev))
    check("llama stopped", fake.stopped)
    check("mode deep_idle", p.mode == PowerMode.DEEP_IDLE)
    ov = p.qos_overlay()
    check("qos cloud eligible", ov.get("cloud_eligible") is True, str(ov))
    check("qos graph off", ov.get("graph_enabled") is False, str(ov))
    p.touch("asr")
    check("wake to active", p.mode == PowerMode.ACTIVE, p.mode)
    check("llama lazy start", fake.started)
    check("events", events == ["enter_deep_idle", "wake"], str(events))


def test_confidence():
    section("ConfidenceGate")
    from utils.confidence_gate import apply_confidence_gate
    tts, disp, meta = apply_confidence_gate(
        "血压偏高需要注意休息和低盐饮食。",
        {"confidence": "low", "confidence_score": 0.2},
        [{"filename": "高血压护理.md"}],
    )
    check("low gated", meta["gated"] and "仅供参考" in tts, tts[:60])
    check("source hint", "高血压护理" in tts or "高血压护理" in disp)

    tts2, _, meta2 = apply_confidence_gate(
        "正常饮食即可。",
        {"confidence": "high", "confidence_score": 0.85},
        [],
    )
    check("high not gated", not meta2["gated"], tts2)


def test_edge_qos():
    section("EdgeAdaptive / NetworkQuality")
    from utils.edge_adaptive import NetworkMonitor, SystemResourceMonitor, EdgeAdaptiveController

    class FakeNet(NetworkMonitor):
        def __init__(self):
            super().__init__()
            self._online = True
            self._latency = 80.0

        def start(self):
            pass

    class FakeRes(SystemResourceMonitor):
        def __init__(self):
            super().__init__()
            self._resource_level = "normal"
            self._cpu_percent = 20
            self._memory_percent = 40
            self._memory_available_mb = 2000
            self._temperature = 45

        def start(self):
            pass

    net = FakeNet()
    check("excellent", net.get_network_quality() == "excellent", str(net.get_latency()))
    net._latency = 800
    check("weak", net.get_network_quality() == "weak")
    net._online = False
    check("offline", net.get_network_quality() == "offline")

    net._online = True
    net._latency = 2000
    ctl = EdgeAdaptiveController(net, FakeRes(), policy={"prefer_offline": True})
    d = ctl.decide()
    check("force_local_runtime on bad latency", d["force_local_runtime"] is True, str(d.get("network_quality")))
    check("cloud_eligible false", d["cloud_eligible"] is False)


def test_device_and_scene_platform():
    section("DeviceRegistry / SceneProfile / OutputRouter")
    from utils.device_registry import DeviceRegistry
    from utils.scene_profile import SceneProfileStore
    from utils.output_router import OutputRouter

    scenes_path = os.path.join(ROOT, "config", "scene_profiles.yaml")
    check("scene_profiles.yaml exists", os.path.isfile(scenes_path))
    store = SceneProfileStore(path=scenes_path)
    check("has clinic_kiosk", "clinic_kiosk" in store.names())
    kiosk = store.get("clinic_kiosk")
    check("kiosk no input", kiosk.get("allow_input") is False and kiosk.get("layout") == "kiosk")
    home = store.get("home")
    check("home allows input", home.get("allow_input") is True)

    reg = DeviceRegistry(ttl_sec=30)
    phone = reg.register(device_type="web", scene="home")
    screen = reg.register(device_type="kiosk", scene="clinic_kiosk",
                          capabilities=["display"])
    check("two devices online", reg.summary().get("count") == 2)
    check("kiosk display only", screen.get("capabilities") == ["display"])
    reg.bind_sid(screen["device_id"], "sid-kiosk", token=screen["binding_token"])

    delivered = []

    def emit(ev, payload, sids):
        delivered.append((ev, payload.get("type"), list(sids or [])))

    router = OutputRouter(reg, store, emit_fn=emit)
    card = router.make_card(title="测试", body="大屏内容", kind="assistant")
    summary = router.push(card)
    check("push delivered", summary.get("delivered", 0) >= 1)
    check("ui_push event", any(x[0] == "ui_push" for x in delivered))

    kiosk_html = os.path.join(ROOT, "templates", "kiosk.html")
    check("kiosk template", os.path.isfile(kiosk_html))
    if os.path.isfile(kiosk_html):
        html = open(kiosk_html, encoding="utf-8").read()
        check("kiosk registers device", "/api/device/register" in html and "ui_push" in html)

    web_src = open(os.path.join(ROOT, "med_agent", "web_ui_node.py"), encoding="utf-8").read()
    check("device API routes", "/api/device/register" in web_src and "/api/ui/push" in web_src)
    check("kiosk route", "/kiosk" in web_src)
    idx = open(os.path.join(ROOT, "templates", "index.html"), encoding="utf-8").read()
    check("web registers as device", "/api/device/register" in idx)


def test_web_template_and_hooks():
    section("Web UI artifacts")
    tpl = os.path.join(ROOT, "templates", "index.html")
    html = open(tpl, encoding="utf-8").read()
    check("edge-panel in html", "edge-panel" in html and "edge_route" in html)
    check("api edge_state referenced", "/api/edge_state" in html)
    check("badge-route", "badge-route" in html or "badge-ctrl" in html)
    check("brain metric", "m-brain" in html or "小脑" in html)
    check("control session UI", "acquireControl" in html and ("badge-ctrl" in html or "控制" in html))
    check("telemetry UI", "tele-log" in html or "/api/telemetry" in html)

    web_src = open(os.path.join(ROOT, "med_agent", "web_ui_node.py"), encoding="utf-8").read()
    check("subscribes edge topics", "/edge_agent_status" in web_src and "/edge_route_decision" in web_src)
    check("route /api/edge_state", "/api/edge_state" in web_src)
    check("emit edge_route", "edge_route" in web_src)
    check("control API", "/api/control/acquire" in web_src)
    check("telemetry API", "/api/telemetry" in web_src)

    launch = open(os.path.join(ROOT, "launch", "med_agent.launch.py"), encoding="utf-8").read()
    check("launch includes web_ui", "web_ui_node" in launch)
    check("launch loads orin_runtime", "orin_runtime" in launch)

    contract = os.path.join(ROOT, "docs", "agent_runtime_contract.md")
    check("runtime contract doc", os.path.isfile(contract))
    rt = os.path.join(ROOT, "config", "orin_runtime.yaml")
    check("orin_runtime.yaml", os.path.isfile(rt))
    host_cfg = os.path.join(ROOT, "config", "med_agent_host_dev.yaml")
    check("host dev config", os.path.isfile(host_cfg))
    if os.path.isfile(host_cfg):
        import yaml
        with open(host_cfg, encoding="utf-8") as f:
            hc = yaml.safe_load(f) or {}
        agent = hc.get("agent_node", {}).get("ros__parameters", {})
        check("host online mode", agent.get("llm_mode") == "online" and agent.get("prefer_offline") is False)
    host_launch = os.path.join(ROOT, "launch", "med_agent_host.launch.py")
    check("host launch file", os.path.isfile(host_launch))
    if os.path.isfile(rt):
        txt = open(rt, encoding="utf-8").read()
        check("runtime has affinity map", "orin_nano_6" in txt and "web_control" in txt)


def test_session_lease_and_telemetry():
    section("ControlSession / EdgeTelemetry")
    from utils.session_lease import ControlSession
    from utils.edge_telemetry import EdgeTelemetry
    import time as _t

    cs = ControlSession(ttl_sec=0.2)
    a = cs.acquire("client-a")
    check("acquire a", a.get("ok") and a.get("client_id") == "client-a")
    b = cs.acquire("client-b")
    check("b blocked while a holds", b.get("ok") is False and b.get("reason") == "busy")
    check("a has control", cs.has_control("client-a"))
    check("b no control", not cs.has_control("client-b"))
    _t.sleep(0.25)
    b2 = cs.acquire("client-b")
    check("b steals after expiry", b2.get("ok") is True)
    cs.release("client-b")
    check("released", cs.status().get("alive") is False)

    tel = EdgeTelemetry(maxlen=8)
    tel.emit("session", phase="listening")
    tel.emit("route", target="cloud")
    tel.emit("handoff", to="local")
    recent = tel.recent(4)
    check("telemetry ring", len(recent) == 3 and recent[-1]["kind"] == "handoff")
    for _ in range(10):
        tel.emit("session", phase="idle")
    check("telemetry maxlen", len(tel.recent(100)) == 8)


def test_flask_app_routes():
    section("Flask app (dry import)")
    try:
        from flask import Flask
        tpl_dir = os.path.join(ROOT, "templates")
        app = Flask(__name__, template_folder=tpl_dir)
        with open(os.path.join(tpl_dir, "index.html"), encoding="utf-8") as f:
            html = f.read()
        check("template readable", "端侧 Agent 状态" in html, f"len={len(html)}")
        check("flask available", True)
    except Exception as e:
        check("flask available", False, str(e))


def test_agent_core_schedule():
    section("AgentCore follow-up API")
    from datetime import datetime, timedelta
    from utils.agent_core import AgentCore
    a = AgentCore(logger=None)
    due = datetime.now() + timedelta(days=7)
    a.schedule_absolute_task("复查面部皮肤", due, meta={"type": "skin_followup"})
    check("task queued", len(a._task_queue) == 1)
    check("not due yet", len(a.get_due_tasks()) == 0)
    a._task_queue[0]["due_at"] = (datetime.now() - timedelta(seconds=1)).isoformat()
    due_list = a.get_due_tasks()
    check("due fired", len(due_list) == 1 and due_list[0].get("fired") is True)


def test_dual_loop():
    section("Cerebellum / Cerebrum dual-loop")
    from utils.privacy_barrier import PrivacyBarrier
    from utils.dynamic_router import DynamicRouter
    from utils.edge_cloud_state import EdgeCloudStateSync
    from utils.edge_adaptive import NetworkMonitor, SystemResourceMonitor, EdgeAdaptiveController
    from utils.cerebrum import DualCerebrum
    from utils.cerebellum import Cerebellum, FastLoopResult
    from utils.agent_core import AgentCore

    class FakeModel:
        def __init__(self):
            self.llm_mode = "offline"
            self.calls = []

        def switch_execution_target(self, target):
            self.llm_mode = "online" if target == "cloud" else "offline"
            return True

        def switch_model_tier(self, tier):
            return True

        def chat_completion(self, messages, max_tokens=512):
            self.calls.append(("sync", self.llm_mode))
            return "这是大脑回复：请注意休息。"

        def chat_completion_stream(self, messages, max_tokens=512):
            for t in ["这是", "流式", "回复。"]:
                yield t

        def _strip_thinking_trace(self, t):
            return t

    class FakeNet(NetworkMonitor):
        def __init__(self):
            super().__init__()
            self._online = True
            self._latency = 100.0

        def start(self):
            pass

    class FakeRes(SystemResourceMonitor):
        def __init__(self):
            super().__init__()
            self._resource_level = "normal"
            self._memory_available_mb = 2000
            self._cpu_percent = 20
            self._memory_percent = 40
            self._temperature = 45

        def start(self):
            pass

    agent = AgentCore(logger=None)
    model = FakeModel()
    cerebrum = DualCerebrum(model)
    privacy = PrivacyBarrier()
    router = DynamicRouter(privacy)
    sync = EdgeCloudStateSync(tempfile.mkdtemp())
    edge = EdgeAdaptiveController(FakeNet(), FakeRes())
    cb = Cerebellum(
        agent_core=agent,
        cerebrum=cerebrum,
        router=router,
        privacy=privacy,
        state_sync=sync,
        edge_controller=edge,
        enable_cloud_routing=True,
        stream_enabled=False,
    )

    fast = cb.fast_loop("提醒我明天早上吃药")
    check("fast reminder handled", fast.handled and fast.intent == "reminder_set",
          f"intent={fast.intent} handled={fast.handled}")
    check("fast skips cerebrum", model.calls == [], str(model.calls))

    user = "请综合近一个月血糖记录写一份趋势总结并对比分析饮食影响"
    fast3 = FastLoopResult(
        handled=False, intent="health_report", actions=[],
        agent_result={"context_extra": "", "plan_steps": []},
    )
    slow = cb.slow_loop(user, fast3)
    check("slow uses cerebrum", bool(slow.text) and len(model.calls) >= 1, slow.text[:40])
    check("complex routes cloud", slow.route.get("target") == "cloud", str(slow.route))
    check("architecture status",
          cb.architecture_status()["architecture"] == "cerebellum_cerebrum_dual_loop")

    check("activate cloud", cerebrum.activate("cloud") and cerebrum.active_backend == "cloud")
    cerebrum.prefer_local()
    check("prefer local after cloud", cerebrum.active_backend == "local")


def main():
    print("Med-Agent self-check")
    print("ROOT =", ROOT)
    tests = [
        test_syntax,
        test_privacy,
        test_router,
        test_state_sync,
        test_power_policy_l2,
        test_confidence,
        test_edge_qos,
        test_web_template_and_hooks,
        test_device_and_scene_platform,
        test_session_lease_and_telemetry,
        test_flask_app_routes,
        test_agent_core_schedule,
        test_dual_loop,
    ]
    for fn in tests:
        try:
            fn()
        except Exception:
            global FAIL
            FAIL += 1
            ERRORS.append(f"EXCEPTION in {fn.__name__}:\n{traceback.format_exc()}")
            print(f"  EXC   {fn.__name__}")
            traceback.print_exc()

    print("\n" + "=" * 40)
    print(f"RESULT: {PASS} passed, {FAIL} failed")
    if ERRORS:
        print("Failures:")
        for e in ERRORS:
            print(e)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
