import rclpy
from rclpy.node import Node
from std_msgs.msg import String
from med_agent_interfaces.msg import HealthAnalysisResult
from std_srvs.srv import Trigger
from datetime import datetime, date, timedelta
import os
from utils.long_term_memory import LongTermMemoryManager


class ReminderNode(Node):
    def __init__(self):
        super().__init__('reminder_node')
        self.declare_parameter('memory_root', '')
        memory_root = self.get_parameter('memory_root').get_parameter_value().string_value

        ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
        self.runtime_root = os.path.join(ros_home, 'med_agent_runtime')
        os.makedirs(self.runtime_root, exist_ok=True)

        if not memory_root:
            memory_root = os.path.join(self.runtime_root, 'long_memory')

        try:
            self.memory = LongTermMemoryManager(
                memory_root=memory_root,
                logger=self.get_logger(),
                language='zh',
                auto_followup_enabled=True,
                followup_default_days=1,
            )
            self.get_logger().info('Long-term memory initialized')
        except Exception as e:
            self.get_logger().error(f'Failed to initialize long-term memory: {e}')
            self.memory = None

        self._setup_communication()
        self.get_logger().info('Reminder Node ready')

    def _setup_communication(self):
        self.health_sub = self.create_subscription(
            HealthAnalysisResult,
            'health_analysis_result',
            self.health_analysis_callback,
            10
        )

        self.tts_pub = self.create_publisher(String, 'tts_text_input', 10)
        self.text_pub = self.create_publisher(String, 'text_response', 10)

        self.check_reminders_srv = self.create_service(
            Trigger,
            'check_reminders',
            self.check_reminders_callback
        )

    def health_analysis_callback(self, msg):
        if not self.memory:
            return

        if msg.needs_attention and msg.followup_task_title:
            try:
                task = self.memory.add_task(
                    title=msg.followup_task_title,
                    due_date=msg.followup_task_due_date or (date.today() + timedelta(days=1)).isoformat(),
                    category=msg.followup_task_category or 'follow_up',
                    source='health_analysis',
                    priority='high' if msg.status == 'high_stage2' or msg.status == 'critical' else 'normal',
                )
                self.get_logger().info(f'Created followup task: {task.get("title")}')
            except Exception as e:
                self.get_logger().error(f'Failed to create followup task: {e}')

    def check_reminders_callback(self, request, response):
        try:
            reminder_text = self._check_due_reminders()
            if reminder_text:
                self.text_pub.publish(String(data=reminder_text))
                self.tts_pub.publish(String(data=reminder_text))
                response.success = True
                response.message = 'Reminders checked and published'
            else:
                response.success = True
                response.message = 'No active reminders'
        except Exception as e:
            response.success = False
            response.message = f'Error checking reminders: {str(e)}'
        return response

    def _check_due_reminders(self) -> str:
        if not self.memory:
            return ''

        today = date.today()
        tasks = self.memory.list_tasks(include_done=False, due_on_or_before=today + timedelta(days=1), limit=10)

        if not tasks:
            return ''

        overdue = []
        due_today = []
        due_tomorrow = []

        for task in tasks:
            try:
                due = datetime.strptime(task.get('due_date', ''), '%Y-%m-%d').date()
            except Exception:
                continue

            if due < today:
                overdue.append(task)
            elif due == today:
                due_today.append(task)
            elif due == today + timedelta(days=1):
                due_tomorrow.append(task)

        parts = []
        if overdue:
            parts.append('⚠️ 您有逾期未完成的提醒：')
            for task in overdue[:3]:
                parts.append(f"- {task.get('title')}（截止日期：{task.get('due_date')}）")
        
        if due_today:
            parts.append('\n📅 今日需要完成：')
            for task in due_today[:3]:
                parts.append(f"- {task.get('title')}")
        
        if due_tomorrow:
            parts.append('\n⏰ 明天提醒：')
            for task in due_tomorrow[:2]:
                parts.append(f"- {task.get('title')}")

        if parts:
            parts.append('\n可说“完成任务 1”来标记完成')
            return '\n'.join(parts)
        return ''


def main(args=None):
    rclpy.init(args=args)
    node = ReminderNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
