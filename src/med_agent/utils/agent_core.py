"""Agent Core — intent parsing, tool dispatch, plan execution, memory orchestration.

The AgentCore converts the system from a "ASR→LLM→TTS pipe" into a multi-loop
asynchronous control system: intent → plan → tool calls → aggregate → respond.
"""

import json
import os
import re
import time
import threading
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Callable, Any


class Tool:
    """A callable capability that the Agent can dispatch to."""

    def __init__(self, name: str, description: str, func: Callable,
                 parameters: Dict = None, requires_confirmation: bool = False):
        self.name = name
        self.description = description
        self.func = func
        self.parameters = parameters or {}
        self.requires_confirmation = requires_confirmation

    def to_prompt_desc(self) -> str:
        return f"- {self.name}: {self.description}"

    def __call__(self, **kwargs):
        return self.func(**kwargs)


class AgentCore:
    """Central orchestrator for Med-Agent.

    Responsibilities:
      1. Parse user intent → classify into action categories
      2. Select and dispatch tools based on intent
      3. Execute multi-step plans when needed
      4. Orchestrate memory retrieval (RAG + long-term + vitals)
      5. Assemble final context for LLM generation
    """

    # ---- intent categories (rule-based for reliability) ----

    # Order matters: first match wins. reminder/emergency before medication
    # so "提醒我明天吃药" is reminder_set, not medication Q&A.
    INTENT_PATTERNS = {
        "emergency": [
            "胸.*痛", "喘不上气", "呼吸困难", "晕倒", "中风", "出血",
            "说不出话", "半边.*麻", "急救",
        ],
        "skin_check": [
            "看一下", "拍.*皮肤", "测.*皮肤", "皮肤.*检测", "皮肤.*怎么样",
            "红疹", "皮疹", "疙瘩", "斑点", "斑块", "痣", "红肿", "瘙痒",
            "脱皮", "伤口", "水泡", "溃烂", "发红", "过敏", "起了个", "长了个",
            "面部.*情况", "分析.*面部", "看看.*脸", "看看.*皮肤",
            "脸.*怎么", "皮肤.*分析", "拍.*脸", "拍.*照",
        ],
        "reminder_set": [
            "提醒.*我", "叫.*我.*吃药", "闹钟", "定时(?:提醒|叫|吃药|服药)", "定(?:个|一个)?时间", "几.*点.*吃",
            "记得.*提醒", "别忘了", "提醒.*吃药",
        ],
        "vital_signs": [
            "血压", "血糖", "心率", "体温", "血氧", "spo2", "量.*压",
            "测.*血糖", "测.*温", "今天.*怎么样", "最近.*身体",
            "血糖.*波动", "血糖.*分析", "血糖.*情况", "血糖.*记录",
            "血糖.*怎么", "血糖.*高", "血糖.*低",
        ],
        "medication": [
            "吃药", "服药", "药片", "药物", "一次.*吃.*粒", "说明书",
            "怎么吃", "什么药", "忘.*吃药", "药.*提醒",
        ],
        "diet_advice": [
            "吃什么", "饮食", "食谱", "不能吃", "忌口", "营养", "减肥",
            "控制.*食", "低盐", "低糖", "低脂",
        ],
        "health_report": [
            "周报", "月报", "总结", "报告", "最近.*情况", "整体.*状况",
        ],
    }

    def __init__(self, model_client=None, rag=None, long_memory=None,
                 vital_store=None, skin_store=None, logger=None,
                 use_function_calling: bool = False,
                 runtime_ctx=None, medication_guard=None, reminder_store=None,
                 approval_gate=None):
        self.model_client = model_client
        self.rag = rag
        self.long_memory = long_memory
        self.vital_store = vital_store
        self.skin_store = skin_store
        self.logger = logger
        self.use_function_calling = use_function_calling
        self.runtime_ctx = runtime_ctx  # C++ RuntimeContext for fast KV cache
        self.medication_guard = medication_guard
        self.reminder_store = reminder_store
        self.approval_gate = approval_gate

        self.tools: Dict[str, Tool] = {}
        self._register_builtin_tools()

        # Active plan (multi-step)
        self._active_plan: List[Dict] = []
        self._plan_step = 0

        # Pending tasks (proactive reminders)
        self._task_queue: List[Dict] = (reminder_store.tasks if reminder_store is not None else [])

        # Session memory
        self._session_context: Dict[str, Any] = {}
        self._conversation_history: List[Dict] = []  # multi-turn
        self._session_id: Optional[str] = None
        self._session_start: Optional[datetime] = None
        self._new_session()

        self._base_system_prompt = (
            "你是一个运行在Jetson边缘设备上的个人医疗管家。"
            "你不是医生，不能诊断疾病或推荐药物。"
            "只能依据用户明确提供或工具实际返回的数据描述个人记录和变化。"
            "缺少对应记录时要明确说明无法判断，不得声称已查看记录，"
            "也不得编造个人数值、趋势或事件。知识库只提供通用知识，不能充当个人记录。"
            "你的回答应该温暖、专业、简洁，用中文。"
        )

    # ---- public API ----

    def process(self, user_text: str) -> Dict:
        """Main entry point. Returns a response dict with actions to take."""
        import re

        result = {
            "intent": "general_chat",
            "tools_called": [],
            "plan_steps": [],
            "response_text": "",
            "tts_text": "",
            "actions": [],
        }

        # ---- Function-calling path (方式B: LLM decides tools) ----
        if self.use_function_calling and self.model_client:
            fc_result = self._try_function_calling(user_text)
            if fc_result is not None:
                return fc_result
            # Fall through to rule-based if function-calling fails

        # ---- Rule-based path (方式A: pattern matching) ----
        for category, patterns in self.INTENT_PATTERNS.items():
            if any(re.search(p, user_text) for p in patterns):
                result["intent"] = category
                break

        intent = result["intent"]

        if self.logger:
            self.logger.info(f"Agent intent: {intent} ← '{user_text[:60]}'")

        if intent == "skin_check":
            result = self._handle_skin_check(user_text, result)
        elif intent == "vital_signs":
            result = self._handle_vital_signs(user_text, result)
        elif intent == "medication":
            result = self._handle_medication(user_text, result)
        elif intent == "diet_advice":
            context = self._build_context(user_text)
            result = self._handle_diet_advice(user_text, context, result)
        elif intent == "health_report":
            context = self._build_context(user_text)
            result = self._handle_health_report(user_text, context, result)
        elif intent == "reminder_set":
            result = self._handle_reminder(user_text, result)
        elif intent == "emergency":
            result = self._handle_emergency(user_text, result)
        else:
            context = self._build_context(user_text)
            result = self._handle_general_chat(user_text, context, result)

        return result

    # ---- function-calling engine ----

    def _try_function_calling(self, user_text: str) -> Optional[Dict]:
        """Let the LLM decide which tool(s) to call. Returns None if parsing fails."""
        import re

        prompt = self._build_function_calling_prompt(user_text)

        try:
            raw = self.model_client.chat_completion([
                {"role": "system", "content": prompt},
                {"role": "user", "content": user_text},
            ])
        except Exception as e:
            if self.logger:
                self.logger.warn(f"Function-calling LLM error: {e}")
            return None

        if not raw:
            return None

        # Parse JSON from response
        parsed = self._parse_function_call(raw)
        if parsed is None:
            if self.logger:
                self.logger.info("Function-calling: no tool needed, LLM gave direct answer")
            return {"intent": "general_chat", "response_text": raw, "tts_text": raw,
                    "actions": [], "tools_called": [], "plan_steps": []}

        result = {
            "intent": parsed.get("intent", "general_chat"),
            "tools_called": [],
            "plan_steps": [],
            "response_text": "",
            "tts_text": "",
            "actions": [],
        }

        # ---- Multi-step plan execution (new) ----
        plan = parsed.get("plan", [])
        if plan:
            if self.logger:
                self.logger.info(f"Executing {len(plan)}-step plan")
            step_outputs = {}
            for step in plan:
                step_num = step.get("step", 0)
                tool_name = step.get("tool", "")
                tool_args = dict(step.get("args", {}))
                depends = step.get("depends_on", "")
                output_key = step.get("output_key", f"step_{step_num}")

                # Resolve dependencies: replace $var in args with previous outputs
                if depends and depends in step_outputs:
                    for k, v in tool_args.items():
                        if isinstance(v, str) and v.startswith("$"):
                            ref_key = v[1:]  # remove $
                            for prev_key, prev_val in step_outputs.items():
                                v = v.replace(f"${prev_key}", str(prev_val)[:500])
                            tool_args[k] = v

                result["plan_steps"].append({
                    "step": step_num, "tool": tool_name, "args": tool_args
                })

                if self.logger:
                    self.logger.info(f"  Step {step_num}: {tool_name}({tool_args})")

                # Execute tool
                step_result = self._execute_tool(tool_name, tool_args, result, user_text)
                if step_result:
                    step_outputs[output_key] = step_result

            result["tools_called"] = [
                s["tool"] for s in result.get("plan_steps", [])]

            # Second LLM call: synthesize all step results
            if step_outputs and not result.get("response_text"):
                context = self._build_context(user_text)
                for key, val in step_outputs.items():
                    context += f"\n\n[{key}]\n{val}"
                try:
                    final = self.model_client.chat_completion([
                        {"role": "system",
                         "content": self._base_system_prompt + "\n\n" + context},
                        {"role": "user", "content": user_text},
                    ])
                    if final:
                        result["response_text"] = final
                        result["tts_text"] = final
                except Exception:
                    pass
            return result

        # ---- Single-step tool execution ----
        tool_calls = parsed.get("tool_calls", [])
        if isinstance(tool_calls, dict):
            tool_calls = [tool_calls]

        tool_results = {}
        for tc in tool_calls:
            tool_name = tc.get("name", "")
            tool_args = tc.get("arguments", {})
            result["tools_called"].append(tool_name)

            if self.logger:
                self.logger.info(f"Function-calling → {tool_name}({tool_args})")

            if tool_name == "emergency_alert":
                self._execute_tool(tool_name, tool_args, result, user_text)
                return result

            step_result = self._execute_tool(tool_name, tool_args, result, user_text)
            if step_result:
                tool_results[tool_name] = step_result

        if tool_results and not result["response_text"]:
            context = self._build_context(user_text)
            for key, val in tool_results.items():
                context += f"\n\n[{key}]\n{val}"
            try:
                final = self.model_client.chat_completion([
                    {"role": "system", "content": self._base_system_prompt + "\n\n" + context},
                    {"role": "user", "content": user_text},
                ])
                if final:
                    result["response_text"] = final
                    result["tts_text"] = final
            except Exception:
                pass

        return result

    def _build_function_calling_prompt(self, user_text: str) -> str:
        tools_json = []
        for t in self.tools.values():
            tools_json.append({
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            })

        return (
            "你是一个医疗Agent。你可以调用工具来帮助用户。\n\n"
            "## 可用工具\n"
            f"{json.dumps(tools_json, ensure_ascii=False, indent=2)}\n\n"
            "## 规则\n"
            "1. 如果用户问题简单（单个工具够用），输出 tool_calls 格式。\n"
            "2. 如果用户问题复杂、需要多步推理（如先查A再根据A查B），输出 plan 格式。\n"
            "3. 如果不需要工具，直接回答用户。\n\n"
            "## 格式1：单步/并行工具调用\n"
            '{"intent": "...", "tool_calls": ['
            '{"name": "...", "arguments": {...}}, ...]}\n\n'
            "## 格式2：多步有依赖计划\n"
            '{"intent": "...", "plan": [\n'
            '  {"step": 1, "tool": "...", "args": {...}, "output_key": "result1"},\n'
            '  {"step": 2, "tool": "...", "args": {"query": "$result1 副作用"}, "depends_on": "result1", "output_key": "result2"},\n'
            '  {"step": 3, "tool": "...", "args": {...}, "output_key": "result3"}\n'
            "]}\n\n"
            "## 示例\n"
            '用户："我今天头晕，前天换了高血压药"\n'
            '→ plan: step1 query_medication → step2 search_knowledge("$step1 副作用") → step3 query_vitals\n'
            '用户："你好"\n'
            '→ 直接回复，不要JSON。'
        )

    @staticmethod
    def _parse_function_call(text: str) -> Optional[Dict]:
        """Extract JSON function call from LLM response."""
        import re

        # Try ```json ... ``` code block first
        m = re.search(r'```json\s*(.*?)\s*```', text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass

        # Try raw JSON (first { to last })
        m = re.search(r'\{.*\}', text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass

        return None

    def _execute_tool(self, tool_name: str, tool_args: dict,
                      result: Dict, user_text: str) -> Optional[str]:
        """Execute a single tool. Returns output string or None."""
        if tool_name == "capture_skin":
            body_part = tool_args.get("body_part", "未知")
            result["actions"].append({
                "type": "capture_skin", "body_part": body_part,
                "user_query": user_text,
            })
            tts = f"好的，请把{body_part}靠近摄像头，保持光线充足，正在分析..."
            if not result.get("tts_text"):
                result["tts_text"] = tts
                result["response_text"] = tts
            return f"已触发{body_part}拍照"

        elif tool_name == "query_vitals":
            days = tool_args.get("days", 7)
            result["actions"].append({"type": "query_vitals", "days": days})
            return self._get_vitals_context(days)

        elif tool_name == "search_knowledge":
            query = tool_args.get("query", user_text)
            result["actions"].append({"type": "rag_search", "query": query})
            return self._get_rag_context(query)

        elif tool_name == "query_medication":
            result["actions"].append({"type": "query_medication"})
            # Try RuntimeContext cache first
            meds = []
            if self.runtime_ctx is not None:
                m = self.runtime_ctx.get_ns("task", "active_medications")
                if m is not None:
                    try:
                        meds = json.loads(m)
                    except Exception:
                        pass
            # Fallback to long_memory
            if not meds and self.long_memory:
                try:
                    if hasattr(self.long_memory, "_load_medications_state"):
                        ms = self.long_memory._load_medications_state()
                        if ms and "active" in ms:
                            meds = ms["active"]
                except Exception:
                    pass
            return "\n".join(str(x) for x in meds) if meds else "无用药记录"

        elif tool_name == "schedule_reminder":
            hour = tool_args.get("hour", 8)
            minute = tool_args.get("minute", 0)
            desc = tool_args.get("description", user_text)
            if self.approval_gate is not None:
                task_text = user_text
                if not re.search(r"\d{1,2}\s*[点:：]", task_text):
                    task_text = f"{desc} {hour}点{minute:02d}分"
                self._handle_reminder(task_text, result)
                return result.get("response_text")
            if re.search(r"药|服用|胶囊", desc):
                result["response_text"] = "用药相关提醒需要在网页控制端核对确认，当前无法安全设置。"
                result["tts_text"] = result["response_text"]
                return result["response_text"]
            self._task_queue.append({
                "description": desc, "time": f"{hour:02d}:{minute:02d}",
                "created": datetime.now().isoformat(),
            })
            result["actions"].append({
                "type": "schedule_reminder", "hour": hour,
                "minute": minute, "description": desc,
            })
            msg = f"提醒已设置：每天 {hour:02d}:{minute:02d}"
            if not result.get("response_text"):
                result["response_text"] = msg
                result["tts_text"] = msg
            return msg

        elif tool_name == "identify_medication":
            result["actions"].append({
                "type": "capture_medication",
                "user_query": user_text,
            })
            tts = "好的，请把药片或药盒放在摄像头前，保持光线充足..."
            if not result.get("tts_text"):
                result["tts_text"] = tts
                result["response_text"] = tts
            return "已触发药物拍照识别"

        elif tool_name == "emergency_alert":
            result["actions"].append({"type": "emergency_alert"})
            result["response_text"] = (
                "您的描述中出现需要高度警惕的症状。请立即停止当前活动，"
                "拨打120急救电话。这不是普通的健康建议——请立即就医。"
            )
            result["tts_text"] = result["response_text"]
            return "紧急警报已触发"

        elif tool_name == "record_vital":
            return self._record_vital(tool_args, result)

        elif tool_name == "analyze_glucose":
            return self._analyze_glucose(tool_args, result)

        else:
            if self.logger:
                self.logger.warn(f"Unknown tool: {tool_name}")
            return None

    def _get_vitals_context(self, days: int) -> str:
        # Try RuntimeContext cache first
        if self.runtime_ctx is not None:
            cached = self.runtime_ctx.get_ns("vital", "latest_json")
            if cached is not None:
                try:
                    latest = json.loads(cached)
                    lines = []
                    for mt in ("glucose", "bp_sys", "bp_dia", "heart_rate"):
                        if mt in latest and latest[mt] is not None:
                            v = latest[mt]
                            if isinstance(v, str):
                                try:
                                    v = json.loads(v)
                                except Exception:
                                    pass
                            status = latest.get("analysis_status", "")
                            lines.append(f"{mt}: {json.dumps(v, ensure_ascii=False)} [{status}]")
                    if lines:
                        return "\n".join(lines)
                except Exception:
                    pass

        # Fallback: query VitalStore SQLite directly
        if not self.vital_store:
            return "体征数据不可用。"
        try:
            records = self.vital_store.query(
                date_from=(datetime.now() - timedelta(days=days)).isoformat(),
                limit=20)
            if not records:
                return "暂无近期体征记录。"
            by_type = {}
            for r in records:
                mt = r.get("metric_type") or r["metric_type"]
                by_type.setdefault(mt, []).append(r)
            parts = []
            for mt, recs in sorted(by_type.items()):
                latest = recs[-1]
                val = latest["metric_value"]
                if isinstance(val, str):
                    try:
                        val = json.loads(val)
                    except Exception:
                        pass
                status = latest.get("analysis_status", "")
                parts.append(f"{mt}: {json.dumps(val, ensure_ascii=False)} [{status}]")
            return "\n".join(parts)
        except Exception as e:
            return f"体征查询失败: {e}"

    def _get_rag_context(self, query: str) -> str:
        if not self.rag:
            return "知识库不可用。"
        try:
            # Retrieve more candidates, then rerank
            results = self.rag.search(query, top_k=6)
            if not results:
                return "未找到相关知识。"
            if len(results) > 2:
                results = self._rerank(query, results)
            parts = []
            for i, r in enumerate(results[:2]):
                cat = r['metadata'].get('category', '')
                fn = r['metadata'].get('filename', '')
                parts.append(f"[{i+1}] [{cat}/{fn}]\n{r['content'][:400]}")
            return "\n\n---\n\n".join(parts)
        except Exception as e:
            return f"知识检索失败: {e}"

    def _rerank(self, query: str, candidates: list) -> list:
        """Re-rank RAG candidates using existing HashEmbeddingEncoder (zero-cost)."""
        try:
            from utils.rag.knowledge_base import HashEmbeddingEncoder
            encoder = HashEmbeddingEncoder(dimension=384)
            q_vec = encoder.encode([query])[0]
            scored = []
            for c in candidates:
                c_vec = encoder.encode([c.get('content', '')])[0]
                score = sum(a * b for a, b in zip(q_vec, c_vec))
                scored.append((score, c))
            scored.sort(key=lambda x: x[0], reverse=True)
            return [c for _, c in scored]
        except Exception:
            return candidates  # fallback: original order

    def _record_vital(self, tool_args: dict, result: Dict | None = None) -> str:
        """Record a vital sign from conversation input."""
        if not self.vital_store:
            return "体征数据库不可用，无法记录。"

        metric_type = tool_args.get("metric_type", "")
        value = tool_args.get("value")
        context = tool_args.get("context", "casual")
        notes = tool_args.get("notes", "")

        if not metric_type or value is None:
            return "缺少必要参数 metric_type 或 value"

        try:
            value = float(value)
        except (ValueError, TypeError):
            return f"数值格式错误: {value}"

        # Build metric_value
        if metric_type == "blood_glucose":
            metric_value = {"value": value, "context": context}
            unit = "mmol/L"
            # Status assessment
            if context == "fasting":
                status = "elevated" if value > 7.0 else ("low" if value < 3.9 else "normal")
            elif context in ("postprandial",):
                status = "elevated" if value > 10.0 else ("normal" if value <= 7.8 else "elevated")
            else:
                status = "low" if value < 3.9 else ("elevated" if value > 10.0 else "normal")
            attention = 1 if (value > 10.0 or value < 3.9) else 0
            level = 0 if status == "normal" else (1 if status in ("elevated", "low") else 2)
        elif metric_type == "blood_pressure":
            systolic = tool_args.get("systolic", value)
            diastolic = tool_args.get("diastolic")
            if diastolic is None:
                return "血压需要同时提供收缩压和舒张压"
            metric_value = {"systolic": int(systolic), "diastolic": int(diastolic)}
            unit = "mmHg"
            if int(systolic) >= 140 or int(diastolic) >= 90:
                status = "high_stage1"
            elif int(systolic) >= 130 or int(diastolic) >= 85:
                status = "elevated"
            else:
                status = "normal"
            attention = 1 if int(systolic) >= 140 else 0
            level = 1 if status == "elevated" else (2 if "stage" in status else 0)
        elif metric_type == "heart_rate":
            hr = int(value)
            metric_value = {"heart_rate": hr}
            unit = "bpm"
            status = "normal" if 60 <= hr <= 100 else ("high" if hr > 100 else "low")
            attention = 1 if (hr > 100 or hr < 50) else 0
            level = 1 if status != "normal" else 0
        else:
            metric_value = {"value": value}
            unit = ""
            status = "normal"
            attention = 0
            level = 0

        record = {
            "timestamp": datetime.now().isoformat(),
            "source": "conversation",
            "device_id": "user_reported",
            "metric_type": metric_type,
            "metric_value": json.dumps(metric_value, ensure_ascii=False),
            "unit": unit,
            "analysis_status": status,
            "analysis_level": level,
            "needs_attention": attention,
            "raw_text": notes or f"用户对话中提及: {metric_type}={value}",
        }

        try:
            row_id = self.vital_store.insert(record)
            if self.logger:
                self.logger.info(f"record_vital: {metric_type}={value} [{status}] id={row_id}")
            if result is not None:
                now = time.time()
                samples = []
                if metric_type == "blood_pressure":
                    samples.append({"metric": "sbp", "ts": now, "value": float(metric_value["systolic"]), "device_id": "user_reported"})
                    samples.append({"metric": "dbp", "ts": now, "value": float(metric_value["diastolic"]), "device_id": "user_reported"})
                elif metric_type == "blood_glucose" and context in ("fasting", "postprandial"):
                    metric = "glucose_fasting" if context == "fasting" else "glucose_postprandial"
                    samples.append({"metric": metric, "ts": now, "value": value, "device_id": "user_reported"})
                elif metric_type == "heart_rate":
                    samples.append({"metric": "heart_rate", "ts": now, "value": value, "device_id": "user_reported"})
                result.setdefault("vital_samples", []).extend(samples)
                result.setdefault("health_events", []).append({
                    "modality": "vital",
                    "local_ts": now,
                    "timestamp_unit": "s",
                    "device_id": "user_reported",
                    "payload": {"metric_type": metric_type, "metric_value": metric_value, "record_id": row_id},
                })
            return (f"已记录{metric_type}: {value} {unit} ({context}, {status}, id={row_id})")
        except Exception as e:
            return f"记录体征失败: {e}"

    def _analyze_glucose(self, tool_args: dict, result: Dict) -> str:
        """Analyze blood glucose data from vital_records database."""
        if not self.vital_store:
            return "体征数据库不可用。"

        days = int(tool_args.get("days", 30))
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()

        try:
            conn = self.vital_store._get_conn()
        except Exception:
            return "无法连接数据库"

        try:
            # Overall stats
            row = conn.execute(
                """SELECT COUNT(*) as cnt,
                          ROUND(MIN(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                          ROUND(MAX(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                          ROUND(AVG(CAST(json_extract(metric_value, '$.value') AS REAL)), 2)
                   FROM vital_records
                   WHERE metric_type='blood_glucose' AND timestamp>=?""",
                (cutoff,),
            ).fetchone()

            if row["cnt"] == 0:
                return "暂无血糖数据"

            lines = [f"## 血糖波动分析 (近{days}天)", ""]
            lines.append(f"测量次数: {row['cnt']}")
            lines.append(f"范围: {row[1]:.1f} ~ {row[2]:.1f} mmol/L")
            lines.append(f"均值: {row[3]:.2f} mmol/L")
            lines.append(f"波幅: {row[2] - row[1]:.1f} mmol/L")
            lines.append("")

            # By context
            ctx_rows = conn.execute(
                """SELECT json_extract(metric_value,'$.context') as ctx,
                          COUNT(*),
                          ROUND(AVG(CAST(json_extract(metric_value,'$.value') AS REAL)), 2),
                          ROUND(MIN(CAST(json_extract(metric_value,'$.value') AS REAL)), 1),
                          ROUND(MAX(CAST(json_extract(metric_value,'$.value') AS REAL)), 1)
                   FROM vital_records
                   WHERE metric_type='blood_glucose' AND timestamp>=?
                   GROUP BY ctx ORDER BY ctx""",
                (cutoff,),
            ).fetchall()

            labels = {"fasting": "空腹", "postprandial": "餐后", "preprandial": "餐前",
                      "post_exercise": "运动后", "bedtime": "睡前", "casual": "随机"}
            lines.append("| 场景 | 次数 | 均值 | 最低 | 最高 |")
            lines.append("|------|------|------|------|------|")
            for r in ctx_rows:
                label = labels.get(r[0], r[0] or "未知")
                lines.append(f"| {label} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |")
            lines.append("")

            # Daily fluctuation
            daily_rows = conn.execute(
                """SELECT date(timestamp) as day,
                          ROUND(MIN(CAST(json_extract(metric_value,'$.value') AS REAL)), 1),
                          ROUND(MAX(CAST(json_extract(metric_value,'$.value') AS REAL)), 1),
                          ROUND(MAX(CAST(json_extract(metric_value,'$.value') AS REAL)) -
                                MIN(CAST(json_extract(metric_value,'$.value') AS REAL)), 1),
                          ROUND(AVG(CAST(json_extract(metric_value,'$.value') AS REAL)), 2)
                   FROM vital_records
                   WHERE metric_type='blood_glucose' AND timestamp>=?
                   GROUP BY day ORDER BY day""",
                (cutoff,),
            ).fetchall()

            lines.append("| 日期 | 最低 | 最高 | 波幅 | 均值 |")
            lines.append("|------|------|------|------|------|")
            for r in daily_rows:
                lines.append(f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |")
            lines.append("")

            # High events
            high_rows = conn.execute(
                """SELECT timestamp, json_extract(metric_value,'$.value'),
                          json_extract(metric_value,'$.context')
                   FROM vital_records
                   WHERE metric_type='blood_glucose' AND timestamp>=?
                     AND CAST(json_extract(metric_value,'$.value') AS REAL)>=9.5
                   ORDER BY timestamp""",
                (cutoff,),
            ).fetchall()

            lines.append(f"高血糖事件 (>=9.5 mmol/L): {len(high_rows)} 次")
            if high_rows:
                for r in high_rows:
                    label = labels.get(r[2], r[2] or "")
                    lines.append(f"  - {r[0]} | {r[1]} mmol/L ({label})")
            lines.append("")

            # Low events
            low_rows = conn.execute(
                """SELECT timestamp, json_extract(metric_value,'$.value'),
                          json_extract(metric_value,'$.context')
                   FROM vital_records
                   WHERE metric_type='blood_glucose' AND timestamp>=?
                     AND CAST(json_extract(metric_value,'$.value') AS REAL)<=4.5
                   ORDER BY timestamp""",
                (cutoff,),
            ).fetchall()

            lines.append(f"低血糖事件 (<=4.5 mmol/L): {len(low_rows)} 次")
            if low_rows:
                for r in low_rows:
                    label = labels.get(r[2], r[2] or "")
                    lines.append(f"  - {r[0]} | {r[1]} mmol/L ({label})")
            else:
                lines.append("  无低血糖事件")
            lines.append("")

            # Assessment
            avg_all = row[3]
            max_val = row[2]
            lines.append("## 综合评估")
            issues = []
            if avg_all and avg_all > 7.0:
                issues.append(f"平均血糖 {avg_all:.2f} mmol/L，超过7.0目标")
            if max_val and max_val > 10.0:
                issues.append(f"餐后峰值 {max_val:.1f} mmol/L，超过10.0警戒线")
            if min_val := row[1]:
                if min_val < 4.0:
                    issues.append(f"最低血糖 {min_val:.1f} mmol/L，存在低血糖风险")
            if len(high_rows) >= days // 3:
                issues.append(f"高血糖频率较高 ({len(high_rows)}次/{days}天)")
            if issues:
                for i, issue in enumerate(issues, 1):
                    lines.append(f"{i}. {issue}")
            else:
                lines.append("血糖控制良好，无异常。")

            return "\n".join(lines)

        except Exception as e:
            return f"血糖分析失败: {e}"
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ---- intent handlers ----

    def _handle_skin_check(self, user_text: str, result: Dict) -> Dict:
        import re
        body_part = "皮肤区域"
        part_map = {"脸": "面部", "额头": "额头", "胳膊": "上臂", "手臂": "上臂",
                    "脖子": "颈部", "腿": "腿部", "手": "手部", "脚": "足部",
                    "胸": "胸部", "背": "背部"}
        for kw, pt in part_map.items():
            if kw in user_text:
                body_part = pt
                break
        result["actions"].append({"type": "capture_skin", "body_part": body_part,
                                   "user_query": user_text})
        result["tts_text"] = f"好的，请把{body_part}靠近摄像头，保持光线充足，正在分析..."
        result["response_text"] = result["tts_text"]
        return result

    def resolve_reminder_approval(self, request_id: str, approved: bool,
                                  channel: str) -> Dict:
        if self.approval_gate is None:
            return {"request_id": request_id, "status": "unavailable"}

        def save(payload):
            if self.reminder_store is not None:
                self.reminder_store.schedule(
                    payload["description"], payload["hour"], payload["minute"])
            else:
                self._task_queue.append({
                    "description": payload["description"],
                    "time": f"{payload['hour']:02d}:{payload['minute']:02d}",
                    "created": datetime.now().isoformat(),
                })

        return self.approval_gate.resolve(request_id, approved, channel, save)

    def _handle_vital_signs(self, user_text: str, result: Dict) -> Dict:
        import re

        # Detect glucose analysis intent — run DB analysis, feed to LLM as context
        if re.search(r'血糖.*(波动|分析|情况|趋势|怎么|报告|检查|查一)', user_text) or \
           re.search(r'(分析|看看|查).*血糖', user_text):
            days = 30
            result["actions"].append({"type": "analyze_glucose", "days": days})
            if self.vital_store:
                analysis = self._analyze_glucose({"days": days}, result)
                if analysis and not analysis.startswith("体征数据库不可用"):
                    # Feed analysis as context for LLM to summarize naturally
                    ctx_parts = ["以下是从数据库中查询到的用户近30天血糖数据：", "", analysis]
                    # Add user profile context
                    if self.long_memory:
                        try:
                            profile = self.long_memory.get_user_profile()
                            if profile:
                                ctx_parts.insert(0, f"用户: {profile.get('name', '')}, "
                                                  f"{profile.get('age', '')}岁, "
                                                  f"病史: {', '.join(profile.get('health_conditions', []))}")
                        except Exception:
                            pass
                    result["context_extra"] = "\n".join(ctx_parts)
                    return result

        result["actions"].append({"type": "query_vitals", "days": 7})

        if self.vital_store:
            try:
                records = self.vital_store.query(
                    date_from=(datetime.now() - timedelta(days=7)).isoformat(),
                    limit=20)
                if records:
                    by_type = {}
                    for r in records:
                        mt = r.get("metric_type") or r["metric_type"]
                        by_type.setdefault(mt, []).append(r)
                    parts = ["最近7天体征数据："]
                    for mt, recs in sorted(by_type.items()):
                        latest = recs[-1]
                        val = latest["metric_value"]
                        if isinstance(val, str):
                            try:
                                val = json.loads(val)
                            except Exception:
                                pass
                        status = latest.get("analysis_status", "正常")
                        parts.append(f"  {mt}: {json.dumps(val, ensure_ascii=False)} [{status}]")
                    result["context_extra"] = "\n".join(parts)
                else:
                    result["context_extra"] = "暂无近期体征记录。"
            except Exception as e:
                result["context_extra"] = f"体征查询失败: {e}"
        else:
            result["context_extra"] = "体征传感器未连接。"
        return result

    @staticmethod
    def _summarize_glucose_for_tts(analysis: str) -> str:
        """Extract a short spoken summary from the full glucose analysis."""
        lines = analysis.split("\n")
        summary_parts = []
        for line in lines:
            line = line.strip().lstrip("|").strip()
            if "测量次数" in line:
                summary_parts.append(line.strip())
            elif "范围" in line and "mmol" in line:
                summary_parts.append(line.strip().lstrip("|").strip())
            elif "均值" in line and "mmol" in line:
                summary_parts.append(line.strip().lstrip("|").strip())
            elif "高血糖事件" in line:
                summary_parts.append(line.strip())
            elif "低血糖事件" in line:
                summary_parts.append(line.strip())
            elif line.startswith(("1.", "2.", "3.", "4.")) and "综合评估" not in "\n".join(summary_parts[-3:]):
                summary_parts.append(line.strip())
        if summary_parts:
            return "血糖分析结果：" + "；".join(summary_parts[:8])
        return "血糖分析完成，请查看屏幕详情。"

    def _handle_medication(self, user_text: str, result: Dict) -> Dict:
        result["actions"].append({"type": "query_medication"})

        meds = []
        # Try RuntimeContext cache first
        if self.runtime_ctx is not None:
            m = self.runtime_ctx.get_ns("task", "active_medications")
            if m is not None:
                try:
                    meds = json.loads(m)
                except Exception:
                    pass
        # Fallback to long_memory
        if not meds and self.long_memory:
            try:
                if hasattr(self.long_memory, "_load_medications_state"):
                    ms = self.long_memory._load_medications_state()
                    if ms and "active" in ms:
                        meds = ms["active"]
            except Exception:
                pass

        if meds:
            med_list = "\n".join(f"  - {m}" for m in meds)
            result["context_extra"] = f"当前用药：\n{med_list}"
        return result

    def _handle_diet_advice(self, user_text: str, context: str, result: Dict) -> Dict:
        result["actions"].append({"type": "rag_search", "query": user_text})
        result["context_extra"] = context
        return result

    def _handle_health_report(self, user_text: str, context: str, result: Dict) -> Dict:
        result["actions"].append({"type": "query_vitals", "days": 30})
        result["actions"].append({"type": "query_skin_summary"})
        result["context_extra"] = context
        return result

    def _handle_reminder(self, user_text: str, result: Dict) -> Dict:
        import re
        # Parse time from text (explicit hour, or coarse 早上/中午/晚上)
        time_match = re.search(r'(\d{1,2})\s*[点:：]\s*(\d{0,2})', user_text)
        hour = minute = None
        if time_match:
            hour = int(time_match.group(1))
            minute = int(time_match.group(2)) if time_match.group(2) else 0
            if not time_match.group(2) and user_text[time_match.end():].lstrip().startswith("半"):
                minute = 30
        elif re.search(r"早上|早晨|晨起", user_text):
            hour, minute = 8, 0
        elif re.search(r"中午", user_text):
            hour, minute = 12, 0
        elif re.search(r"晚上|傍晚", user_text):
            hour, minute = 20, 0

        # Speech recognition commonly emits Chinese numerals, for example
        # “明天八点吃药”. Accept those forms so the fast loop can schedule the
        # reminder without asking for the time again.
        if hour is None:
            cn_match = re.search(
                r'([零一二两三四五六七八九十]{1,3})\s*[\u70b9点]\s*'
                r'([零一二两三四五六七八九十]{1,3})?', user_text)

            def chinese_number(value: str) -> int:
                digits = {
                    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3,
                    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
                    "九": 9,
                }
                if not value:
                    return 0
                if value == "十":
                    return 10
                if "十" in value:
                    left, right = value.split("十", 1)
                    return (digits.get(left, 1) * 10) + digits.get(right, 0)
                return digits.get(value, -1)

            if cn_match:
                parsed_hour = chinese_number(cn_match.group(1))
                parsed_minute = chinese_number(cn_match.group(2))
                if 0 <= parsed_hour <= 23 and 0 <= parsed_minute <= 59:
                    hour, minute = parsed_hour, parsed_minute

        if hour is not None and minute == 0 and re.search(r"点\s*半", user_text):
            minute = 30
        if hour is not None:
            if hour == 12 and re.search(r"凌晨|半夜|晚上", user_text):
                hour = 0
            elif hour < 12 and re.search(r"下午|晚上|傍晚", user_text):
                hour += 12

        if hour is not None:
            if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                result["response_text"] = "提醒时间无效，请提供 00:00 到 23:59 之间的时间。"
                result["tts_text"] = result["response_text"]
                return result
            task_desc = user_text
            is_medication = bool(re.search(
                r"药|服用|胶囊", user_text))
            if self.medication_guard:
                dose_match = re.search(r"(\d+(?:\.\d+)?)\s*(mg|毫克|g|克)(?![a-z])", user_text, re.I)
                drug = next((name for name in sorted(self.medication_guard._drug_index,
                                                     key=len, reverse=True) if name in user_text), None)
                if dose_match or drug:
                    is_medication = True
                    patient = {}
                    if self.long_memory:
                        try:
                            profile = self.long_memory._load_profile() or {}
                            patient = {
                                "allergies": profile.get("allergies") or [],
                                "conditions": profile.get("health_conditions") or [],
                                "pregnant": profile.get("pregnant"),
                                "breastfeeding": profile.get("breastfeeding"),
                                "age": profile.get("age"),
                                "renal_function": profile.get("renal_function"),
                                "liver_function": profile.get("liver_function"),
                            }
                            medications = self.long_memory._load_medications_state() or {}
                            patient["current_medications"] = [
                                item.get("name", "") if isinstance(item, dict) else str(item)
                                for item in medications.get("active") or []
                            ]
                        except Exception:
                            patient = {}
                    frequency_match = re.search(r"(?:每天|每日|一天)\s*([1-9一二三四五六])\s*次", user_text)
                    numbers = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
                    frequency = numbers.get(frequency_match.group(1),
                                            int(frequency_match.group(1)) if frequency_match and frequency_match.group(1).isdigit() else 1) if frequency_match else 1
                    safety_request = {
                        "drug": drug or "",
                        "dose_mg": (float(dose_match.group(1)) * (1000 if dose_match.group(2).lower() in ("g", "克") else 1)) if dose_match else None,
                        "frequency_per_day": frequency, "patient": patient,
                    }
                    decision = self.medication_guard.review(safety_request)
                    result["medication_safety_request"] = safety_request
                    result["medication_safety"] = decision.to_dict()
                    if not decision.allowed or not decision.audited:
                        result["response_text"] = decision.fallback_advice or "用药安全校验未能完成，请咨询医生或药师。"
                        reason = next((item.message for item in decision.violations
                                       if item.severity in ("high", "medium")),
                                      "安全校验未完成")
                        advice = "" if "医生" in reason or "药师" in reason else "请咨询医生或药师。"
                        result["tts_text"] = f"用药提醒未设置。{reason}。{advice}"
                        return result
            if self.approval_gate is not None:
                channels = ("web",) if is_medication else ("voice", "web")
                try:
                    pending = self.approval_gate.create(
                        "schedule_reminder",
                        {"hour": hour, "minute": minute,
                         "description": task_desc, "medication": is_medication},
                        channels)
                except (OSError, ValueError) as exc:
                    if self.logger:
                        self.logger.error(f"approval request failed: {exc}")
                    result["response_text"] = "确认请求无法保存，提醒没有设置。"
                    result["tts_text"] = result["response_text"]
                    return result
                result["approval_request"] = pending
                method = ("请在网页控制端核对后确认。" if is_medication
                          else "请说‘确认设置’，或在网页控制端确认。")
                result["response_text"] = (
                    f"尚未设置提醒。计划每天 {hour:02d}:{minute:02d} 提醒：{task_desc}。{method}")
                result["tts_text"] = result["response_text"]
                return result
            if is_medication and self.approval_gate is None:
                result["response_text"] = "用药相关提醒需要在网页控制端核对确认，当前无法安全设置。"
                result["tts_text"] = result["response_text"]
                return result
            try:
                if self.reminder_store is not None:
                    self.reminder_store.schedule(task_desc, hour, minute)
                else:
                    self._task_queue.append({
                        "description": task_desc,
                        "time": f"{hour:02d}:{minute:02d}",
                        "created": datetime.now().isoformat(),
                    })
            except (OSError, ValueError) as exc:
                if self.logger:
                    self.logger.error(f"reminder schedule failed: {exc}")
                result["response_text"] = "提醒未能保存，请稍后重试。"
                result["tts_text"] = result["response_text"]
                return result
            result["response_text"] = f"好的，已设置提醒：每天 {hour:02d}:{minute:02d} 我会提醒你。"
            result["tts_text"] = result["response_text"]
            result["actions"].append({"type": "schedule_reminder", "hour": hour, "minute": minute,
                                      "description": task_desc})
        else:
            result["response_text"] = '请告诉我具体什么时间提醒你？比如"早上八点提醒我"。'
            result["tts_text"] = result["response_text"]
        return result

    def _handle_emergency(self, user_text: str, result: Dict) -> Dict:
        result["intent"] = "emergency"
        result["response_text"] = (
            "您的描述中出现了需要高度警惕的症状。请您立即停止当前活动，"
            "如果有家人陪同，请立即告知他们。建议拨打120急救电话。"
            "这不是普通的健康建议——请立即就医。"
        )
        result["tts_text"] = result["response_text"]
        result["risk_level"] = "critical"
        result["actions"].append({"type": "emergency_alert"})
        return result

    def _handle_general_chat(self, user_text: str, context: str, result: Dict) -> Dict:
        result["context_extra"] = context
        if self.rag:
            result["actions"].append({"type": "rag_search", "query": user_text})
        return result

    # ---- context assembly ----

    def _build_context(self, user_text: str) -> str:
        parts = []

        # User profile — try RuntimeContext cache first, then fall back to long_memory
        profile = None
        if self.runtime_ctx is not None:
            profile_str = self.runtime_ctx.get_ns("profile", "data")
            if profile_str is not None:
                try:
                    profile = json.loads(profile_str)
                except Exception:
                    pass
            # Also try individual fields if profile data isn't cached
            if profile is None:
                name = self.runtime_ctx.get_ns("profile", "name")
                if name is not None:
                    profile = {
                        "name": name,
                        "age": self.runtime_ctx.get_ns("profile", "age") or "",
                        "health_conditions": json.loads(
                            self.runtime_ctx.get_ns("profile", "health_conditions") or "[]"),
                        "allergies": json.loads(
                            self.runtime_ctx.get_ns("profile", "allergies") or "[]"),
                    }

        # Fallback: query long_memory directly
        if profile is None and self.long_memory:
            try:
                profile = self.long_memory._load_profile()
            except Exception:
                pass

        if profile:
            p = []
            name = profile.get("name", "")
            age = profile.get("age", "")
            if isinstance(age, str) and age:
                p.append(f"姓名: {name}")
                p.append(f"年龄: {age}")
            elif age:
                p.append(f"姓名: {name}" if name else "")
                p.append(f"年龄: {age}")
            conditions = profile.get("health_conditions")
            if conditions:
                if isinstance(conditions, str):
                    conditions = [conditions]
                if conditions:
                    p.append(f"健康问题: {', '.join(str(c) for c in conditions)}")
            allergies = profile.get("allergies")
            if allergies:
                if isinstance(allergies, str):
                    allergies = [allergies]
                if allergies:
                    p.append(f"过敏: {', '.join(str(a) for a in allergies)}")
            if p:
                parts.append("[用户画像]\n" + "\n".join(p))

        # RAG context — try RuntimeContext cache, fall back to knowledge_base
        if self.rag and user_text:
            rag_ctx = None
            if self.runtime_ctx is not None:
                import hashlib
                query_hash = hashlib.md5(user_text.encode()).hexdigest()[:12]
                rag_ctx = self.runtime_ctx.get_ns("rag", query_hash)

            if rag_ctx is None:
                try:
                    rag_ctx = self.rag.get_context_string(user_text, top_k=2)
                    # Cache for future queries
                    if self.runtime_ctx is not None and rag_ctx:
                        import hashlib
                        query_hash = hashlib.md5(user_text.encode()).hexdigest()[:12]
                        self.runtime_ctx.put_ns("rag", query_hash, rag_ctx,
                                                ttl_seconds=300)
                except Exception:
                    pass

            if rag_ctx:
                parts.append(f"[相关知识]\n{rag_ctx[:800]}")

        return "\n\n".join(parts)

    # ---- tool registry ----

    def _register_builtin_tools(self):
        self.register_tool(Tool(
            "capture_skin", "拍摄皮肤照片并分析", self._tool_noop,
            parameters={"body_part": "string", "user_query": "string"}))

        self.register_tool(Tool(
            "query_vitals", "查询近期体征数据（血压/血糖/心率等）", self._tool_noop,
            parameters={"days": "int"}))

        self.register_tool(Tool(
            "rag_search", "搜索本地医学知识库", self._tool_noop,
            parameters={"query": "string"}))

        self.register_tool(Tool(
            "query_medication", "查询当前用药记录", self._tool_noop))

        self.register_tool(Tool(
            "schedule_reminder", "设置定时提醒", self._tool_noop,
            parameters={"hour": "int", "minute": "int", "description": "string"}))

        self.register_tool(Tool(
            "identify_medication", "拍摄药片/药盒照片并OCR识别药名，然后查询用法用量",
            self._tool_noop,
            parameters={}))

        self.register_tool(Tool(
            "record_vital", "记录用户对话中提到的体征数据（血糖/血压/心率等）。当用户说到具体数值时必须调用。",
            self._tool_noop,
            parameters={
                "metric_type": "string (blood_glucose/blood_pressure/heart_rate)",
                "value": "float (数值)",
                "context": "string (fasting/postprandial/preprandial/post_exercise/bedtime/casual)",
                "notes": "string (用户描述的其他信息)",
            }))

        self.register_tool(Tool(
            "analyze_glucose", "分析用户的血糖波动情况，包括统计、波动趋势、高/低血糖事件、每日波动曲线",
            self._tool_noop,
            parameters={"days": "int (分析天数，默认30)"}))

    def register_tool(self, tool: Tool):
        self.tools[tool.name] = tool

    def get_tools_prompt(self) -> str:
        lines = ["[可用工具]"]
        for t in self.tools.values():
            lines.append(t.to_prompt_desc())
        return "\n".join(lines)

    @staticmethod
    def _tool_noop(**kwargs):
        return {"status": "ok", "args": kwargs}

    # ---- proactive task queue ----

    def schedule_absolute_task(self, description: str, due_at: datetime,
                               meta: Optional[Dict] = None) -> Dict:
        """Schedule a one-shot follow-up (e.g. skin re-check in N days)."""
        task = {
            "description": description,
            "due_at": due_at.isoformat(),
            "created": datetime.now().isoformat(),
            "fired": False,
            "meta": meta or {},
        }
        self._task_queue.append(task)
        if self.logger:
            self.logger.info(f"Scheduled absolute task @ {task['due_at']}: {description[:60]}")
        return task

    def get_due_tasks(self) -> List[Dict]:
        """Return tasks that are due now (HH:MM daily or absolute due_at)."""
        now = datetime.now()
        due = []
        for task in self._task_queue:
            try:
                if task.get("fired"):
                    continue
                if task.get("due_at"):
                    due_at = datetime.fromisoformat(task["due_at"])
                    if now >= due_at:
                        task["fired"] = True
                        due.append(task)
                    continue
                if "time" not in task:
                    continue
                h, m = map(int, task["time"].split(":"))
                task_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
                if (task.get("last_fired_date") != now.date().isoformat()
                        and 0 <= (now - task_time).total_seconds() < 120):
                    task["last_fired_date"] = now.date().isoformat()
                    due.append(task)
            except Exception:
                pass
        return due

    def mark_task_fired(self, task: Dict) -> None:
        if self.reminder_store is not None:
            self.reminder_store.mark_fired(task)

    # ---- session management (multi-turn continuity) ----

    def _new_session(self):
        self._session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._session_start = datetime.now()
        self._conversation_history = []
        self._session_context = {}

    def get_session_id(self) -> str:
        return self._session_id or "unknown"

    def get_history_for_llm(self, max_turns: int = 10) -> List[Dict]:
        """Return recent conversation turns for LLM context injection."""
        return self._conversation_history[-(max_turns * 2):]

    def record_turn(self, user_text: str, response_text: str,
                    allow_derived_actions: bool = True):
        """Record one conversation turn in session memory."""
        self._conversation_history.append({"role": "user", "content": user_text})
        self._conversation_history.append({"role": "assistant", "content": response_text})

        # Push to C++ RuntimeContext for fast session-level retrieval
        if self.runtime_ctx is not None:
            try:
                import json
                idx_str = self.runtime_ctx.get_or("chat:index", "0")
                idx = int(idx_str)
                msg = json.dumps({"role": "user", "content": user_text}, ensure_ascii=False)
                self.runtime_ctx.put_ns("chat", f"msg_{idx}", msg, ttl_seconds=3600)
                msg = json.dumps({"role": "assistant", "content": response_text}, ensure_ascii=False)
                self.runtime_ctx.put_ns("chat", f"msg_{idx + 1}", msg, ttl_seconds=3600)
                self.runtime_ctx.put("chat:index", str(idx + 2))
            except Exception:
                pass

        # Also write to long-term memory
        if self.long_memory:
            try:
                self.long_memory.record_interaction(
                    user_text=user_text, assistant_text=response_text,
                    allow_derived_actions=allow_derived_actions)
            except Exception:
                pass

    def save_session(self) -> Optional[str]:
        """Save current session to disk. Returns file path."""
        if not self._conversation_history:
            return None

        session_file = None
        if self.long_memory:
            try:
                session_dir = os.path.join(
                    self.long_memory.memory_root, "sessions")
                os.makedirs(session_dir, exist_ok=True)
                session_file = os.path.join(
                    session_dir, f"session_{self._session_id}.json")

                data = {
                    "session_id": self._session_id,
                    "start_time": self._session_start.isoformat() if self._session_start else "",
                    "end_time": datetime.now().isoformat(),
                    "turns": len(self._conversation_history) // 2,
                    "history": self._conversation_history,
                    "context": {k: str(v)[:200] for k, v in self._session_context.items()},
                }
                with open(session_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                if self.logger:
                    self.logger.info(f"Session saved: {session_file}")
                return session_file
            except Exception as e:
                if self.logger:
                    self.logger.warn(f"Session save failed: {e}")
        return None

    def load_session(self, session_file: str) -> bool:
        """Load a saved session from disk."""
        import os as _os
        if not _os.path.exists(session_file):
            if self.logger:
                self.logger.warn(f"Session file not found: {session_file}")
            return False

        try:
            with open(session_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            self._session_id = data.get("session_id", self._session_id)
            self._session_start = datetime.fromisoformat(
                data["start_time"]) if data.get("start_time") else datetime.now()
            self._conversation_history = data.get("history", [])
            self._session_context = data.get("context", {})

            if self.logger:
                self.logger.info(
                    f"Session loaded: {len(self._conversation_history)//2} turns restored")
            return True
        except Exception as e:
            if self.logger:
                self.logger.error(f"Session load failed: {e}")
            return False

    @staticmethod
    def list_sessions(memory_root: str) -> List[Dict]:
        """List all saved sessions."""
        import os as _os
        session_dir = _os.path.join(memory_root, "sessions")
        if not _os.path.exists(session_dir):
            return []

        sessions = []
        for fname in sorted(_os.listdir(session_dir), reverse=True):
            if fname.endswith(".json"):
                try:
                    with open(_os.path.join(session_dir, fname), encoding="utf-8") as f:
                        data = json.load(f)
                    sessions.append({
                        "id": data.get("session_id", fname),
                        "start": data.get("start_time", "")[:19],
                        "turns": data.get("turns", 0),
                        "file": _os.path.join(session_dir, fname),
                    })
                except Exception:
                    pass
        return sessions

    def resume_session_summary(self) -> str:
        """Generate a summary of the current session for context."""
        if not self._conversation_history:
            return ""

        lines = [f"[对话历史 (session {self._session_id})]"]
        for m in self._conversation_history[-10:]:
            role = "用户" if m["role"] == "user" else "助手"
            text = str(m.get("content", ""))[:150]
            lines.append(f"  {role}: {text}")
        return "\n".join(lines)

    def update_session(self, key: str, value: Any):
        self._session_context[key] = value

    def get_session(self, key: str, default=None):
        return self._session_context.get(key, default)

    def clear_session(self):
        self._conversation_history.clear()
        self._session_context.clear()

    def get_system_prompt(self) -> str:
        return self._base_system_prompt
