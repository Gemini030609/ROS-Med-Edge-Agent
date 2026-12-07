"""Append-only local journal for scheduled daily reminders."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from typing import Dict, List


class ReminderStore:
    def __init__(self, runtime_root: str):
        os.makedirs(runtime_root, exist_ok=True)
        self.path = os.path.join(runtime_root, "reminder_wal.jsonl")
        self.tasks: List[Dict] = []
        self.recovered_tail = False
        self._replay()

    def _append(self, event: Dict) -> None:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(self.path, "a", encoding="utf-8") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())

    def _replay(self) -> None:
        tasks = {}
        if not os.path.exists(self.path):
            return
        with open(self.path, "r+b") as stream:
            line_number = 0
            while line := stream.readline():
                line_number += 1
                line_start = stream.tell() - len(line)
                try:
                    event = json.loads(line.decode("utf-8"))
                    kind = event["op"]
                    if kind == "schedule":
                        task = event["task"]
                        if (not isinstance(task, dict) or not task.get("id")
                                or not task.get("description") or not task.get("time")):
                            raise ValueError("invalid scheduled task")
                        tasks[task["id"]] = task
                    elif kind == "fired":
                        task = tasks[event["task_id"]]
                        task["last_fired_date"] = event["date"]
                    else:
                        raise ValueError("unknown reminder event")
                except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
                    if not line.endswith(b"\n"):
                        stream.truncate(line_start)
                        stream.flush()
                        os.fsync(stream.fileno())
                        self.recovered_tail = True
                        break
                    raise RuntimeError(f"reminder WAL invalid at line {line_number}: {exc}") from exc
        self.tasks = list(tasks.values())

    def schedule(self, description: str, hour: int, minute: int) -> Dict:
        if not description.strip() or not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("invalid reminder")
        task = {
            "id": f"rem-{uuid.uuid4().hex[:12]}",
            "description": description,
            "time": f"{hour:02d}:{minute:02d}",
            "created": datetime.now().isoformat(),
            "last_fired_date": None,
        }
        self._append({"op": "schedule", "task": task})
        self.tasks.append(task)
        return task

    def mark_fired(self, task: Dict) -> None:
        if not task.get("id"):
            return
        fired_date = task.get("last_fired_date") or datetime.now().date().isoformat()
        self._append({"op": "fired", "task_id": task["id"], "date": fired_date})
