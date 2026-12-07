"""Host/PC dev launch — agent_node + web_ui, cloud LLM, no voice/ASR/TTS.

Uses system Python via ros2 run (no Jetson aarch64 venv, no CPU affinity).
"""

import os
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, LogInfo
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def _resolve_host_config(pkg_share: str) -> str:
    candidates = [
        os.path.join(pkg_share, 'config', 'med_agent_host_dev.yaml'),
        os.path.abspath(os.path.join(
            pkg_share, '..', '..', '..', '..',
            'src', 'med_agent', 'config', 'med_agent_host_dev.yaml')),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return candidates[0]


def generate_launch_description():
    pkg_share = get_package_share_directory('med_agent')
    host_config = _resolve_host_config(pkg_share)

    return LaunchDescription([
        DeclareLaunchArgument(
            'config',
            default_value=host_config,
            description='Host dev params (cloud LLM, no voice)',
        ),
        LogInfo(msg=(
            '[med_agent_host] PC dev — agent_node + web_ui | '
            f'config={host_config} | set DEEPSEEK_API_KEY or OPENAI_API_KEY'
        )),
        Node(
            package='med_agent',
            executable='agent_node',
            name='agent_node',
            parameters=[LaunchConfiguration('config')],
            output='screen',
        ),
        Node(
            package='med_agent',
            executable='web_ui_node',
            name='web_ui_node',
            parameters=[LaunchConfiguration('config')],
            output='screen',
        ),
    ])
