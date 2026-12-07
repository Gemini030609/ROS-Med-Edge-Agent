"""Personalized health advisor — assembles user profile, vital trends, and medical
knowledge into context-aware prompts for the LLM.

Two usage modes:
  1. Standalone: advisor.advise("我最近血压怎么样") → returns LLM response
  2. Context injection: advisor.build_health_context(user_query) → returns a string
     that can be prepended to the system prompt in an existing LLM conversation.
"""

import json
import os
from datetime import datetime, timedelta
from typing import Dict, List, Optional


class PersonalizedHealthAdvisor:
    """Wrap user profile + vital history + RAG into a health-aware prompt builder."""

    def __init__(
        self,
        model_client=None,
        vital_store=None,
        knowledge_base=None,
        user_profile_path: Optional[str] = None,
        language: str = "zh",
        logger=None,
    ):
        self.model_client = model_client
        self.vital_store = vital_store
        self.knowledge_base = knowledge_base
        self.language = language
        self.logger = logger

        if user_profile_path and os.path.exists(user_profile_path):
            self._profile_path = user_profile_path
        else:
            ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
            self._profile_path = os.path.join(ros_home, "med_agent_runtime", "long_memory", "profiles", "user_profile.json")

        self._profile_cache: Optional[Dict] = None
        self._profile_cache_time: float = 0.0

    # ---- public API ----

    def advise(self, user_query: str, history_turns: int = 4) -> Optional[str]:
        """Generate a standalone health-advice response."""
        if self.model_client is None:
            if self.logger:
                self.logger.error("PersonalizedHealthAdvisor: no model_client")
            return None

        system_prompt = self._build_system_prompt(user_query)
        messages = [{"role": "system", "content": system_prompt}]

        recent_history = self._get_recent_chat_history(history_turns)
        messages.extend(recent_history)
        messages.append({"role": "user", "content": user_query})

        try:
            response = self.model_client.chat_completion(messages)
            return response
        except Exception as exc:
            if self.logger:
                self.logger.error(f"Health advisor LLM call failed: {exc}")
            return None

    def build_health_context(self, user_query: str = "") -> str:
        """Return a compact context paragraph for injection into the system prompt.

        Call this from llm_node.get_llm_response() to enrich every conversation
        turn with up-to-date personal health context.
        """
        parts = []

        profile = self._load_user_profile()
        if profile:
            parts.append(self._format_profile(profile))

        vitals = self._get_recent_vitals_summary(days=7)
        if vitals:
            parts.append(vitals)

        if self.knowledge_base and user_query:
            kb = self._get_knowledge_snippet(user_query)
            if kb:
                parts.append(kb)

        return "\n\n".join(parts) if parts else ""

    def proactive_check(self) -> Optional[str]:
        """Generate a proactive health check-in message.

        Returns None if everything looks normal, otherwise returns a natural-language
        suggestion (e.g. medication reminder, follow-up nudge).
        """
        profile = self._load_user_profile()
        vitals = self._get_recent_vitals_summary(days=7)
        alerts = self._get_attention_items(days=3)

        if not alerts:
            return None

        prompt = (
            "你是用户的私人健康管家。用户最近有以下需要关注的情况：\n\n"
            f"{alerts}\n\n"
        )
        if profile:
            prompt += f"用户画像：{self._format_profile(profile)}\n\n"
        if vitals:
            prompt += f"近期体征：\n{vitals}\n\n"
        prompt += "请用一句亲切自然的中文，关心用户并给出简短建议。不要吓唬用户，保持温暖鼓励的语气。"

        try:
            return self.model_client.chat_completion([
                {"role": "system", "content": "你是一个温暖体贴的私人健康管家。"},
                {"role": "user", "content": prompt},
            ])
        except Exception as exc:
            if self.logger:
                self.logger.error(f"Proactive check failed: {exc}")
            return None

    # ---- context builders ----

    def _build_system_prompt(self, user_query: str) -> str:
        base = "你是一个专业的私人健康管家，拥有用户的个人健康档案和近期体征数据。请根据以下信息，用温暖、专业的中文回答用户的问题。"
        ctx = self.build_health_context(user_query)
        if ctx:
            return f"{base}\n\n以下是用户的个性化健康信息：\n\n{ctx}"
        return base

    # ---- data loaders ----

    def _load_user_profile(self) -> Optional[Dict]:
        import time
        if self._profile_cache and (time.time() - self._profile_cache_time) < 60:
            return self._profile_cache
        try:
            if os.path.exists(self._profile_path):
                with open(self._profile_path, "r", encoding="utf-8") as f:
                    self._profile_cache = json.load(f)
                self._profile_cache_time = time.time()
                return self._profile_cache
        except Exception as exc:
            if self.logger:
                self.logger.warning(f"Failed to load user profile: {exc}")
        return None

    def _format_profile(self, profile: Dict) -> str:
        lines = ["[用户画像]"]
        name = profile.get("name", "").strip()
        age = profile.get("age", "")
        gender = profile.get("gender", "")
        conditions = profile.get("health_conditions", [])
        allergies = profile.get("allergies", [])
        goals = profile.get("goals", [])
        habits = profile.get("habits", {})

        identity = ""
        if name:
            identity += name
        if age:
            identity += f"，{age}岁"
        if gender:
            identity += f"，{gender}"
        if identity:
            lines.append(f"基本信息：{identity.lstrip('，')}")

        if conditions:
            lines.append(f"已知健康问题：{' / '.join(conditions)}")
        if allergies:
            lines.append(f"过敏史：{' / '.join(allergies)}")
        if goals:
            lines.append(f"健康目标：{' / '.join(goals)}")

        if habits:
            habit_parts = []
            for k, v in habits.items():
                if v:
                    habit_parts.append(f"{k}: {v}")
            if habit_parts:
                lines.append(f"生活习惯：{'，'.join(habit_parts)}")

        return "\n".join(lines) if len(lines) > 1 else ""

    def _get_recent_vitals_summary(self, days: int = 7) -> str:
        if self.vital_store is None:
            return ""

        try:
            date_from = (datetime.now() - timedelta(days=days)).isoformat()
            records = self.vital_store.query(date_from=date_from, limit=200)
        except Exception as exc:
            if self.logger:
                self.logger.warning(f"Failed to query vitals: {exc}")
            return ""

        if not records:
            return ""

        by_type: Dict[str, List[Dict]] = {}
        for r in records:
            mt = r.get("metric_type") or r["metric_type"]
            by_type.setdefault(mt, []).append(r)

        lines = [f"[近期体征（最近{days}天）]"]
        for mt, recs in sorted(by_type.items()):
            vals = []
            for r in recs[-5:]:
                raw = r["metric_value"]
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw)
                    except Exception:
                        pass
                vals.append(raw)

            attention_count = sum(1 for r in recs if r.get("needs_attention") or r.get("needs_attention") == 1)
            latest_status = recs[-1].get("analysis_status", "")

            line = f"  {mt}（共{len(recs)}条"
            if attention_count:
                line += f"，{attention_count}条需关注"
            if latest_status:
                line += f"，最新: {latest_status}"
            line += "）"
            lines.append(line)

            if vals:
                lines.append(f"    最近几条数值: {json.dumps(vals, ensure_ascii=False)}")

        return "\n".join(lines) if len(lines) > 1 else ""

    def _get_attention_items(self, days: int = 3) -> str:
        if self.vital_store is None:
            return ""

        try:
            date_from = (datetime.now() - timedelta(days=days)).isoformat()
            records = self.vital_store.query(date_from=date_from, limit=200)
        except Exception:
            return ""

        attention_records = [r for r in records if r.get("needs_attention") or r.get("needs_attention") == 1]
        if not attention_records:
            return ""

        lines = []
        for r in attention_records[-5:]:
            mt = r.get("metric_type") or r["metric_type"]
            status = r.get("analysis_status", "异常")
            val = r.get("metric_value", "")
            if isinstance(val, bytes):
                val = val.decode("utf-8", errors="replace")
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except Exception:
                    pass
            lines.append(f"  - {mt}: {json.dumps(val, ensure_ascii=False)} [{status}]")

        return "\n".join(lines)

    def _get_knowledge_snippet(self, query: str) -> str:
        if self.knowledge_base is None:
            return ""
        try:
            ctx = self.knowledge_base.get_context_string(query, top_k=2)
            if ctx:
                return f"[相关医学知识]\n{ctx}"
        except Exception:
            pass
        return ""

    def _get_recent_chat_history(self, turns: int) -> List[Dict]:
        if self.model_client is None:
            return []
        history = [m for m in self.model_client.messages if m.get("role") in ("user", "assistant")]
        return history[-(turns * 2):]
