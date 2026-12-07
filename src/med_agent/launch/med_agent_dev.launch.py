"""Legacy dev launch — redirects to host profile (agent_node + web_ui, cloud LLM)."""

from launch import LaunchDescription
from launch.actions import IncludeLaunchDescription, LogInfo
from launch.launch_description_sources import PythonLaunchDescriptionSource
from ament_index_python.packages import get_package_share_directory
import os


def generate_launch_description():
    pkg_share = get_package_share_directory('med_agent')
    host_launch = os.path.join(pkg_share, 'launch', 'med_agent_host.launch.py')
    if not os.path.isfile(host_launch):
        host_launch = os.path.abspath(os.path.join(
            pkg_share, '..', '..', '..', '..',
            'src', 'med_agent', 'launch', 'med_agent_host.launch.py'))
    return LaunchDescription([
        LogInfo(msg='med_agent_dev.launch.py → med_agent_host.launch.py (PC dev)'),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(host_launch),
        ),
    ])
