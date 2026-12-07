from setuptools import find_packages, setup
import os
from glob import glob

package_name = 'med_agent'


def collect_data_files(source_dir, target_subdir):
    data_files = []
    if not os.path.isdir(source_dir):
        return data_files

    for root, _, files in os.walk(source_dir):
        if not files:
            continue

        rel_path = os.path.relpath(root, source_dir)
        target_dir = os.path.join('share', package_name, target_subdir)
        if rel_path != '.':
            target_dir = os.path.join(target_dir, rel_path)

        source_files = [os.path.join(root, f) for f in files]
        data_files.append((target_dir, source_files))

    return data_files

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'launch'), glob('launch/*.launch.py')),
        (os.path.join('share', package_name, 'config'),
         glob('config/*.yaml') + glob('config/*.json') + glob('config/*.ini')),
        (os.path.join('share', package_name, 'docs'), glob('docs/*.md')),
        *collect_data_files('resources_file', 'resources_file'),
        *collect_data_files('MODELS', 'MODELS'),
        *collect_data_files('knowledge_base', 'knowledge_base'),
        *collect_data_files('knowledge_graph', 'knowledge_graph'),
        *collect_data_files('scripts', 'scripts'),
        *collect_data_files('templates', 'templates'),
    ],
    install_requires=[
        'setuptools', 'numpy', 'openai', 'ollama', 'PyYAML', 'piper-tts',
        'vosk', 'pymilvus[milvus-lite]', 'opencv-python', 'requests',
        # Keep the web stack compatible with the Python 3.10 runtime used by
        # the Jetson image.  Newer bidict releases require Python 3.11+.
        'Flask>=2.2,<4',
        'flask-socketio>=5.3,<5.7',
        'python-socketio>=5.11,<5.12',
        'python-engineio>=4.9,<4.10',
        'bidict>=0.23,<0.24',
    ],
    extras_require={
        'rag_vector': ['pymilvus[milvus-lite]'],
    },
    zip_safe=True,
    maintainer='jetson',
    maintainer_email='jetson@todo.todo',
    description='ROS2 voice assistant package with ASR, LLM, and TTS integration',
    license='TODO: License declaration',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'asr_node = med_agent.asr_node:main',
            'llm_node = med_agent.llm_node:main',
            'tts_node = med_agent.tts_node:main',
            'health_analysis_node = med_agent.health_analysis_node:main',
            'reminder_node = med_agent.reminder_node:main',
            'memory_report = med_agent.report_cli:main',
            'rag_demo = med_agent.milvus_lite_rag_demo:main',
            'rag_ask = med_agent.rag_qa_cli:main',
            'vital_daemon = utils.vital_daemon.daemon_node:main',
            'vital_input = utils.vital_daemon.cli_input:main',
            'simulate_vital = med_agent.simulate_vital:main',
            'image_capture_node = med_agent.image_capture_node:main',
            'vision_bridge_node = med_agent.vision_bridge_node:main',
            'qt_ui_node = med_agent.qt_ui_node:main',
            'web_ui_node = med_agent.web_ui_node:main',
            'agent_node = med_agent.agent_node:main',
            'rag_manager_node = med_agent.rag_manager_node:main',
            'ota_client_node = med_agent.ota_client_node:main',
            'health_runtime_node = med_agent.health_runtime_node:main',
        ],
    },
)
