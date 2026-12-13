import os
import re
import yaml
from dataclasses import dataclass
from typing import Optional, List, Dict, Tuple
from enum import Enum
from datetime import datetime, timedelta


class HealthStatus(Enum):
    NORMAL = "normal"
    ELEVATED = "elevated"
    HIGH_STAGE1 = "high_stage1"
    HIGH_STAGE2 = "high_stage2"
    HIGH = "high"
    CRITICAL = "critical"
    LOW = "low"
    UNKNOWN = "unknown"


@dataclass
class HealthResult:
    status: HealthStatus
    level: int
    description: str
    advice: List[str]
    metrics: Dict
    needs_attention: bool
    followup_task: Optional[Dict] = None


class HealthDataParser:
    def __init__(self):
        self._known_medications = [
            '二甲双胍', '阿卡波糖', '格列美脲', '胰岛素', '氨氯地平', '缬沙坦',
            '厄贝沙坦', '美托洛尔', '氢氯噻嗪', '阿托伐他汀', '瑞舒伐他汀',
            '阿司匹林', '氯吡格雷', '奥美拉唑', '硝酸甘油', '华法林'
        ]

    def parse_blood_pressure(self, text: str) -> Optional[Dict]:
        patterns = [
            r'血压\s*(\d{2,3})\s*[/\s比]\s*(\d{2,3})',
            r'(\d{2,3})\s*/\s*(\d{2,3})',
            r'高压\s*(\d{2,3})\s*.*低压\s*(\d{2,3})',
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                systolic = int(match.group(1))
                diastolic = int(match.group(2))
                if 60 <= systolic <= 250 and 40 <= diastolic <= 150:
                    return {'systolic': systolic, 'diastolic': diastolic}
        return None

    def parse_blood_glucose(self, text: str) -> Optional[Dict]:
        patterns = [
            r'血糖\s*(\d{1,2}(?:\.\d+)?)',
            r'空腹血糖\s*(\d{1,2}(?:\.\d+)?)',
            r'餐后血糖\s*(\d{1,2}(?:\.\d+)?)',
            r'血糖值\s*(\d{1,2}(?:\.\d+)?)',
        ]
        context = 'random'
        if '空腹' in text:
            context = 'fasting'
        elif '餐后' in text or '饭后' in text:
            context = 'postprandial'

        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                value = float(match.group(1))
                if 1 <= value <= 35:
                    return {'value': value, 'context': context}
        return None

    def parse_sleep(self, text: str) -> Optional[Dict]:
        hour_pattern = r'(\d+(?:\.\d+)?)\s*(?:小时|h|个?[小多]时)'
        hour_match = re.search(hour_pattern, text)
        if hour_match:
            hours = float(hour_match.group(1))
            if 0 < hours <= 24:
                quality = 'unknown'
                if any(k in text for k in ['失眠', '睡不着', '睡眠差', '没睡好']):
                    quality = 'poor'
                elif any(k in text for k in ['睡得好', '睡得香', '一觉到天亮']):
                    quality = 'good'
                return {'hours': hours, 'quality': quality}

        time_pattern = r'(?:昨晚|昨天)?\s*(\d{1,2})\s*[点时]\s*(?:(\d{1,2})\s*[分分]?)?'
        time_match = re.search(time_pattern, text)
        if time_match:
            hour = int(time_match.group(1))
            minute = int(time_match.group(2)) if time_match.group(2) else 0
            return {'bedtime': f'{hour:02d}:{minute:02d}'}

        return None

    def parse_weight(self, text: str) -> Optional[Dict]:
        patterns = [
            r'体重\s*(\d{2,3}(?:\.\d+)?)',
            r'体重是\s*(\d{2,3}(?:\.\d+)?)\s*公?斤?',
            r'我的体重\s*(\d{2,3}(?:\.\d+)?)',
            r'体重现在\s*(\d{2,3}(?:\.\d+)?)',
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                weight = float(match.group(1))
                if 20 <= weight <= 300:
                    return {'weight_kg': weight}
        return None

    def parse_exercise(self, text: str) -> Optional[Dict]:
        minute_pattern = r'(\d{1,3})\s*(?:分钟|min|分|小时|h)'
        minute_match = re.search(minute_pattern, text)
        if minute_match:
            duration = int(minute_match.group(1))
            if duration <= 600:
                intensity = 'moderate'
                if any(k in text for k in ['剧烈', '高强度', '快跑', '冲刺']):
                    intensity = 'high'
                elif any(k in text for k in ['散步', '慢走', '轻度']):
                    intensity = 'low'
                return {'duration_minutes': duration, 'intensity': intensity}

        step_pattern = r'(\d{1,5})\s*(?:步|步走)'
        step_match = re.search(step_pattern, text)
        if step_match:
            steps = int(step_match.group(1))
            return {'steps': steps}

        return None

    def parse_diet(self, text: str) -> Optional[Dict]:
        diet_keywords = [
            '饮食', '吃饭', '吃了', '吃过', '早餐', '午餐', '晚餐', '早饭', '中饭', '午饭', '晚饭',
            '零食', '宵夜', '食物', '进食', '摄入', '餐', '饭',
            '低盐', '少盐', '清淡', '无盐', '低糖', '控糖', '无糖', '低脂', '少油',
            '素食', '吃素', '植物性', '高蛋白质', '高蛋白', '蛋白质',
            '暴饮暴食', '吃太多', '过量', '少量', '适量', '控制食量', '节食', '少吃', '饥饿'
        ]

        if not any(k in text for k in diet_keywords):
            return None

        diet = {'type': 'other'}

        if any(k in text for k in ['低盐', '少盐', '清淡', '无盐']):
            diet['type'] = 'low_salt'
        elif any(k in text for k in ['低糖', '控糖', '无糖']):
            diet['type'] = 'low_sugar'
        elif any(k in text for k in ['低脂', '少油']):
            diet['type'] = 'low_fat'
        elif any(k in text for k in ['素食', '吃素', '植物性']):
            diet['type'] = 'vegetarian'
        elif any(k in text for k in ['高蛋白质', '高蛋白', '蛋白质']):
            diet['type'] = 'high_protein'

        if any(k in text for k in ['暴饮暴食', '吃太多', '过量']):
            diet['amount'] = 'excessive'
        elif any(k in text for k in ['少量', '适量', '控制食量']):
            diet['amount'] = 'moderate'
        elif any(k in text for k in ['节食', '少吃', '饥饿']):
            diet['amount'] = 'insufficient'

        return diet

    def parse_heart_rate(self, text: str) -> Optional[Dict]:
        patterns = [
            r'心率\s*(\d{2,3})',
            r'心跳\s*(\d{2,3})',
            r'脉搏\s*(\d{2,3})',
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                hr = int(match.group(1))
                if 30 <= hr <= 200:
                    return {'heart_rate': hr}
        return None

    def parse_medication(self, text: str) -> List[Dict]:
        entities = []
        for name in self._known_medications:
            if name in text:
                entity = {'name': name}

                dosage_match = re.search(r'(\d+(?:\.\d+)?\s*(?:mg|毫克|片|粒|ml|毫升))', text)
                freq_match = re.search(r'(每天\d+[次服]|每日\d+[次服]|早晚各\d+[次服]|早晚|睡前|饭后)', text)
                entity['dosage'] = dosage_match.group(1) if dosage_match else ''
                entity['frequency'] = freq_match.group(1) if freq_match else ''

                if any(k in text for k in ['停药', '停用', '停止服用', '不吃了']):
                    entity['action'] = 'stop'
                elif any(k in text for k in ['服用', '在吃', '按时吃', '正在用药', '吃了', '开始吃', '服用']):
                    entity['action'] = 'start_or_continue'
                else:
                    entity['action'] = 'mention'

                entities.append(entity)

        return entities


class BloodPressureAnalyzer:
    def __init__(self, rules: Dict):
        self.rules = rules
        self.bp_rules = rules.get('blood_pressure', {})

    def analyze(self, systolic: int, diastolic: int) -> HealthResult:
        status, level, description = self._check_threshold(systolic, diastolic)
        advice = self.bp_rules.get('advice', {}).get(status.value, [])
        followup = self.bp_rules.get('followup', {}).get(status.value)

        task = None
        if followup:
            due_date = (datetime.now() + timedelta(days=followup.get('days', 1))).strftime('%Y-%m-%d')
            task = {
                'title': followup.get('title', ''),
                'category': followup.get('category', 'follow_up'),
                'due_date': due_date,
            }

        needs_attention = status in [HealthStatus.HIGH_STAGE2, HealthStatus.CRITICAL]

        return HealthResult(
            status=status,
            level=level,
            description=description,
            advice=advice,
            metrics={'systolic': systolic, 'diastolic': diastolic},
            needs_attention=needs_attention,
            followup_task=task
        )

    def _check_threshold(self, systolic: int, diastolic: int) -> Tuple[HealthStatus, int, str]:
        thresholds = self.bp_rules.get('thresholds', {})

        for level, (status_name, config) in enumerate([
            ('crisis', thresholds.get('crisis', {})),
            ('high_stage2', thresholds.get('high_stage2', {})),
            ('high_stage1', thresholds.get('high_stage1', {})),
            ('elevated', thresholds.get('elevated', {})),
            ('normal', thresholds.get('normal', {})),
        ], start=1):
            sys_range = config.get('systolic', [])
            dia_range = config.get('diastolic', [])
            if len(sys_range) >= 2 and len(dia_range) >= 2:
                if sys_range[0] <= systolic < sys_range[1] and dia_range[0] <= diastolic < dia_range[1]:
                    return HealthStatus(status_name), level, config.get('description', '')

        return HealthStatus.UNKNOWN, 0, '未知状态'


class BloodGlucoseAnalyzer:
    def __init__(self, rules: Dict):
        self.rules = rules
        self.glucose_rules = rules.get('blood_glucose', {})

    def analyze(self, value: float, context: str = 'fasting') -> HealthResult:
        if context == 'fasting':
            status, level, description = self._check_fasting(value)
            status_key = f'fasting_{status.value}'
        elif context == 'postprandial':
            status, level, description = self._check_postprandial(value)
            status_key = f'postprandial_{status.value}'
        else:
            status, level, description = self._check_random(value)
            status_key = f'random_{status.value}'

        advice = self.glucose_rules.get('advice', {}).get(status_key, [])
        followup = self.glucose_rules.get('followup', {})

        task = None
        if status == HealthStatus.ELEVATED:
            followup_config = followup.get('prediabetic', {})
            if followup_config:
                due_date = (datetime.now() + timedelta(days=followup_config.get('days', 3))).strftime('%Y-%m-%d')
                task = {
                    'title': followup_config.get('title', ''),
                    'category': followup_config.get('category', 'vital_sign'),
                    'due_date': due_date,
                }
        elif status == HealthStatus.HIGH:
            followup_config = followup.get('diabetic', {})
            if followup_config:
                due_date = (datetime.now() + timedelta(days=followup_config.get('days', 7))).strftime('%Y-%m-%d')
                task = {
                    'title': followup_config.get('title', ''),
                    'category': followup_config.get('category', 'follow_up'),
                    'due_date': due_date,
                }

        needs_attention = status in [HealthStatus.ELEVATED, HealthStatus.HIGH]

        return HealthResult(
            status=status,
            level=level,
            description=description,
            advice=advice,
            metrics={'value': value, 'context': context},
            needs_attention=needs_attention,
            followup_task=task
        )

    def _check_fasting(self, value: float) -> Tuple[HealthStatus, int, str]:
        config = self.glucose_rules.get('fasting', {})
        if config.get('diabetic', {}).get('range', [7.0, 30])[0] <= value < config.get('diabetic', {}).get('range', [7.0, 30])[1]:
            return HealthStatus.HIGH, 3, config.get('diabetic', {}).get('description', '')
        if config.get('prediabetic', {}).get('range', [6.1, 7.0])[0] <= value < config.get('prediabetic', {}).get('range', [6.1, 7.0])[1]:
            return HealthStatus.ELEVATED, 2, config.get('prediabetic', {}).get('description', '')
        if config.get('normal', {}).get('range', [3.9, 6.1])[0] <= value < config.get('normal', {}).get('range', [3.9, 6.1])[1]:
            return HealthStatus.NORMAL, 1, config.get('normal', {}).get('description', '')
        return HealthStatus.UNKNOWN, 0, '未知'

    def _check_postprandial(self, value: float) -> Tuple[HealthStatus, int, str]:
        config = self.glucose_rules.get('postprandial', {})
        if config.get('diabetic', {}).get('range', [11.1, 30])[0] <= value < config.get('diabetic', {}).get('range', [11.1, 30])[1]:
            return HealthStatus.HIGH, 3, config.get('diabetic', {}).get('description', '')
        if config.get('impaired', {}).get('range', [7.8, 11.1])[0] <= value < config.get('impaired', {}).get('range', [7.8, 11.1])[1]:
            return HealthStatus.ELEVATED, 2, config.get('impaired', {}).get('description', '')
        if config.get('normal', {}).get('range', [0, 7.8])[0] <= value < config.get('normal', {}).get('range', [0, 7.8])[1]:
            return HealthStatus.NORMAL, 1, config.get('normal', {}).get('description', '')
        return HealthStatus.UNKNOWN, 0, '未知'

    def _check_random(self, value: float) -> Tuple[HealthStatus, int, str]:
        return self._check_postprandial(value)


class SleepAnalyzer:
    def __init__(self, rules: Dict):
        self.rules = rules
        self.sleep_rules = rules.get('sleep', {})

    def analyze(self, hours: float, quality: str = 'unknown') -> HealthResult:
        duration_config = self.sleep_rules.get('duration_optimal', {})
        opt_range = duration_config.get('range', [7, 9])

        if opt_range[0] <= hours <= opt_range[1]:
            status = HealthStatus.NORMAL
            level = 1
            description = duration_config.get('description', '最佳睡眠时长')
            advice = ['睡眠充足，继续保持良好的作息习惯']
        elif hours < opt_range[0]:
            status = HealthStatus.LOW
            level = 2
            description = self.sleep_rules.get('duration_insufficient', {}).get('description', '睡眠不足')
            advice = self.sleep_rules.get('advice', {}).get('insufficient', [])
        else:
            status = HealthStatus.ELEVATED
            level = 2
            description = self.sleep_rules.get('duration_excessive', {}).get('description', '睡眠过多')
            advice = self.sleep_rules.get('advice', {}).get('excessive', [])

        if quality == 'poor' and status == HealthStatus.NORMAL:
            status = HealthStatus.ELEVATED
            level = 2
            advice = self.sleep_rules.get('advice', {}).get('poor_quality', [])

        needs_attention = status in [HealthStatus.LOW, HealthStatus.ELEVATED]

        return HealthResult(
            status=status,
            level=level,
            description=description,
            advice=advice,
            metrics={'hours': hours, 'quality': quality},
            needs_attention=needs_attention,
            followup_task=None
        )


class HealthAnalysisEngine:
    def __init__(self, rules_path: Optional[str] = None):
        if rules_path and os.path.exists(rules_path):
            with open(rules_path, 'r', encoding='utf-8') as f:
                self.rules = yaml.safe_load(f)
        else:
            self.rules = self._get_default_rules()

        self.parser = HealthDataParser()
        self.bp_analyzer = BloodPressureAnalyzer(self.rules)
        self.glucose_analyzer = BloodGlucoseAnalyzer(self.rules)
        self.sleep_analyzer = SleepAnalyzer(self.rules)

    def _get_default_rules(self) -> Dict:
        return {
            'blood_pressure': {
                'thresholds': {
                    'normal': {'systolic': [90, 120], 'diastolic': [60, 80], 'description': '正常血压'},
                    'elevated': {'systolic': [120, 130], 'diastolic': [80, 85], 'description': '正常高值'},
                    'high_stage1': {'systolic': [130, 140], 'diastolic': [85, 90], 'description': '高血压1级'},
                    'high_stage2': {'systolic': [140, 180], 'diastolic': [90, 120], 'description': '高血压2级'},
                    'crisis': {'systolic': [180, 300], 'diastolic': [120, 200], 'description': '高血压危象'},
                },
                'advice': {
                    'normal': ['继续保持良好的生活习惯'],
                    'elevated': ['注意低盐饮食', '适量运动'],
                    'high_stage1': ['调整生活方式', '密切监测', '必要时就医'],
                    'high_stage2': ['建议就医', '遵医嘱用药'],
                    'crisis': ['立即就医！'],
                },
            },
            'blood_glucose': {
                'fasting': {
                    'normal': {'range': [3.9, 6.1], 'description': '正常空腹血糖'},
                    'prediabetic': {'range': [6.1, 7.0], 'description': '糖尿病前期'},
                    'diabetic': {'range': [7.0, 30], 'description': '糖尿病范围'},
                },
                'advice': {
                    'fasting_normal': ['血糖控制良好'],
                    'fasting_prediabetic': ['调整饮食', '增加运动'],
                    'fasting_diabetic': ['尽快就医'],
                },
            },
            'sleep': {
                'duration_optimal': {'range': [7, 9], 'description': '最佳睡眠时长'},
                'advice': {
                    'insufficient': ['争取7-9小时睡眠', '规律作息'],
                    'excessive': ['保持适量运动'],
                    'poor_quality': ['改善睡眠环境', '睡前避免电子产品'],
                },
            },
        }

    def parse_text(self, text: str) -> Dict:
        result = {
            'type': None,
            'data': None,
        }

        bp = self.parser.parse_blood_pressure(text)
        if bp:
            return {'type': 'blood_pressure', 'data': bp}

        glucose = self.parser.parse_blood_glucose(text)
        if glucose:
            return {'type': 'blood_glucose', 'data': glucose}

        sleep = self.parser.parse_sleep(text)
        if sleep:
            return {'type': 'sleep', 'data': sleep}

        weight = self.parser.parse_weight(text)
        if weight:
            return {'type': 'weight', 'data': weight}

        exercise = self.parser.parse_exercise(text)
        if exercise:
            return {'type': 'exercise', 'data': exercise}

        diet = self.parser.parse_diet(text)
        if diet:
            return {'type': 'diet', 'data': diet}

        heart_rate = self.parser.parse_heart_rate(text)
        if heart_rate:
            return {'type': 'heart_rate', 'data': heart_rate}

        medications = self.parser.parse_medication(text)
        if medications:
            return {'type': 'medication', 'data': medications}

        return result

    def analyze(self, metric_type: str, value: Dict, context: Dict = None) -> HealthResult:
        if metric_type == 'blood_pressure':
            return self.bp_analyzer.analyze(value['systolic'], value['diastolic'])
        elif metric_type == 'blood_glucose':
            ctx = context.get('context', 'fasting') if context else 'fasting'
            return self.glucose_analyzer.analyze(value['value'], ctx)
        elif metric_type == 'sleep':
            hours = value.get('hours', 7)
            quality = value.get('quality', 'unknown')
            return self.sleep_analyzer.analyze(hours, quality)
        elif metric_type == 'weight':
            return HealthResult(
                status=HealthStatus.NORMAL,
                level=1,
                description='体重记录',
                advice=['已记录体重数据'],
                metrics=value,
                needs_attention=False,
            )
        elif metric_type == 'exercise':
            return HealthResult(
                status=HealthStatus.NORMAL,
                level=1,
                description='运动记录',
                advice=['已记录运动数据'],
                metrics=value,
                needs_attention=False,
            )
        elif metric_type == 'diet':
            return HealthResult(
                status=HealthStatus.NORMAL,
                level=1,
                description='饮食记录',
                advice=['已记录饮食信息'],
                metrics=value,
                needs_attention=False,
            )
        elif metric_type == 'heart_rate':
            hr = value.get('heart_rate', 75)
            status = HealthStatus.NORMAL
            advice = ['心率正常']
            if hr > 100:
                status = HealthStatus.ELEVATED
                advice = ['心率偏快，建议休息并监测']
            elif hr < 60:
                status = HealthStatus.LOW
                advice = ['心率偏慢，如无不适可继续观察']
            return HealthResult(
                status=status,
                level=1,
                description='心率记录',
                advice=advice,
                metrics=value,
                needs_attention=status != HealthStatus.NORMAL,
            )
        elif metric_type == 'medication':
            return HealthResult(
                status=HealthStatus.NORMAL,
                level=1,
                description='用药记录',
                advice=['已记录用药信息'],
                metrics={'medications': value},
                needs_attention=False,
            )

        return HealthResult(
            status=HealthStatus.UNKNOWN,
            level=0,
            description='未知类型',
            advice=['无法分析该类型数据'],
            metrics={},
            needs_attention=False,
        )

    def format_result(self, result: HealthResult) -> str:
        parts = []
        parts.append(f"状态: {result.description}")
        if result.advice:
            parts.append("建议:")
            for advice in result.advice:
                parts.append(f"- {advice}")
        if result.followup_task:
            parts.append(f"\n随访任务: {result.followup_task['title']}")
        return '\n'.join(parts)
