import rclpy
from rclpy.node import Node
from std_msgs.msg import String
from std_srvs.srv import Trigger
from med_agent_interfaces.srv import HealthAnalysisSrv, HealthParseSrv
from med_agent_interfaces.msg import HealthAnalysisResult, HealthParseResult
import os
from utils.health_analysis import HealthAnalysisEngine


class HealthAnalysisNode(Node):
    def __init__(self):
        super().__init__('health_analysis_node')
        self.declare_parameter('rules_path', '')
        self.rules_path = self.get_parameter('rules_path').get_parameter_value().string_value

        if not self.rules_path or not os.path.exists(self.rules_path):
            pkg_share = self.get_resource('med_agent')
            default_path = os.path.join(pkg_share, 'config', 'health_rules.yaml')
            if os.path.exists(default_path):
                self.rules_path = default_path

        self.get_logger().info(f'Health analysis engine initializing, rules: {self.rules_path}')

        try:
            self.engine = HealthAnalysisEngine(rules_path=self.rules_path if os.path.exists(self.rules_path) else None)
            self.get_logger().info('Health analysis engine initialized')
        except Exception as e:
            self.get_logger().error(f'Failed to initialize health analysis engine: {e}')
            self.engine = HealthAnalysisEngine()

        self._setup_communication()
        self.get_logger().info('Health Analysis Node ready')

    def _setup_communication(self):
        self.asr_sub = self.create_subscription(
            String,
            'asr_result',
            self.asr_callback,
            10
        )

        self.parse_srv = self.create_service(
            HealthParseSrv,
            'health_parse',
            self.parse_service_callback
        )

        self.analyze_srv = self.create_service(
            HealthAnalysisSrv,
            'health_analyze',
            self.analyze_service_callback
        )

        self.pub = self.create_publisher(HealthAnalysisResult, 'health_analysis_result', 10)

    def asr_callback(self, msg):
        text = msg.data
        self.get_logger().info(f'Parsing health data from ASR: {text}')

        parsed = self.engine.parse_text(text)

        if not parsed or not parsed.get('type'):
            return

        analysis_result = self.engine.analyze(parsed['type'], parsed['data'])

        result_msg = HealthAnalysisResult()
        result_msg.type = parsed['type']
        result_msg.status = analysis_result.status.value
        result_msg.level = analysis_result.level
        result_msg.description = analysis_result.description
        result_msg.needs_attention = analysis_result.needs_attention

        result_msg.advice = analysis_result.advice
        result_msg.metrics_json = str(analysis_result.metrics)

        if analysis_result.followup_task:
            result_msg.followup_task_title = analysis_result.followup_task.get('title', '')
            result_msg.followup_task_category = analysis_result.followup_task.get('category', '')
            result_msg.followup_task_due_date = analysis_result.followup_task.get('due_date', '')

        self.pub.publish(result_msg)
        self.get_logger().info(f'Published health analysis result: {analysis_result.status.value} - {analysis_result.description}')

    def parse_service_callback(self, request, response):
        text = request.text

        try:
            parsed = self.engine.parse_text(text)
            response.success = parsed.get('type') is not None
            response.parsed_type = parsed.get('type', '')
            response.parsed_data_json = str(parsed.get('data', {}))
            response.message = 'OK' if response.success else 'No health data found in text'
        except Exception as e:
            response.success = False
            response.parsed_type = ''
            response.parsed_data_json = '{}'
            response.message = f'Parse error: {str(e)}'

        return response

    def analyze_service_callback(self, request, response):
        metric_type = request.type
        value_json = request.value_json
        context_json = request.context_json

        import json
        try:
            value = json.loads(value_json) if value_json else {}
            context = json.loads(context_json) if context_json else {}
        except Exception:
            value = {}
            context = {}

        try:
            result = self.engine.analyze(metric_type, value, context)
            response.success = True
            response.status = result.status.value
            response.level = result.level
            response.description = result.description
            response.needs_attention = result.needs_attention
            response.advice = result.advice
            response.metrics_json = str(result.metrics)

            if result.followup_task:
                response.followup_task_title = result.followup_task.get('title', '')
                response.followup_task_category = result.followup_task.get('category', '')
                response.followup_task_due_date = result.followup_task.get('due_date', '')
            else:
                response.followup_task_title = ''
                response.followup_task_category = ''
                response.followup_task_due_date = ''

            response.message = 'OK'
        except Exception as e:
            response.success = False
            response.message = f'Analysis error: {str(e)}'

        return response


def main(args=None):
    rclpy.init(args=args)
    node = HealthAnalysisNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
