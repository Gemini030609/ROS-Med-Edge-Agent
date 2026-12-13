from setuptools import setup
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


# This package used to ship the Python reference implementation of the nodes.
# That code now lives under legacy_python/ and is not installed; the runtime
# stack is the C++ package (med_agent_cpp). Only shared assets are installed.
setup(
    name=package_name,
    version='0.0.0',
    packages=[],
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
        *collect_data_files('templates', 'templates'),
    ],
    zip_safe=True,
    maintainer='jetson',
    maintainer_email='jetson@todo.todo',
    description='Shared assets (config, knowledge base, models, launch) for the C++ med-agent stack',
    license='TODO: License declaration',
)
