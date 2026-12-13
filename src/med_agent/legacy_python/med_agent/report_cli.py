import argparse
import os

from utils.long_term_memory import LongTermMemoryManager


def default_memory_root() -> str:
    ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
    return os.path.join(ros_home, 'med_agent_runtime', 'long_memory')


def main():
    parser = argparse.ArgumentParser(description='Generate Med-Agent weekly/monthly report from local memory.')
    parser.add_argument('--period', choices=['weekly', 'monthly'], default='weekly', help='Report period.')
    parser.add_argument('--date', default=None, help='Reference date (YYYY-MM-DD).')
    parser.add_argument('--memory-root', default=default_memory_root(), help='Long-term memory root directory.')
    args = parser.parse_args()

    memory = LongTermMemoryManager(memory_root=args.memory_root, logger=None)
    report = memory.generate_period_report(period=args.period, reference_day=args.date)

    if not report:
        print('No enough interaction records in the selected period.')
        return

    print(report['brief'])
    print(f"Saved to: {report['path']}")


if __name__ == '__main__':
    main()
