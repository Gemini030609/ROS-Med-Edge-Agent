import json
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple


class LongTermMemoryManager:
    def __init__(
        self,
        memory_root: str,
        logger=None,
        language: str = 'zh',
        auto_followup_enabled: bool = True,
        followup_default_days: int = 1,
    ):
        self.memory_root = memory_root
        self.logger = logger
        self.language = language
        self.auto_followup_enabled = auto_followup_enabled
        self.followup_default_days = max(1, followup_default_days)

        self.conversations_dir = os.path.join(memory_root, 'conversations')
        self.summaries_dir = os.path.join(memory_root, 'summaries', 'daily')
        self.reports_weekly_dir = os.path.join(memory_root, 'reports', 'weekly')
        self.reports_monthly_dir = os.path.join(memory_root, 'reports', 'monthly')
        self.profile_dir = os.path.join(memory_root, 'profiles')
        self.profile_file = os.path.join(self.profile_dir, 'user_profile.json')

        self.management_dir = os.path.join(memory_root, 'management')
        self.task_file = os.path.join(self.management_dir, 'tasks.json')
        self.health_record_file = os.path.join(self.management_dir, 'health_records.jsonl')
        self.medication_file = os.path.join(self.management_dir, 'medications.json')

        self._vital_store = None

        self._stopwords = {
            '的', '了', '和', '与', '及', '是', '我', '你', '他', '她', '它',
            '我们', '你们', '他们', '这个', '那个', '可以', '需要',
            'this', 'that', 'for', 'with', 'from', 'have', 'has', 'your',
            'and', 'the', 'are', 'was', 'were', 'to', 'in', 'on', 'at'
        }

        self._known_medications = [
            '二甲双胍', '阿卡波糖', '胰岛素', '氨氯地平', '缬沙坦', '厄贝沙坦',
            '美托洛尔', '阿司匹林', '阿托伐他汀', '布洛芬', '对乙酰氨基酚',
            '奥美拉唑', '硝酸甘油', '华法林', '氯吡格雷'
        ]

        self._ensure_storage()
        self._ensure_profile()
        self._ensure_management_files()

    def _ensure_storage(self):
        os.makedirs(self.conversations_dir, exist_ok=True)
        os.makedirs(self.summaries_dir, exist_ok=True)
        os.makedirs(self.reports_weekly_dir, exist_ok=True)
        os.makedirs(self.reports_monthly_dir, exist_ok=True)
        os.makedirs(self.profile_dir, exist_ok=True)
        os.makedirs(self.management_dir, exist_ok=True)

    def _log_info(self, message: str):
        if self.logger:
            self.logger.info(message)

    def _log_warn(self, message: str):
        if not self.logger:
            return
        if hasattr(self.logger, 'warning'):
            self.logger.warning(message)
        elif hasattr(self.logger, 'warn'):
            self.logger.warn(message)
        else:
            self.logger.info(message)

    def _now_iso(self) -> str:
        return datetime.now().isoformat(timespec='seconds')

    def _ensure_profile(self):
        if os.path.exists(self.profile_file):
            return

        profile = {
            'name': '',
            'age': None,
            'gender': '',
            'preferred_language': self.language,
            'response_style': '简洁',
            'likes': [],
            'dislikes': [],
            'health_conditions': [],
            'allergies': [],
            'pregnant': False,
            'breastfeeding': False,
            'renal_function': None,
            'liver_function': None,
            'goals': [],
            'habit_patterns': {
                'diet': '',
                'exercise': '',
                'sleep': '',
                'smoking': '未知',
                'alcohol': '未知',
            },
            'updated_at': self._now_iso(),
        }
        self._save_json(self.profile_file, profile)

    def _ensure_management_files(self):
        if not os.path.exists(self.task_file):
            self._save_json(self.task_file, [])

        if not os.path.exists(self.medication_file):
            medication_state = {
                'active': [],
                'history': [],
                'updated_at': self._now_iso(),
            }
            self._save_json(self.medication_file, medication_state)

        if not os.path.exists(self.health_record_file):
            with open(self.health_record_file, 'a', encoding='utf-8'):
                pass

    def _load_json(self, file_path: str, default):
        if not os.path.exists(file_path):
            return default
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return default

    def _save_json(self, file_path: str, data):
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _append_jsonl(self, file_path: str, row: Dict):
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')

    def _read_jsonl(self, file_path: str) -> List[Dict]:
        if not os.path.exists(file_path):
            return []
        rows: List[Dict] = []
        with open(file_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
        return rows

    def _normalize_date(self, value: Optional[object]) -> date:
        if value is None:
            return date.today()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            return datetime.strptime(value, '%Y-%m-%d').date()
        raise ValueError(f'Unsupported date value: {value}')

    def _day_file(self, day_value: Optional[object] = None) -> str:
        day = self._normalize_date(day_value)
        return os.path.join(self.conversations_dir, f'{day.isoformat()}.jsonl')

    def _summary_file(self, day_value: Optional[object] = None) -> str:
        day = self._normalize_date(day_value)
        return os.path.join(self.summaries_dir, f'{day.isoformat()}.json')

    def _tokenize(self, text: str) -> List[str]:
        lowered = text.lower()
        en_tokens = re.findall(r'[a-z0-9]{2,}', lowered)
        zh_spans = re.findall(r'[\u4e00-\u9fff]{2,}', text)

        zh_tokens: List[str] = []
        for span in zh_spans:
            if len(span) <= 4:
                zh_tokens.append(span)
            else:
                for idx in range(len(span) - 1):
                    zh_tokens.append(span[idx:idx + 2])

        tokens = en_tokens + zh_tokens
        return [t for t in tokens if t and t not in self._stopwords]

    def _extract_keywords(self, text: str, top_n: int = 8) -> List[str]:
        tokens = self._tokenize(text)
        if not tokens:
            return []
        counter = Counter(tokens)
        return [item[0] for item in counter.most_common(top_n)]

    def _score_overlap(self, query_tokens: List[str], record_tokens: List[str]) -> float:
        if not query_tokens or not record_tokens:
            return 0.0
        q_counter = Counter(query_tokens)
        r_counter = Counter(record_tokens)
        overlap = sum(min(q_counter[t], r_counter.get(t, 0)) for t in q_counter)
        return overlap / (len(query_tokens) + 1)

    def _unique_keep_order(self, values: List[str], limit: int = 20) -> List[str]:
        seen = set()
        output = []
        for value in values:
            value = value.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            output.append(value)
            if len(output) >= limit:
                break
        return output

    def _load_profile(self) -> Dict:
        self._ensure_profile()
        return self._load_json(self.profile_file, {})

    def _save_profile(self, profile: Dict):
        profile['updated_at'] = self._now_iso()
        self._save_json(self.profile_file, profile)

    def _update_habit_patterns_from_user_text(self, user_text: str):
        profile = self._load_profile()
        habits = profile.get('habit_patterns', {})

        if any(k in user_text for k in ['低盐', '少盐', '清淡饮食']):
            habits['diet'] = '低盐/清淡'
        if any(k in user_text for k in ['低糖', '控糖']):
            habits['diet'] = '控糖'

        exercise_match = re.search(r'每周\s*([1-7])\s*次.*(?:运动|锻炼)', user_text)
        if exercise_match:
            habits['exercise'] = f"每周{exercise_match.group(1)}次运动"
        elif any(k in user_text for k in ['每天运动', '坚持运动']):
            habits['exercise'] = '每日运动'

        sleep_match = re.search(r'(\d{1,2})\s*点.*睡', user_text)
        if sleep_match:
            habits['sleep'] = f"常见入睡时间约{sleep_match.group(1)}:00"
        sleep_hour_match = re.search(r'(\d(?:\.\d)?)\s*小时.*睡', user_text)
        if sleep_hour_match:
            habits['sleep'] = f"平均睡眠时长约{sleep_hour_match.group(1)}小时"

        if any(k in user_text for k in ['不抽烟', '戒烟', '从不吸烟']):
            habits['smoking'] = '否'
        elif any(k in user_text for k in ['抽烟', '吸烟']):
            habits['smoking'] = '是'

        if any(k in user_text for k in ['不喝酒', '戒酒']):
            habits['alcohol'] = '否'
        elif any(k in user_text for k in ['喝酒', '饮酒']):
            habits['alcohol'] = '是'

        profile['habit_patterns'] = habits
        self._save_profile(profile)

    def _parse_health_metrics(self, text: str) -> Dict:
        metrics: Dict = {}

        bp_match = re.search(r'(?:血压|bp|BP)[^\d]{0,10}(\d{2,3})[^\d]{1,5}(\d{2,3})', text)
        if bp_match:
            metrics['blood_pressure'] = {
                'systolic': int(bp_match.group(1)),
                'diastolic': int(bp_match.group(2)),
            }

        glucose_match = re.search(r'(?:血糖)[^\d]{0,8}(\d{1,2}(?:\.\d+)?)', text)
        if glucose_match:
            metrics['blood_glucose'] = float(glucose_match.group(1))

        weight_match = re.search(r'(?:体重)[^\d]{0,8}(\d{2,3}(?:\.\d+)?)', text)
        if weight_match:
            metrics['weight_kg'] = float(weight_match.group(1))

        sleep_match = re.search(r'(?:睡了|睡眠|睡)[^\d]{0,8}(\d(?:\.\d+)?)\s*小时', text)
        if sleep_match:
            metrics['sleep_hours'] = float(sleep_match.group(1))

        exercise_match = re.search(r'(?:运动|锻炼|步行|跑步)[^\d]{0,8}(\d{1,3})\s*(?:分钟|min|分)', text)
        if exercise_match:
            metrics['exercise_minutes'] = int(exercise_match.group(1))

        hr_match = re.search(r'(?:心率)[^\d]{0,8}(\d{2,3})', text)
        if hr_match:
            metrics['heart_rate'] = int(hr_match.group(1))

        return metrics

    def set_vital_store(self, store):
        """Attach an optional SQLite VitalStore for dual-write."""
        self._vital_store = store

    def _record_health_data_from_text(self, text: str, source: str = 'user') -> Optional[Dict]:
        metrics = self._parse_health_metrics(text)
        if not metrics:
            return None

        row = {
            'timestamp': self._now_iso(),
            'source': source,
            **metrics,
        }
        self._append_jsonl(self.health_record_file, row)

        if self._vital_store is not None:
            try:
                store = self._vital_store
                for metric_key, metric_type in [
                    ("blood_pressure", "blood_pressure"),
                    ("blood_glucose", "blood_glucose"),
                    ("heart_rate", "heart_rate"),
                    ("sleep_hours", "sleep"),
                    ("weight_kg", "weight"),
                    ("exercise_minutes", "exercise"),
                ]:
                    if metric_key in metrics:
                        store.insert({
                            "timestamp": row["timestamp"],
                            "source": source,
                            "device_id": "",
                            "metric_type": metric_type,
                            "metric_value": {metric_key: metrics[metric_key]},
                            "unit": "",
                            "analysis_status": "",
                            "analysis_level": 0,
                            "needs_attention": 0,
                            "raw_text": text,
                        })
                        break
            except Exception:
                pass

        return row

    def _load_recent_health_records(self, days: int = 30) -> List[Dict]:
        all_rows = self._read_jsonl(self.health_record_file)
        if not all_rows:
            return []

        now = datetime.now()
        start = now - timedelta(days=days)
        results = []

        for row in all_rows:
            ts = row.get('timestamp', '')
            if not ts:
                continue
            try:
                row_time = datetime.fromisoformat(ts)
            except Exception:
                continue
            if row_time >= start:
                results.append(row)

        return results

    def _format_health_snapshot(self, days: int = 30) -> str:
        rows = self._load_recent_health_records(days=days)
        if not rows:
            return ''

        latest_bp = None
        latest_glucose = None
        latest_weight = None
        sleep_values = []
        exercise_values = []

        for row in rows:
            if 'blood_pressure' in row:
                latest_bp = row['blood_pressure']
            if 'blood_glucose' in row:
                latest_glucose = row['blood_glucose']
            if 'weight_kg' in row:
                latest_weight = row['weight_kg']
            if 'sleep_hours' in row:
                sleep_values.append(row['sleep_hours'])
            if 'exercise_minutes' in row:
                exercise_values.append(row['exercise_minutes'])

        parts = []
        if latest_bp:
            parts.append(f"最近血压: {latest_bp.get('systolic')}/{latest_bp.get('diastolic')} mmHg")
        if latest_glucose is not None:
            parts.append(f"最近血糖: {latest_glucose}")
        if latest_weight is not None:
            parts.append(f"最近体重: {latest_weight} kg")
        if sleep_values:
            avg_sleep = sum(sleep_values) / len(sleep_values)
            parts.append(f"近30天平均睡眠: {avg_sleep:.1f} 小时")
        if exercise_values:
            avg_ex = sum(exercise_values) / len(exercise_values)
            parts.append(f"近30天单次运动时长均值: {avg_ex:.1f} 分钟")

        return '\n'.join(parts)

    def _load_medications_state(self) -> Dict:
        self._ensure_management_files()
        return self._load_json(self.medication_file, {'active': [], 'history': [], 'updated_at': self._now_iso()})

    def _save_medications_state(self, state: Dict):
        state['updated_at'] = self._now_iso()
        self._save_json(self.medication_file, state)

    def _extract_medication_entities(self, text: str) -> List[Dict]:
        entities = []
        for name in self._known_medications:
            if name in text:
                entities.append({'name': name})

        action = 'mention'
        if re.search(r'(?:我|本人).{0,8}(?:已经|已|正在|目前).{0,4}(?:停药|停用|停止服用|不吃了)', text):
            action = 'stop'
        elif re.search(
            r'(?:我|本人).{0,8}(?:正在|目前|一直|长期|已经|已|每天|每日|在)'
            r'.{0,4}(?:服用|吃|用药)', text
        ):
            action = 'start_or_continue'

        dosage_match = re.search(r'(\d+(?:\.\d+)?\s*(?:mg|毫克|片|粒|ml|毫升))', text)
        freq_match = re.search(r'(每天\d次|每日\d次|早晚各\d次|早晚|睡前|饭后)', text)
        dosage = dosage_match.group(1) if dosage_match else ''
        frequency = freq_match.group(1) if freq_match else ''

        if not entities:
            generic_match = re.search(r'(?:服用|吃)([^，。！？,.]{1,20})', text)
            if generic_match:
                entities.append({'name': generic_match.group(1).strip()})

        for entity in entities:
            entity['action'] = action
            entity['dosage'] = dosage
            entity['frequency'] = frequency

        return entities

    def _update_medications_from_user_text(self, user_text: str) -> List[Dict]:
        entities = self._extract_medication_entities(user_text)
        entities = [entity for entity in entities if entity['action'] != 'mention']
        if not entities:
            return []

        state = self._load_medications_state()
        active = state.get('active', [])
        history = state.get('history', [])
        changed: List[Dict] = []

        for entity in entities:
            name = entity['name']
            action = entity['action']
            dosage = entity.get('dosage', '')
            frequency = entity.get('frequency', '')

            matched = None
            for item in active:
                if item.get('name') == name:
                    matched = item
                    break

            if action == 'stop':
                if matched:
                    active = [x for x in active if x.get('name') != name]
                    history.append({
                        'name': name,
                        'action': 'stop',
                        'timestamp': self._now_iso(),
                    })
                    changed.append({'name': name, 'action': 'stop'})
                continue

            if matched:
                if dosage:
                    matched['dosage'] = dosage
                if frequency:
                    matched['frequency'] = frequency
                matched['last_mentioned_at'] = self._now_iso()
                changed.append({'name': name, 'action': 'update'})
            else:
                new_item = {
                    'name': name,
                    'dosage': dosage,
                    'frequency': frequency,
                    'started_at': self._now_iso(),
                    'last_mentioned_at': self._now_iso(),
                }
                active.append(new_item)
                history.append({
                    'name': name,
                    'action': 'start',
                    'timestamp': self._now_iso(),
                })
                changed.append({'name': name, 'action': 'start'})

        state['active'] = active
        state['history'] = history[-200:]
        self._save_medications_state(state)
        return changed

    def _format_medication_snapshot(self) -> str:
        state = self._load_medications_state()
        active = state.get('active', [])
        if not active:
            return ''

        lines = []
        for item in active[:8]:
            dosage = item.get('dosage', '').strip()
            freq = item.get('frequency', '').strip()
            desc = item.get('name', '')
            if dosage:
                desc += f" {dosage}"
            if freq:
                desc += f" ({freq})"
            lines.append(f"- {desc}")

        return '\n'.join(lines)

    def _format_habit_snapshot(self) -> str:
        profile = self._load_profile()
        habits = profile.get('habit_patterns', {})
        if not habits:
            return ''

        parts = []
        if habits.get('diet'):
            parts.append(f"饮食习惯: {habits['diet']}")
        if habits.get('exercise'):
            parts.append(f"运动习惯: {habits['exercise']}")
        if habits.get('sleep'):
            parts.append(f"睡眠习惯: {habits['sleep']}")
        if habits.get('smoking') and habits['smoking'] != '未知':
            parts.append(f"吸烟情况: {habits['smoking']}")
        if habits.get('alcohol') and habits['alcohol'] != '未知':
            parts.append(f"饮酒情况: {habits['alcohol']}")

        return '\n'.join(parts)

    def _load_tasks(self) -> List[Dict]:
        self._ensure_management_files()
        tasks = self._load_json(self.task_file, [])
        return tasks if isinstance(tasks, list) else []

    def _save_tasks(self, tasks: List[Dict]):
        self._save_json(self.task_file, tasks)

    def _normalize_task_title(self, title: str) -> str:
        normalized = title.strip().lower()
        normalized = re.sub(r'\s+', '', normalized)
        normalized = re.sub(r'[，。！？,.；;：:]', '', normalized)
        return normalized

    def _next_task_id(self, existing_count: int) -> str:
        return f"tsk-{datetime.now().strftime('%Y%m%d%H%M%S')}-{existing_count + 1:03d}"

    def add_task(
        self,
        title: str,
        due_date: Optional[str] = None,
        category: str = 'follow_up',
        notes: str = '',
        source: str = 'manual',
        priority: str = 'normal',
    ) -> Dict:
        tasks = self._load_tasks()
        if due_date is None:
            due_date = (date.today() + timedelta(days=self.followup_default_days)).isoformat()

        dedup_title = self._normalize_task_title(title)
        for task in tasks:
            if task.get('status') != 'todo':
                continue
            if task.get('due_date') != due_date:
                continue
            if self._normalize_task_title(task.get('title', '')) == dedup_title:
                return task

        task = {
            'id': self._next_task_id(len(tasks)),
            'title': title,
            'category': category,
            'status': 'todo',
            'priority': priority,
            'due_date': due_date,
            'created_at': self._now_iso(),
            'completed_at': '',
            'notes': notes,
            'source': source,
        }

        tasks.append(task)
        self._save_tasks(tasks)
        return task

    def list_tasks(
        self,
        include_done: bool = False,
        due_on_or_before: Optional[date] = None,
        limit: Optional[int] = 20,
    ) -> List[Dict]:
        tasks = self._load_tasks()
        filtered = []

        for task in tasks:
            if not include_done and task.get('status') != 'todo':
                continue
            if due_on_or_before is not None:
                try:
                    due_value = datetime.strptime(task.get('due_date', ''), '%Y-%m-%d').date()
                except Exception:
                    continue
                if due_value > due_on_or_before:
                    continue
            filtered.append(task)

        def sort_key(item: Dict):
            status_rank = 0 if item.get('status') == 'todo' else 1
            due_value = item.get('due_date', '9999-99-99')
            return (status_rank, due_value, item.get('created_at', ''))

        filtered.sort(key=sort_key)
        if limit is not None:
            return filtered[:limit]
        return filtered

    def complete_task(self, task_ref: str) -> Optional[Dict]:
        tasks = self._load_tasks()
        if not tasks:
            return None

        target_index = None
        task_ref = str(task_ref).strip()

        if task_ref.isdigit():
            todo_tasks = [idx for idx, t in enumerate(tasks) if t.get('status') == 'todo']
            order = int(task_ref) - 1
            if 0 <= order < len(todo_tasks):
                target_index = todo_tasks[order]
        else:
            for idx, task in enumerate(tasks):
                if task.get('id') == task_ref:
                    target_index = idx
                    break

        if target_index is None:
            return None

        if tasks[target_index].get('status') == 'done':
            return tasks[target_index]

        tasks[target_index]['status'] = 'done'
        tasks[target_index]['completed_at'] = self._now_iso()
        self._save_tasks(tasks)
        return tasks[target_index]

    def _extract_followup_task_templates(self, user_text: str, assistant_text: str) -> List[Dict]:
        templates = []
        metrics = self._parse_health_metrics(user_text)

        if '高血压' in user_text or 'blood_pressure' in metrics:
            templates.append({
                'title': '明早测量并记录一次血压',
                'category': 'vital_sign',
                'notes': '长期高血压管理随访任务',
            })

        if '糖尿病' in user_text or '血糖' in user_text or 'blood_glucose' in metrics:
            templates.append({
                'title': '明天记录一次空腹血糖',
                'category': 'vital_sign',
                'notes': '血糖管理随访任务',
            })

        if any(k in user_text for k in ['失眠', '睡眠不好', '睡不着']):
            templates.append({
                'title': '今晚23:00前入睡并记录睡眠时长',
                'category': 'lifestyle',
                'notes': '睡眠改善随访任务',
            })

        if any(k in user_text for k in ['少运动', '缺乏运动', '想运动', '锻炼']):
            templates.append({
                'title': '明天完成至少30分钟中等强度运动',
                'category': 'lifestyle',
                'notes': '运动行为养成随访任务',
            })

        if any(k in user_text for k in ['吃药', '服药', '用药']) or any(k in assistant_text for k in ['按时服药', '用药']):
            templates.append({
                'title': '明天按时服药并记录是否有不适',
                'category': 'medication',
                'notes': '用药依从性随访任务',
            })

        if any(k in user_text for k in ['复查', '复诊']):
            templates.append({
                'title': '一周内安排复查并记录结果',
                'category': 'follow_up',
                'notes': '复查管理任务',
            })

        return templates

    def auto_plan_followups(self, user_text: str, assistant_text: str) -> List[Dict]:
        if not self.auto_followup_enabled:
            return []

        templates = self._extract_followup_task_templates(user_text, assistant_text)
        if not templates:
            return []

        created = []
        for template in templates:
            due = (date.today() + timedelta(days=self.followup_default_days)).isoformat()
            if template.get('title', '').startswith('一周内'):
                due = (date.today() + timedelta(days=7)).isoformat()
            task = self.add_task(
                title=template['title'],
                due_date=due,
                category=template.get('category', 'follow_up'),
                notes=template.get('notes', ''),
                source='auto',
                priority='normal',
            )
            created.append(task)

        if created:
            self._log_info(f'Auto follow-up tasks refreshed: {len(created)}')
        return created

    def format_reminder_list(self, limit: int = 10) -> str:
        tasks = self.list_tasks(include_done=False, limit=limit)
        if not tasks:
            return '当前没有待办提醒。你可以先聊一下你的健康计划，我会自动生成随访任务。'

        lines = ['以下是当前提醒列表（按截止日期）：']
        for idx, task in enumerate(tasks, 1):
            lines.append(
                f"{idx}. [{task.get('id')}] 截止 {task.get('due_date')} | {task.get('title')}"
            )

        lines.append('可说“完成任务 1”或“完成任务 tsk-xxxx”来标记完成。')
        return '\n'.join(lines)

    def format_due_review(self, reference_day: Optional[object] = None) -> str:
        today = self._normalize_date(reference_day)
        open_tasks = self.list_tasks(include_done=False, limit=None)
        if not open_tasks:
            return '当前没有待办提醒，到期回顾为空。'

        overdue = []
        due_today = []
        upcoming = []

        for task in open_tasks:
            try:
                due = datetime.strptime(task.get('due_date', ''), '%Y-%m-%d').date()
            except Exception:
                continue

            if due < today:
                overdue.append(task)
            elif due == today:
                due_today.append(task)
            elif due <= today + timedelta(days=2):
                upcoming.append(task)

        lines = [f'到期回顾（基准日: {today.isoformat()}）']
        lines.append(f'- 已逾期: {len(overdue)} 项')
        lines.append(f'- 今日到期: {len(due_today)} 项')
        lines.append(f'- 未来2天到期: {len(upcoming)} 项')

        if overdue:
            lines.append('逾期任务:')
            for task in overdue[:5]:
                lines.append(f"- [{task.get('id')}] {task.get('title')} (截止 {task.get('due_date')})")

        if due_today:
            lines.append('今日优先任务:')
            for task in due_today[:5]:
                lines.append(f"- [{task.get('id')}] {task.get('title')}")

        if not overdue and not due_today:
            lines.append('当前节奏不错，暂时没有紧急任务。')

        lines.append('建议：先处理逾期和今日任务，再安排后续两天计划。')
        return '\n'.join(lines)

    def _update_profile_from_user_text(self, user_text: str):
        profile = self._load_profile()

        name_patterns = [
            r'我叫([\w\u4e00-\u9fff]{1,16})',
            r'叫我([\w\u4e00-\u9fff]{1,16})',
        ]
        for pattern in name_patterns:
            match = re.search(pattern, user_text)
            if match:
                profile['name'] = match.group(1)
                break

        age_pattern = r'(?:我今年|我现在|我是)(\d{1,3})岁'
        age_match = re.search(age_pattern, user_text)
        if age_match:
            profile['age'] = int(age_match.group(1))

        if any(k in user_text for k in ['男', '男性', '男生', '先生']):
            profile['gender'] = '男'
        elif any(k in user_text for k in ['女', '女性', '女生', '女士']):
            profile['gender'] = '女'

        if '请用中文' in user_text or '用中文回答' in user_text:
            profile['preferred_language'] = 'zh'
        if 'please answer in english' in user_text.lower() or '请用英文' in user_text:
            profile['preferred_language'] = 'en'

        if any(key in user_text for key in ['简短', '简洁', '直接一点']):
            profile['response_style'] = '简洁'
        if any(key in user_text for key in ['详细', '展开', '解释清楚']):
            profile['response_style'] = '详细'

        likes = profile.get('likes', [])
        dislikes = profile.get('dislikes', [])
        goals = profile.get('goals', [])
        allergies = profile.get('allergies', [])
        conditions = profile.get('health_conditions', [])

        for match in re.findall(r'(?:我喜欢|我偏好)([^，。！？,.]{1,24})', user_text):
            likes.append(match)
        for match in re.findall(r'(?:我不喜欢|我不想要)([^，。！？,.]{1,24})', user_text):
            dislikes.append(match)
        for match in re.findall(r'(?:我的目标是|我希望|我想要)([^，。！？,.]{1,30})', user_text):
            goals.append(match)

        allergy_terms = ['花生', '海鲜', '牛奶', '鸡蛋', '阿司匹林', '青霉素']
        if '过敏' in user_text:
            for term in allergy_terms:
                if term in user_text:
                    allergies.append(term)

        condition_terms = ['高血压', '糖尿病', '冠心病', '哮喘', '失眠', '焦虑', '胃炎']
        for term in condition_terms:
            if term in user_text and any(marker in user_text for marker in ['我有', '我得了', '确诊', '长期']):
                conditions.append(term)

        profile['likes'] = self._unique_keep_order(likes)
        profile['dislikes'] = self._unique_keep_order(dislikes)
        profile['goals'] = self._unique_keep_order(goals)
        profile['allergies'] = self._unique_keep_order(allergies)
        profile['health_conditions'] = self._unique_keep_order(conditions)

        self._save_profile(profile)

    def record_interaction(self, user_text: str, assistant_text: str,
                           session_id: str = 'default', allow_derived_actions: bool = True):
        now = datetime.now()
        row = {
            'timestamp': now.isoformat(timespec='seconds'),
            'session_id': session_id,
            'user': user_text,
            'assistant': assistant_text,
            'keywords': self._extract_keywords(user_text + ' ' + assistant_text, top_n=10),
        }

        day_file = self._day_file(now.date())
        self._append_jsonl(day_file, row)

        self._update_profile_from_user_text(user_text)
        self._update_habit_patterns_from_user_text(user_text)
        self._record_health_data_from_text(user_text, source='user')
        if allow_derived_actions:
            self._update_medications_from_user_text(user_text)
            self.auto_plan_followups(user_text, assistant_text)

        # Keep daily summary always fresh for long-term retrieval.
        self.generate_daily_summary(now.date())

    def _collect_entries_between(self, start_day: date, end_day: date) -> List[Dict]:
        entries: List[Dict] = []
        cursor = start_day
        while cursor <= end_day:
            entries.extend(self._read_jsonl(self._day_file(cursor)))
            cursor += timedelta(days=1)
        return entries

    def get_related_history(self, query: str, top_k: int = 3, lookback_days: int = 60) -> List[Dict]:
        today = date.today()
        start_day = today - timedelta(days=lookback_days)
        candidates = self._collect_entries_between(start_day, today)

        query_tokens = self._tokenize(query)
        scored: List[Tuple[float, Dict]] = []

        for row in candidates:
            text = f"{row.get('user', '')} {row.get('assistant', '')}"
            row_tokens = row.get('keywords') or self._extract_keywords(text, top_n=10)
            score = self._score_overlap(query_tokens, row_tokens)
            if query and query in text:
                score += 0.3
            if score <= 0:
                continue
            scored.append((score, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in scored[:top_k]]

    def generate_daily_summary(self, day_value: Optional[object] = None) -> Optional[Dict]:
        day = self._normalize_date(day_value)
        rows = self._read_jsonl(self._day_file(day))
        if not rows:
            return None

        all_keywords = []
        highlights = []
        actions = []

        for row in rows:
            all_keywords.extend(row.get('keywords', []))
            user_text = row.get('user', '')
            if user_text:
                highlights.append(user_text[:80])
            if any(term in user_text for term in ['提醒', '计划', '复查', '吃药', '睡眠', '运动', '饮食']):
                actions.append(user_text[:80])

        keyword_counter = Counter(all_keywords)
        summary = {
            'date': day.isoformat(),
            'interaction_count': len(rows),
            'top_keywords': [k for k, _ in keyword_counter.most_common(10)],
            'highlights': highlights[:6],
            'actions': actions[:6],
            'updated_at': self._now_iso(),
        }

        self._save_json(self._summary_file(day), summary)
        return summary

    def get_relevant_summaries(self, query: str, top_k: int = 2, lookback_days: int = 30) -> List[Dict]:
        today = date.today()
        start_day = today - timedelta(days=lookback_days)
        query_tokens = self._tokenize(query)

        scored: List[Tuple[float, Dict]] = []
        cursor = start_day
        while cursor <= today:
            summary_path = self._summary_file(cursor)
            summary = self._load_json(summary_path, None)
            if summary:
                keywords = summary.get('top_keywords', [])
                score = self._score_overlap(query_tokens, keywords)
                summary_text = ' '.join(summary.get('highlights', []))
                if query and query in summary_text:
                    score += 0.2
                if score > 0:
                    scored.append((score, summary))
            cursor += timedelta(days=1)

        scored.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in scored[:top_k]]

    def get_personalization_prompt(self) -> str:
        profile = self._load_profile()
        parts: List[str] = []

        if profile.get('name'):
            parts.append(f"用户称呼: {profile['name']}")
        if profile.get('age'):
            parts.append(f"年龄: {profile['age']}岁")
        if profile.get('gender'):
            parts.append(f"性别: {profile['gender']}")
        if profile.get('preferred_language'):
            parts.append(f"语言偏好: {profile['preferred_language']}")
        if profile.get('response_style'):
            parts.append(f"回答风格偏好: {profile['response_style']}")
        if profile.get('health_conditions'):
            parts.append(f"已知健康情况: {', '.join(profile['health_conditions'])}")
        if profile.get('allergies'):
            parts.append(f"过敏信息: {', '.join(profile['allergies'])}")
        if profile.get('goals'):
            parts.append(f"近期目标: {', '.join(profile['goals'])}")
        if profile.get('likes'):
            parts.append(f"偏好: {', '.join(profile['likes'])}")
        if profile.get('dislikes'):
            parts.append(f"避免项: {', '.join(profile['dislikes'])}")

        habit_text = self._format_habit_snapshot()
        if habit_text:
            parts.append(f"行为习惯:\n{habit_text}")

        return '\n'.join(parts)

    def build_memory_context(self, query: str, top_k: int = 3) -> str:
        profile_text = self.get_personalization_prompt()
        history_rows = self.get_related_history(query=query, top_k=top_k)
        summary_rows = self.get_relevant_summaries(query=query, top_k=2)
        health_text = self._format_health_snapshot(days=30)
        medication_text = self._format_medication_snapshot()

        today = date.today()
        near_due_tasks = self.list_tasks(include_done=False, due_on_or_before=today + timedelta(days=2), limit=6)

        sections: List[str] = []
        if profile_text:
            sections.append(f"[用户画像]\n{profile_text}")

        if health_text:
            sections.append(f"[历史健康数据]\n{health_text}")

        if medication_text:
            sections.append(f"[用药情况]\n{medication_text}")

        if near_due_tasks:
            task_lines = []
            for task in near_due_tasks:
                task_lines.append(f"- {task.get('title')} (截止: {task.get('due_date')})")
            sections.append('[近期任务提醒]\n' + '\n'.join(task_lines))

        if history_rows:
            history_lines = []
            for row in history_rows:
                history_lines.append(
                    f"- {row.get('timestamp', '')}: 用户说“{row.get('user', '')}”; 助手答“{row.get('assistant', '')}”"
                )
            sections.append('[相关历史对话]\n' + '\n'.join(history_lines))

        if summary_rows:
            summary_lines = []
            for summary in summary_rows:
                date_value = summary.get('date', '')
                keywords = ', '.join(summary.get('top_keywords', [])[:6])
                summary_lines.append(
                    f"- {date_value}: 对话{summary.get('interaction_count', 0)}轮; 主题: {keywords}"
                )
            sections.append('[历史摘要]\n' + '\n'.join(summary_lines))

        context = '\n\n'.join(sections)
        if len(context) > 2500:
            return context[:2500]
        return context

    def _get_period_bounds(self, period: str, reference_day: date):
        if period == 'weekly':
            end_day = reference_day
            start_day = end_day - timedelta(days=6)
            return start_day, end_day

        if period == 'monthly':
            start_day = date(reference_day.year, reference_day.month, 1)
            if reference_day.month == 12:
                next_month = date(reference_day.year + 1, 1, 1)
            else:
                next_month = date(reference_day.year, reference_day.month + 1, 1)
            end_day = next_month - timedelta(days=1)
            return start_day, end_day

        raise ValueError(f'Unsupported period: {period}')

    def generate_period_report(self, period: str = 'weekly', reference_day: Optional[object] = None) -> Optional[Dict]:
        ref_day = self._normalize_date(reference_day)
        start_day, end_day = self._get_period_bounds(period, ref_day)
        rows = self._collect_entries_between(start_day, end_day)

        if not rows:
            return None

        day_set = {row.get('timestamp', '')[:10] for row in rows if row.get('timestamp')}
        all_keywords = []
        for row in rows:
            all_keywords.extend(row.get('keywords', []))

        top_keywords = [k for k, _ in Counter(all_keywords).most_common(12)]

        profile = self._load_profile()
        health_snapshot = self._format_health_snapshot(days=30)
        medication_snapshot = self._format_medication_snapshot()

        all_tasks = self.list_tasks(include_done=True, limit=None)
        done_count = len([t for t in all_tasks if t.get('status') == 'done'])
        todo_count = len([t for t in all_tasks if t.get('status') == 'todo'])

        report_title = '周报' if period == 'weekly' else '月报'
        report_lines = [
            f"# Med-Agent {report_title}",
            '',
            f"- 报告周期: {start_day.isoformat()} ~ {end_day.isoformat()}",
            f"- 生成时间: {self._now_iso()}",
            '',
            '## 1. 使用概览',
            f"- 总对话轮数: {len(rows)}",
            f"- 活跃天数: {len([d for d in day_set if d])}",
            '',
            '## 2. 主题统计',
            f"- 高频主题: {', '.join(top_keywords[:8]) if top_keywords else '无'}",
            '',
            '## 3. 用户画像快照',
            f"- 用户称呼: {profile.get('name') or '未记录'}",
            f"- 语言偏好: {profile.get('preferred_language') or '未记录'}",
            f"- 回答风格偏好: {profile.get('response_style') or '未记录'}",
            f"- 健康情况: {', '.join(profile.get('health_conditions', [])) or '未记录'}",
            f"- 过敏信息: {', '.join(profile.get('allergies', [])) or '未记录'}",
            f"- 近期目标: {', '.join(profile.get('goals', [])) or '未记录'}",
            '',
            '## 4. 健康与用药追踪',
            f"- 健康数据摘要: {health_snapshot or '未记录到有效指标'}",
            f"- 当前用药: {medication_snapshot.replace(chr(10), '; ') if medication_snapshot else '未记录'}",
            '',
            '## 5. 任务执行情况',
            f"- 已完成任务数: {done_count}",
            f"- 待办任务数: {todo_count}",
            '',
            '## 6. 代表性对话',
        ]

        for row in rows[-5:]:
            report_lines.append(f"- [{row.get('timestamp', '')}] 用户: {row.get('user', '')}")
            report_lines.append(f"  助手: {row.get('assistant', '')}")

        report_lines.extend([
            '',
            '## 7. 下阶段建议',
            '- 优先清理逾期任务，并保持每天至少一项健康记录。',
            '- 针对高频健康主题建立固定复盘问题，提高长期管理连续性。',
            '- 对用药相关对话增加“是否按时服药/是否有不适”跟踪。',
            '',
        ])

        report_content = '\n'.join(report_lines)

        if period == 'weekly':
            file_name = f"week_{start_day.isoformat()}_to_{end_day.isoformat()}.md"
            report_path = os.path.join(self.reports_weekly_dir, file_name)
        else:
            file_name = f"month_{ref_day.strftime('%Y-%m')}.md"
            report_path = os.path.join(self.reports_monthly_dir, file_name)

        os.makedirs(os.path.dirname(report_path), exist_ok=True)
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(report_content)

        brief = (
            f"{report_title}已生成：周期 {start_day.isoformat()} ~ {end_day.isoformat()}，"
            f"共 {len(rows)} 轮对话，任务完成 {done_count} 项，待办 {todo_count} 项。"
        )

        self._log_info(f'{report_title} generated: {report_path}')
        return {
            'period': period,
            'path': report_path,
            'brief': brief,
            'content': report_content,
            'start_day': start_day.isoformat(),
            'end_day': end_day.isoformat(),
            'interaction_count': len(rows),
        }
