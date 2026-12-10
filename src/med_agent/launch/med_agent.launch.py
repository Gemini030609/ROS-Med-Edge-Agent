import os
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess, OpaqueFunction, LogInfo
from launch.substitutions import LaunchConfiguration


def _load_orin_runtime(pkg_share: str, workspace_root: str) -> dict:
    candidates = [
        os.path.join(pkg_share, 'config', 'orin_runtime.yaml'),
        os.path.join(workspace_root, 'src', 'med_agent', 'config', 'orin_runtime.yaml'),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            import yaml
            with open(path, encoding='utf-8') as f:
                return yaml.safe_load(f) or {}
        except Exception:
            pass
    return {}


def _affinity_env(rt: dict) -> dict:
    """Export MED_AGENT_AFFINITY_* from orin_runtime.yaml for with_affinity.sh."""
    env = {}
    nproc = os.cpu_count() or 6
    maps = (rt.get('cpu_affinity') or {})
    if nproc <= 4:
        key = 'orin_nano_4'
    elif nproc <= 6:
        key = 'orin_nano_6'
    else:
        key = 'desktop_8'
    role_map = maps.get(key) or maps.get('orin_nano_6') or {}
    for role, cores in role_map.items():
        env[f'MED_AGENT_AFFINITY_{role}'] = str(cores)
    nice = rt.get('nice') or {}
    for role, val in nice.items():
        env[f'MED_AGENT_NICE_{role}'] = str(val)
    llama = rt.get('llama') or {}
    if llama.get('threads') is not None:
        env['LLAMA_THREADS'] = str(llama['threads'])
    return env


def _build(context, *args, **kwargs):
    pkg_share = get_package_share_directory('med_agent')
    workspace_root = os.path.abspath(os.path.join(pkg_share, '..', '..', '..', '..'))
    venv_python = os.path.join(workspace_root, 'med-agent', 'bin', 'python')
    script_dir = os.path.join(workspace_root, 'src', 'med_agent', 'ros_scripts')
    params_file = os.path.join(pkg_share, 'config', 'med_agent_config.yaml')
    affinity_sh = os.path.join(workspace_root, 'scripts', 'with_affinity.sh')

    profile = LaunchConfiguration('profile').perform(context)
    affinity_arg = LaunchConfiguration('cpu_affinity').perform(context).lower()
    use_affinity = affinity_arg in ('1', 'true', 'yes', 'on')
    if os.environ.get('MED_AGENT_CPU_AFFINITY', '1').lower() in ('0', 'false', 'off'):
        use_affinity = False

    rt = _load_orin_runtime(pkg_share, workspace_root)
    if (rt.get('cpu_affinity') or {}).get('enabled') is False:
        use_affinity = False
    if use_affinity and not os.path.isfile(affinity_sh):
        use_affinity = False

    extra_env = _affinity_env(rt) if use_affinity else {}
    # Merge into process env for children
    child_env = dict(os.environ)
    child_env.update(extra_env)
    child_env['MED_AGENT_PROFILE'] = profile

    def wrap(role: str, cmd: list) -> list:
        if use_affinity:
            return [affinity_sh, role] + cmd
        return cmd

    nodes = []
    if use_affinity:
        nodes.append(LogInfo(msg=(
            f'[cpu_affinity] ON nproc={os.cpu_count()} map={extra_env.get("MED_AGENT_AFFINITY_asr", "?")}… '
            f'(orin_runtime.yaml / with_affinity.sh)'
        )))

    asr_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'asr_cpp_node')
    agent_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'agent_cpp_node')
    health_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'health_runtime_cpp_node')
    tts_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'tts_cpp_node')
    nodes.append(ExecuteProcess(
        cmd=wrap('asr', [
            asr_bin, '--ros-args', '-r', '__node:=asr_node',
            '--params-file', params_file,
        ]),
        output='screen', additional_env=child_env,
    ))

    nodes.append(ExecuteProcess(
        cmd=wrap('agent', [
            agent_bin,
            '--ros-args', '-r', '__node:=agent_node',
            '--params-file', params_file,
        ]),
        output='screen', additional_env=child_env,
    ))

    if os.path.isfile(tts_bin):
        nodes.append(ExecuteProcess(
            cmd=wrap('tts', [tts_bin, '--ros-args', '-r', '__node:=tts_node',
                             '--params-file', params_file]),
            output='screen', additional_env=child_env,
        ))

    web_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'web_ui_cpp_node')
    if os.path.isfile(web_bin):
        nodes.append(ExecuteProcess(
            cmd=wrap('web', [web_bin, '--ros-args', '-r', '__node:=web_ui_node', '--params-file', params_file]),
            output='screen', additional_env=child_env,
        ))

    if os.path.isfile(health_bin):
        nodes.append(ExecuteProcess(
            cmd=wrap('agent', [health_bin, '--ros-args', '-r', '__node:=health_runtime_node',
                               '--params-file', params_file]),
            output='screen', additional_env=child_env,
        ))
    health_analysis_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'health_analysis_cpp_node')
    if os.path.isfile(health_analysis_bin):
        nodes.append(ExecuteProcess(
            cmd=wrap('agent', [health_analysis_bin, '--ros-args', '-r', '__node:=health_analysis_node',
                               '--params-file', params_file]),
            output='screen', additional_env=child_env,
        ))
    rag_manager_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'rag_manager_cpp_node')

    vital_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'vital_daemon_cpp_node')
    reminder_bin = os.path.join(
        workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'reminder_cpp_node')
    if os.path.isfile(vital_bin):
        nodes.append(ExecuteProcess(
            cmd=wrap('agent', [vital_bin, '--ros-args', '-r', '__node:=vital_daemon', '--params-file', params_file]),
            output='screen', additional_env=child_env,
        ))
    if os.path.isfile(reminder_bin):
        nodes.append(ExecuteProcess(
            cmd=wrap('agent', [reminder_bin, '--ros-args', '-r', '__node:=reminder_node', '--params-file', params_file]),
            output='screen', additional_env=child_env,
        ))

    if profile in ('full', 'vision'):
        image_bin = os.path.join(
            workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'image_capture_cpp_node')
        vision_bin = os.path.join(
            workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'vision_bridge_cpp_node')
        if os.path.isfile(image_bin):
            nodes.append(ExecuteProcess(
                cmd=wrap('vision', [image_bin, '--ros-args', '-r', '__node:=image_capture_node', '--params-file', params_file]),
                output='screen', additional_env=child_env,
            ))
        if os.path.isfile(vision_bin):
            nodes.append(ExecuteProcess(
                cmd=wrap('vision', [vision_bin, '--ros-args', '-r', '__node:=vision_bridge_node', '--params-file', params_file]),
                output='screen', additional_env=child_env,
            ))

    if profile == 'full':
        if os.path.isfile(rag_manager_bin):
            nodes.append(ExecuteProcess(
                cmd=wrap('rag', [rag_manager_bin, '--ros-args', '-r', '__node:=rag_manager_node',
                                 '--params-file', params_file]),
                output='screen', additional_env=child_env,
            ))
        ota_bin = os.path.join(
            workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'ota_client_cpp_node')
        if os.path.isfile(ota_bin):
            nodes.append(ExecuteProcess(
                cmd=wrap('rag', [ota_bin, '--ros-args', '-r', '__node:=ota_client_node', '--params-file', params_file]),
                output='screen', additional_env=child_env,
            ))
        dash = os.path.join(
            workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'med_agent_dashboard')
        if os.path.isfile(dash) and (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
            nodes.append(ExecuteProcess(
                cmd=wrap('web', [dash]), output='screen', additional_env=child_env))
        cam = os.path.join(
            workspace_root, 'install', 'med_agent_cpp', 'lib', 'med_agent_cpp', 'nv_camera_node')
        if os.path.isfile(cam):
            nodes.append(ExecuteProcess(
                cmd=wrap('vision', [cam]), output='screen', additional_env=child_env))

    return nodes


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument(
            'profile',
            default_value='voice',
            description='voice=低显存语音Agent; vision=+皮肤/拍照; full=全部节点',
        ),
        DeclareLaunchArgument(
            'cpu_affinity',
            default_value='true',
            description='Orin 绑核（orin_runtime.yaml + taskset）；false 关闭',
        ),
        OpaqueFunction(function=_build),
    ])
