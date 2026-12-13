"""Synchronize the C++ ROS workspace and run a remote build.

The password is read from stdin and is never stored in the workspace or output.
Only source/build files and the C++ probes are transferred; generated build and
historical result directories are left untouched.
"""

from __future__ import annotations

import getpass
import posixpath
import shlex
import sys
from pathlib import Path

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE_ROOT = "/home/jetson/Desktop/med-agent_ws"


def manifest() -> list[str]:
    paths: set[str] = set()
    roots = (
        ROOT / "src" / "med_agent_cpp",
    )
    for base in roots:
        for path in base.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                paths.add(path.relative_to(ROOT).as_posix())
    for relative in (
        "src/med_agent/launch/med_agent.launch.py",
        "src/med_agent/package.xml",
        "src/med_agent/config/med_agent_config.yaml",
        "test/cpp_agent_graph_hitl_probe.py",
        "test/cpp_health_analysis_probe.py",
        "test/cpp_health_runtime_probe.py",
        "test/cpp_deep_idle_monitor_probe.py",
        "test/cpp_cloud_live_probe.py",
        "test/cpp_duplicate_medication_probe.py",
        "test/cpp_claim_gap_probe.py",
        "test/cpp_vital_fastpath_probe.py",
        "test/jetson_synth_voice_session.py",
        "test/cpp_timeline_context_probe.py",
        "test/cpp_fast_log_probe.py",
        "test/cpp_display_card_probe.py",
        "test/cpp_session_probe.py",
        "test/cpp_device_check_probe.py",
        "test/cpp_resume_suffix_probe.py",
        "test/cpp_liver_audit_probe.py",
        "test/cpp_population_shield_probe.py",
        "test/cpp_timeline_alignment_probe.py",
        "test/cpp_cascade_gate_probe.py",
        "test/cpp_lease_timeout_probe.py",
        "test/cpp_power_cloud_first_probe.py",
        "test/cpp_clock_sync_probe.py",
        "test/cpp_action_count_probe.py",
        "test/cpp_lease_preempt_probe.py",
        "test/cpp_cloud_lease_hold_probe.py",
        "test/cpp_expired_cloud_lease_probe.py",
        "test/cpp_media_barrier_probe.py",
        "test/cpp_weak_network_probe.py",
        "test/cpp_excellent_medium_probe.py",
        "test/cpp_med_reminder_probe.py",
        "test/cpp_inferring_phase_probe.py",
        "test/cpp_handoff_phase_probe.py",
        "test/cpp_failed_phase_probe.py",
        "test/cpp_long_input_probe.py",
        "test/cpp_simple_cue_probe.py",
        "test/cpp_multihop_probe.py",
        "test/cpp_high_privacy_probe.py",
        "test/cpp_vital_dose_barrier_probe.py",
        "test/cpp_placeholder_restore_probe.py",
        "test/cpp_address_barrier_probe.py",
        "test/cpp_identity_barrier_probe.py",
        "test/cpp_skin_phrase_probe.py",
        "test/cpp_history_limit_probe.py",
        "test/cpp_spc_gate_probe.py",
        "test/cpp_spc_upgrade_probe.py",
        "test/cpp_six_point_probe.py",
        "test/cpp_eight_point_probe.py",
        "test/cpp_two_of_three_probe.py",
        "test/cpp_emergency_card_probe.py",
        "test/cpp_vital_semantic_probe.py",
        "test/cpp_interface_wake_probe.py",
        "test/cpp_cascade_compliance_probe.py",
        "test/cpp_display_scope_probe.py",
        "test/cpp_graph_context_probe.py",
        "test/cpp_dao_address_probe.py",
        "test/cpp_alert_voice_probe.py",
        "test/cpp_voice_shield_audit_probe.py",
        "test/cpp_liver_phrase_probe.py",
        "test/cpp_drug_alias_probe.py",
        "test/cpp_alias_interaction_probe.py",
        "test/cpp_low_confidence_voice_probe.py",
        "test/cpp_alcohol_interaction_probe.py",
        "test/cpp_contrast_interaction_probe.py",
        "test/cpp_cascade_threshold_probe.py",
        "test/cpp_verify_threshold_probe.py",
        "test/cpp_spc_sigma_probe.py",
        "test/cpp_daily_dose_probe.py",
        "test/cpp_spc_window_probe.py",
        "test/cpp_heart_semantic_probe.py",
        "test/cpp_heart_barrier_probe.py",
        "test/cpp_heart_restore_probe.py",
        "test/cpp_glucose_barrier_probe.py",
        "test/cpp_bp_band_probe.py",
        "test/cpp_history_vital_probe.py",
        "test/cpp_dose_band_probe.py",
        "test/cpp_daily_band_probe.py",
        "test/cpp_chinese_dose_probe.py",
        "test/cpp_chinese_vital_probe.py",
        "test/cpp_chinese_heart_probe.py",
        "test/cpp_spoken_bp_barrier_probe.py",
        "test/cpp_chinese_phone_probe.py",
        "test/cpp_chinese_id_probe.py",
        "test/cpp_chinese_dose_shield_probe.py",
        "test/cpp_chinese_address_probe.py",
        "test/cpp_contact_record_probe.py",
        "test/cpp_embodiment4_shield_probe.py",
        "test/cpp_recognition_barrier_probe.py",
        "test/cpp_cross_device_clock_probe.py",
        "test/cpp_raw_vital_clock_probe.py",
        "test/cpp_fact_support_probe.py",
        "test/cpp_eight_point_low_probe.py",
        "test/cpp_structured_shield_probe.py",
        "test/cpp_dose_change_probe.py",
        "test/cpp_emergency_risk_probe.py",
        "test/cpp_emergency_extend_probe.py",
        "test/cpp_cloud_fragment_probe.py",
        "test/cpp_glucose_semantic_probe.py",
        "src/med_agent/config/medication_safety_rules.json",
        "test/tts_cpp_topic_smoke.sh",
        "rag_manager_cpp_test.sh",
    ):
        if (ROOT / relative).is_file():
            paths.add(relative)
    return sorted(paths)


def mkdirs(sftp: paramiko.SFTPClient, path: str) -> None:
    pieces = path.strip("/").split("/")
    current = ""
    for piece in pieces:
        current += "/" + piece
        try:
            sftp.stat(current)
        except FileNotFoundError:
            sftp.mkdir(current)


def main() -> int:
    password = (getpass.getpass("Jetson password: ") if sys.stdin.isatty()
                else sys.stdin.readline().rstrip("\r\n"))
    if not password:
        print("missing password", file=sys.stderr)
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password,
                   timeout=12, banner_timeout=12, auth_timeout=12)
    try:
        sftp = client.open_sftp()
        try:
            files = manifest()
            for relative in files:
                destination = posixpath.join(REMOTE_ROOT, relative)
                mkdirs(sftp, posixpath.dirname(destination))
                sftp.put(str(ROOT / relative), destination)
        finally:
            sftp.close()

        command = (
            "source /opt/ros/humble/setup.bash && "
            f"cd {shlex.quote(REMOTE_ROOT)} && "
            "colcon build --packages-select med_agent_cpp "
            "--cmake-args -DBUILD_DASHBOARD=OFF -DBUILD_NV_CAMERA=OFF"
        )
        _, stdout, stderr = client.exec_command(
            "bash -lc " + shlex.quote(command), timeout=900)
        output = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")
        code = stdout.channel.recv_exit_status()
        print(output, end="")
        print(error, file=sys.stderr, end="")
        print(f"SYNC_FILES={len(files)}")
        print(f"BUILD_RC={code}")
        return code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
