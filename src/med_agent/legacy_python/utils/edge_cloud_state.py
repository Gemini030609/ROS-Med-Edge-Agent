"""Edge↔Cloud state sync — lightweight collaborative task memory.

Design (intentionally small for Orin):
  • Append-only WAL (jsonl) for cheap incremental durability
  • Two-slot vector clock {edge, cloud} for causal handoff order
  • Short lease so only one cerebrum holds the active task
  • Snapshot JSON compacted periodically (not on every stream token)
  • Cloud gets a compact delta packet; edge can merge cloud acks
  • Checkpoint barriers (partial_offset + partial_hash) for idempotent resume
  • Explicit Saga phases + compensate on handoff failure (no 2PC)
  • Append-only partial_log with causal checks before accepting continuation
  • Rule-based semantic_checkpoint for structured handoff memory (Step 3)

Not a full CRDT/Raft cluster — dual-node edge↔cloud is enough.
"""

from __future__ import annotations

import hashlib
import copy
import json
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from utils.semantic_checkpoint import build_semantic_checkpoint


class SagaPhase:
    """Saga steps for one edge↔cloud task (compensate instead of 2PC)."""

    IDLE = "idle"
    BEGIN = "begin"
    ROUTED = "routed"
    REASONING = "reasoning"
    HANDOFF = "handoff"
    COMPENSATE = "compensate"
    COMPLETE = "complete"
    FAILED = "failed"


def _partial_hash(text: str) -> str:
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now().isoformat()


def _vc_dominates(a: Dict[str, int], b: Dict[str, int]) -> bool:
    """True if a ≥ b componentwise and a ≠ b (a happened-after or equal+strict)."""
    ae, ac = int(a.get("edge", 0)), int(a.get("cloud", 0))
    be, bc = int(b.get("edge", 0)), int(b.get("cloud", 0))
    return ae >= be and ac >= bc and (ae > be or ac > bc)


def _vc_concurrent(a: Dict[str, int], b: Dict[str, int]) -> bool:
    ae, ac = int(a.get("edge", 0)), int(a.get("cloud", 0))
    be, bc = int(b.get("edge", 0)), int(b.get("cloud", 0))
    return (ae > be and ac < bc) or (ae < be and ac > bc)


class EdgeCloudStateSync:
    """In-memory + WAL + compact snapshot for edge↔cloud task continuity."""

    LEASE_TTL_SEC = 12.0
    PARTIAL_FLUSH_EVERY = 8          # full snapshot every N partial appends
    CHECKPOINT_EVERY_PARTIALS = 16   # barrier checkpoint every N partial appends
    MAX_CHECKPOINTS = 8
    WAL_COMPACT_AT = 160             # compact WAL into snapshot after this many lines
    MAX_WAL_KEEP_AFTER_COMPACT = 8   # keep recent tail after compact
    CONV_LIMIT = 40
    MAX_PARTIAL_LOG = 512
    SYNC_MODE = "wal_lease_vc_checkpoint_saga_seqlog"

    def __init__(self, runtime_root: str, logger=None, lease_ttl_sec: float = None):
        self.logger = logger
        self.runtime_root = runtime_root
        os.makedirs(runtime_root, exist_ok=True)
        self.path = os.path.join(runtime_root, "edge_cloud_state.json")
        self.wal_path = os.path.join(runtime_root, "edge_cloud_wal.jsonl")
        self.lease_ttl = float(lease_ttl_sec if lease_ttl_sec is not None else self.LEASE_TTL_SEC)
        self._lock = threading.Lock()
        self._partial_since_flush = 0
        self._partial_since_checkpoint = 0
        self._wal_lines = 0
        self._wal_replay_error = None
        self._state: Dict[str, Any] = {
            "session_id": uuid.uuid4().hex[:12],
            "vector": {"edge": 0, "cloud": 0},
            "active_task": None,
            "conversation": [],
            "tool_progress": [],
            "last_route": None,
            "lease": None,
            "updated_at": None,
            "sync_mode": self.SYNC_MODE,
        }
        self.load()

    # ---- checkpoint + saga helpers ----

    def _advance_saga(self, phase: str, detail: str = "", who: str = "edge", persist: bool = True):
        task = self._state.get("active_task")
        if not task:
            return
        if persist:
            ev = self._append_wal("saga", {"task_id": task.get("task_id"), "phase": phase, "detail": detail}, who=who)
            at = ev["at"]
        else:
            at = _now_iso()
        task["saga_phase"] = phase
        log = task.setdefault("saga_log", [])
        log.append({"phase": phase, "detail": detail, "at": at})
        task["saga_log"] = log[-24:]

    def _make_checkpoint(self, backend: Optional[str] = None, reason: str = "") -> Dict[str, Any]:
        task = self._state.get("active_task") or {}
        partial = task.get("partial_response") or ""
        cp = {
            "checkpoint_id": f"cp-{uuid.uuid4().hex[:8]}",
            "task_id": task.get("task_id"),
            "partial_offset": len(partial),
            "partial_hash": _partial_hash(partial),
            "vector": dict(self._state.get("vector") or {}),
            "backend": backend or task.get("execution_target"),
            "saga_phase": task.get("saga_phase"),
            "reason": reason,
            "at": _now_iso(),
        }
        return cp

    def _touch_checkpoint_nolock(self):
        """Refresh offset/hash on latest barrier without a new WAL checkpoint event."""
        task = self._state.get("active_task")
        if not task:
            return
        partial = task.get("partial_response") or ""
        cp = dict(task.get("latest_checkpoint") or self._make_checkpoint())
        cp["partial_offset"] = len(partial)
        cp["partial_hash"] = _partial_hash(partial)
        cp["at"] = _now_iso()
        task["latest_checkpoint"] = cp

    def _write_checkpoint_nolock(
        self,
        reason: str = "",
        backend: Optional[str] = None,
        force: bool = False,
    ) -> Optional[Dict[str, Any]]:
        task = self._state.get("active_task")
        if not task:
            return None
        if not force and self._partial_since_checkpoint < self.CHECKPOINT_EVERY_PARTIALS:
            return task.get("latest_checkpoint")
        cp = self._make_checkpoint(backend=backend, reason=reason)
        self._append_wal(
            "checkpoint",
            {"task_id": task.get("task_id"), "checkpoint": cp},
            who="edge" if (backend or task.get("execution_target")) != "cloud" else "cloud",
        )
        task["latest_checkpoint"] = cp
        cps = task.setdefault("checkpoints", [])
        cps.append(cp)
        task["checkpoints"] = cps[-self.MAX_CHECKPOINTS:]
        self._partial_since_checkpoint = 0
        if force or reason in ("handoff", "compensate", "complete", "fail", "cloud_packet"):
            self.save(force=True)
        return cp

    def write_checkpoint(self, reason: str = "", backend: Optional[str] = None, force: bool = False) -> Optional[Dict]:
        """Barrier: record offset+hash so resume/handoff is idempotent."""
        with self._lock:
            return self._write_checkpoint_nolock(reason=reason, backend=backend, force=force)

    def get_latest_checkpoint(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._state.get("active_task") or {}
            cp = task.get("latest_checkpoint")
            return dict(cp) if cp else None

    def advance_saga(self, phase: str, detail: str = "", who: str = "edge"):
        with self._lock:
            self._advance_saga(phase, detail=detail, who=who, persist=True)

    def compensate_handoff(self, reason: str = "handoff_failed") -> Optional[Dict[str, Any]]:
        """Saga compensate: cloud/local handoff failed → edge resumes with checkpoint."""
        with self._lock:
            task = self._state.get("active_task")
            if not task:
                return None
            self._write_checkpoint_nolock(reason="compensate", force=True)
            old = task.get("execution_target")
            hop = {
                "from": old,
                "to": "local",
                "reason": reason,
                "at": _now_iso(),
                "partial_len": len(task.get("partial_response") or ""),
                "vector": dict(self._state.get("vector") or {}),
                "compensate": True,
            }
            route = copy.deepcopy(task.get("route"))
            if route:
                route["target"] = "local"
                route["handoff_reason"] = reason
                route["compensated"] = True
            lease = {
                "holder": "edge",
                "task_id": task.get("task_id"),
                "expires_at": time.time() + self.lease_ttl,
                "renewed_at": _now_iso(),
            }
            self._append_wal(
                "compensate",
                {"task_id": task.get("task_id"), "hop": hop, "to": "local",
                 "route": route, "lease": lease},
                who="edge",
            )
            task.setdefault("handoffs", []).append(hop)
            task["execution_target"] = "local"
            task["route"] = route
            self._state["last_route"] = route
            self._state["lease"] = lease
            self._advance_saga(SagaPhase.COMPENSATE, detail=reason, who="edge", persist=False)
            self._update_semantic_checkpoint_nolock()
            self.save(force=True)
            if self.logger:
                self.logger.info(f"State sync compensate → local: {reason}")
            return dict(task.get("latest_checkpoint") or {})

    def verify_partial_integrity(self, text: Optional[str] = None) -> bool:
        with self._lock:
            return self._verify_partial_integrity_nolock(text)

    def _verify_partial_integrity_nolock(self, text: Optional[str] = None) -> bool:
        task = self._state.get("active_task") or {}
        cp = task.get("latest_checkpoint") or {}
        partial = text if text is not None else (task.get("partial_response") or "")
        expected = cp.get("partial_hash")
        if not expected:
            return True
        return _partial_hash(partial) == expected

    # ---- partial_log (accepted continuation order) ----

    @staticmethod
    def _chunk_key(entry: Dict[str, Any]) -> Tuple:
        seq = entry.get("seq") or {}
        return (
            entry.get("who"),
            int(seq.get("edge", 0)),
            int(seq.get("cloud", 0)),
            entry.get("text") or "",
        )

    def _materialize_partial_log_nolock(self, log: Optional[List[Dict]] = None) -> str:
        task = self._state.get("active_task") or {}
        if log is None and task.get("partial_response"):
            return task["partial_response"]
        entries = log if log is not None else (task.get("partial_log") or [])
        if not entries:
            return task.get("partial_response") or ""
        return "".join(entry.get("text") or "" for entry in entries)

    def _append_partial_log_nolock(self, text: str, writer: str, vc: Dict[str, int], task: Optional[Dict] = None) -> Dict[str, Any]:
        task = task if task is not None else (self._state.get("active_task") or {})
        entry = {
            "id": f"pl-{uuid.uuid4().hex[:6]}",
            "who": writer,
            "seq": dict(vc),
            "text": text,
            "at": _now_iso(),
        }
        log = task.setdefault("partial_log", [])
        log.append(entry)
        task["partial_log"] = log[-self.MAX_PARTIAL_LOG:]
        task["partial_response"] = (task.get("partial_response") or "") + text
        return entry

    def _merge_partial_chunks_nolock(self, chunks: List[Dict[str, Any]], task: Optional[Dict] = None) -> int:
        task = task if task is not None else self._state.get("active_task")
        if not task or not chunks:
            return 0
        log = task.setdefault("partial_log", [])
        seen = {self._chunk_key(e) for e in log}
        added = 0
        accepted_text = []
        for c in sorted(chunks, key=lambda item: (
            int((item.get("seq") or {}).get("edge", 0)) if isinstance(item, dict) else 0,
            int((item.get("seq") or {}).get("cloud", 0)) if isinstance(item, dict) else 0,
        )):
            if not isinstance(c, dict):
                continue
            key = self._chunk_key(c)
            if key in seen:
                continue
            log.append({
                "id": c.get("id") or f"pl-{uuid.uuid4().hex[:6]}",
                "who": c.get("who") or "cloud",
                "seq": dict(c.get("seq") or {}),
                "text": c.get("text") or "",
                "at": c.get("at") or _now_iso(),
            })
            seen.add(key)
            added += 1
            accepted_text.append(c.get("text") or "")
        task["partial_log"] = log[-self.MAX_PARTIAL_LOG:]
        task["partial_response"] = (task.get("partial_response") or "") + "".join(accepted_text)
        return added

    def _set_partial_from_remote_nolock(
        self,
        remote_partial: str,
        who: str = "cloud",
        remote_vc: Optional[Dict[str, int]] = None,
        task: Optional[Dict] = None,
    ):
        task = task if task is not None else self._state.get("active_task")
        if not task or not remote_partial:
            return
        vc = dict(remote_vc or self._state.get("vector") or {})
        cur = task.get("partial_response") or "".join(
            entry.get("text") or "" for entry in task.get("partial_log") or []
        )
        if remote_partial.startswith(cur) and cur:
            diff = remote_partial[len(cur):]
            if diff:
                self._append_partial_log_nolock(diff, who, vc, task=task)
            else:
                task["partial_response"] = cur
        else:
            task["partial_log"] = [{
                "id": f"pl-{uuid.uuid4().hex[:6]}",
                "who": who,
                "seq": vc,
                "text": remote_partial,
                "at": _now_iso(),
            }]
            task["partial_response"] = remote_partial

    def replay_partial_log(self) -> str:
        with self._lock:
            return self._materialize_partial_log_nolock()

    def _update_semantic_checkpoint_nolock(self, user_text: Optional[str] = None):
        task = self._state.get("active_task")
        if not task:
            return
        sc = build_semantic_checkpoint(
            intent=task.get("intent") or "",
            user_text=user_text if user_text is not None else (task.get("user_text") or ""),
            partial_response=task.get("partial_response") or "",
            step_status=task.get("step_status") or [],
            route=task.get("route") or {},
            saga_phase=task.get("saga_phase") or "",
        )
        sc["at"] = _now_iso()
        task["semantic_checkpoint"] = sc

    def load(self):
        if self._wal_replay_error:
            raise RuntimeError(f"WAL requires repair before reload: {self._wal_replay_error}")
        snapshot_error = None
        if os.path.isfile(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("snapshot root is not an object")
                self._state.update(data)
            except Exception as e:
                snapshot_error = f"snapshot load failed: {e}"
                if self.logger:
                    self.logger.warn(snapshot_error)
        # Replay WAL after snapshot (idempotent by seq)
        self._replay_wal()
        if snapshot_error:
            self._wal_replay_error = "; ".join(filter(None, (snapshot_error, self._wal_replay_error)))
        task = self._state.get("active_task")
        if task and task.get("partial_log"):
            task["partial_response"] = self._materialize_partial_log_nolock()
        # Semantic summaries are derived state; rebuild from the accepted WAL
        # state, including steps/partials newer than the last full snapshot.
        if task:
            self._update_semantic_checkpoint_nolock()

    def _replay_wal(self):
        self._wal_replay_error = None
        if not os.path.isfile(self.wal_path):
            self._wal_lines = 0
            return
        snap_vc = dict(self._state.get("vector") or {})
        applied = 0
        try:
            with open(self.wal_path, "r", encoding="utf-8") as f:
                for line_number, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    self._wal_lines += 1
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError as e:
                        self._wal_replay_error = f"invalid JSON at WAL line {line_number}: {e.msg}"
                        if self.logger:
                            self.logger.warn(self._wal_replay_error)
                        break
                    if not isinstance(ev, dict):
                        self._wal_replay_error = f"invalid event at WAL line {line_number}"
                        if self.logger:
                            self.logger.warn(self._wal_replay_error)
                        break
                    if not self._valid_wal_event(ev):
                        self._wal_replay_error = f"invalid event structure at WAL line {line_number}"
                        if self.logger:
                            self.logger.warn(self._wal_replay_error)
                        break
                    seq = ev.get("seq") or {}
                    # Already folded into snapshot — skip
                    if (int(seq.get("edge", 0)) <= int(snap_vc.get("edge", 0))
                            and int(seq.get("cloud", 0)) <= int(snap_vc.get("cloud", 0))):
                        continue
                    if not self._apply_wal_event(ev, persist=False):
                        self._wal_replay_error = f"unapplied event at WAL line {line_number}"
                        if self.logger:
                            self.logger.warn(self._wal_replay_error)
                        break
                    applied += 1
                    snap_vc = dict(self._state.get("vector") or {})
        except Exception as e:
            self._wal_replay_error = f"WAL replay stopped: {e}"
            if self.logger:
                self.logger.warn(self._wal_replay_error)
        if applied and self.logger:
            self.logger.info(f"State sync WAL replayed events≈{applied}")

    @staticmethod
    def _valid_wal_event(ev: Dict[str, Any]) -> bool:
        event_type = ev.get("type")
        seq = ev.get("seq")
        payload = ev.get("payload")
        if not isinstance(seq, dict) or not isinstance(payload, dict):
            return False
        if any(type(seq.get(side)) is not int or seq[side] < 0 for side in ("edge", "cloud")):
            return False
        if event_type == "lease":
            return "lease" in payload
        if event_type == "begin":
            return isinstance(payload.get("task"), dict) and isinstance(payload["task"].get("task_id"), str)
        if event_type in ("complete", "fail"):
            return isinstance(payload.get("state"), dict)
        if not isinstance(payload.get("task_id"), str):
            return False
        required = {
            "handoff": ("to", "hop", "lease"),
            "compensate": ("to", "hop", "lease"),
            "step": ("step_index", "status"),
            "checkpoint": ("checkpoint",),
            "saga": ("phase",),
            "projection": ("projection", "semantic_checkpoint", "lease"),
            "merge": ("task",),
        }
        if event_type == "partial":
            entry = payload.get("log_entry")
            if ("partial_len" in payload and
                    (type(payload["partial_len"]) is not int or payload["partial_len"] < 0)):
                return False
            if "partial_hash" in payload and not isinstance(payload["partial_hash"], str):
                return False
            return (isinstance(entry, dict) and isinstance(entry.get("text"), str)
                    or isinstance(payload.get("text"), str) and bool(payload["text"]))
        if event_type not in required or any(key not in payload for key in required[event_type]):
            return False
        if event_type == "step":
            return type(payload["step_index"]) is int and isinstance(payload["status"], str)
        if event_type in ("handoff", "compensate"):
            return isinstance(payload["to"], str) and isinstance(payload["hop"], dict)
        if event_type in ("checkpoint", "projection", "merge"):
            field = {"checkpoint": "checkpoint", "projection": "projection", "merge": "task"}[event_type]
            return isinstance(payload[field], dict)
        return isinstance(payload["phase"], str)

    def save(self, force: bool = True) -> bool:
        """Compact snapshot to JSON. Prefer WAL for hot path; call save sparingly."""
        if self._wal_replay_error:
            return False
        if not force and self._partial_since_flush < self.PARTIAL_FLUSH_EVERY:
            return True
        self._state["updated_at"] = _now_iso()
        self._state["sync_mode"] = self.SYNC_MODE
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._partial_since_flush = 0
            return True
        except Exception as e:
            if self.logger:
                self.logger.warn(f"State sync save failed: {e}")
            return False

    def _append_wal(
        self,
        event_type: str,
        payload: Dict[str, Any],
        who: str = "edge",
        vc: Optional[Dict[str, int]] = None,
    ) -> Dict:
        """Durably append one event before publishing its vector."""
        if self._wal_replay_error:
            raise RuntimeError(f"WAL requires repair before new writes: {self._wal_replay_error}")
        if vc is None:
            cur = self._state.get("vector") or {"edge": 0, "cloud": 0}
            vc = dict(cur)
            key = "cloud" if who == "cloud" else "edge"
            vc[key] = int(vc.get(key, 0)) + 1
        else:
            vc = dict(vc)
        ev = {
            "type": event_type,
            "seq": dict(vc),
            "who": who,
            "at": _now_iso(),
            "payload": payload,
        }
        prior_size = os.path.getsize(self.wal_path) if os.path.exists(self.wal_path) else 0
        try:
            with open(self.wal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._wal_lines += 1
        except Exception as e:
            try:
                bytes_may_have_been_written = os.path.getsize(self.wal_path) > prior_size
            except OSError:
                bytes_may_have_been_written = True
            if bytes_may_have_been_written:
                self._wal_replay_error = "WAL append outcome uncertain after bytes were written; restart or repair required"
            if self.logger:
                self.logger.warn(f"WAL append failed: {e}")
            raise
        cur = self._state.setdefault("vector", {"edge": 0, "cloud": 0})
        self._state["vector"] = {
            "edge": max(int(cur.get("edge", 0)), int(vc.get("edge", 0))),
            "cloud": max(int(cur.get("cloud", 0)), int(vc.get("cloud", 0))),
        }
        return ev

    def _compact_wal(self):
        """Fold WAL into snapshot; keep a short tail file for crash window."""
        if self._wal_replay_error:
            return
        if not self.save(force=True):
            return
        tail: List[str] = []
        try:
            if os.path.isfile(self.wal_path):
                with open(self.wal_path, "r", encoding="utf-8") as f:
                    lines = [ln for ln in f if ln.strip()]
                tail = lines[-self.MAX_WAL_KEEP_AFTER_COMPACT:]
            tmp = self.wal_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(tail)
            os.replace(tmp, self.wal_path)
            self._wal_lines = len(tail)
        except Exception as e:
            if self.logger:
                self.logger.warn(f"WAL compact failed: {e}")

    def _bump_vector(self, who: str) -> Dict[str, int]:
        vc = self._state.setdefault("vector", {"edge": 0, "cloud": 0})
        key = "cloud" if who == "cloud" else "edge"
        vc[key] = int(vc.get(key, 0)) + 1
        return dict(vc)

    def _apply_wal_event(self, ev: Dict, persist: bool = False) -> bool:
        """Best-effort apply (used on replay). Live path mutates directly then WALs."""
        # Live writers already mutated state; replay only needed after load.
        # For simplicity on replay: re-apply partial/handoff/step if task matches.
        t = ev.get("type")
        p = ev.get("payload") or {}
        seq = ev.get("seq") or {}
        cur = self._state.get("vector") or {"edge": 0, "cloud": 0}
        task = self._state.get("active_task")
        if t == "partial" and task and task.get("task_id") == p.get("task_id"):
            current = task.get("partial_response") or ""
            entry = p.get("log_entry")
            if isinstance(entry, dict):
                known = {self._chunk_key(item) for item in task.get("partial_log") or []}
                candidate = current if self._chunk_key(entry) in known else current + (entry.get("text") or "")
            else:
                fragment = p.get("text") or ""
                candidate = current
                if fragment and not current.endswith(fragment):
                    candidate = (p.get("partial") if len(p.get("partial") or "") > len(current)
                                 else current + fragment)
            if "partial_len" in p and len(candidate) != p["partial_len"]:
                return False
            expected_hash = p.get("partial_hash") or (p.get("checkpoint") or {}).get("partial_hash")
            if expected_hash and _partial_hash(candidate) != expected_hash:
                return False
        # Advance vector to at least seq
        self._state["vector"] = {
            "edge": max(int(cur.get("edge", 0)), int(seq.get("edge", 0))),
            "cloud": max(int(cur.get("cloud", 0)), int(seq.get("cloud", 0))),
        }
        if t == "partial" and task and task.get("task_id") == p.get("task_id"):
            entry = p.get("log_entry")
            if entry and isinstance(entry, dict):
                log = task.setdefault("partial_log", [])
                key = self._chunk_key(entry)
                if key not in {self._chunk_key(e) for e in log}:
                    log.append(entry)
                    task["partial_log"] = log[-self.MAX_PARTIAL_LOG:]
                    task["partial_response"] = (task.get("partial_response") or "") + (entry.get("text") or "")
            else:
                frag = p.get("text") or ""
                cur_p = task.get("partial_response") or ""
                if frag and not cur_p.endswith(frag):
                    if len(p.get("partial") or "") > len(cur_p):
                        task["partial_response"] = p["partial"]
                    else:
                        task["partial_response"] = cur_p + frag
            if "projection_accepted_hash" in p and task.get("cloud_projection"):
                task["cloud_projection"]["accepted_hash"] = p["projection_accepted_hash"]
            if isinstance(p.get("checkpoint"), dict):
                task["latest_checkpoint"] = p["checkpoint"]
            if "lease" in p:
                self._state["lease"] = p["lease"]
            self._touch_checkpoint_nolock()
            return True
        if t == "handoff" and task and task.get("task_id") == p.get("task_id"):
            hops = task.setdefault("handoffs", [])
            hops.append(p.get("hop") or {})
            task["execution_target"] = p.get("to") or task.get("execution_target")
            if "route" in p:
                task["route"] = p["route"]
                self._state["last_route"] = p["route"]
            if "lease" in p:
                self._state["lease"] = p["lease"]
            task["saga_phase"] = SagaPhase.HANDOFF
            task.setdefault("saga_log", []).append({
                "phase": SagaPhase.HANDOFF,
                "detail": (p.get("hop") or {}).get("reason", ""),
                "at": ev.get("at"),
            })
            return True
        if t == "step" and task and task.get("task_id") == p.get("task_id"):
            steps = task.get("step_status") or []
            i = int(p.get("step_index", -1))
            if 0 <= i < len(steps):
                steps[i]["status"] = p.get("status", "done")
                if p.get("detail"):
                    steps[i]["detail"] = p["detail"]
            return True
        if t == "checkpoint" and task and task.get("task_id") == p.get("task_id"):
            cp = p.get("checkpoint") or {}
            if cp:
                task["latest_checkpoint"] = cp
                cps = task.setdefault("checkpoints", [])
                cps.append(cp)
                task["checkpoints"] = cps[-self.MAX_CHECKPOINTS:]
            return True
        if t == "saga" and task and task.get("task_id") == p.get("task_id"):
            phase = p.get("phase")
            if phase:
                task["saga_phase"] = phase
                log = task.setdefault("saga_log", [])
                log.append({"phase": phase, "detail": p.get("detail", ""), "at": ev.get("at")})
                task["saga_log"] = log[-24:]
            return True
        if t == "compensate" and task and task.get("task_id") == p.get("task_id"):
            hops = task.setdefault("handoffs", [])
            hops.append(p.get("hop") or {})
            task["execution_target"] = p.get("to") or "local"
            task["saga_phase"] = SagaPhase.COMPENSATE
            if "route" in p:
                task["route"] = p["route"]
                self._state["last_route"] = p["route"]
            if "lease" in p:
                self._state["lease"] = p["lease"]
            task.setdefault("saga_log", []).append({
                "phase": SagaPhase.COMPENSATE,
                "detail": (p.get("hop") or {}).get("reason", ""),
                "at": ev.get("at"),
            })
            return True
        if t == "begin":
            # A newer begin replaces an older task retained in the snapshot.
            if p.get("task") and (
                not self._state.get("active_task")
                or self._state["active_task"].get("task_id") != p["task"].get("task_id")
            ):
                self._state["active_task"] = p["task"]
                self._state["lease"] = p.get("lease")
                return True
        if t == "lease" and "lease" in p:
            self._state["lease"] = p["lease"]
            return True
        if t == "projection" and task and task.get("task_id") == p.get("task_id"):
            task["cloud_projection"] = p["projection"]
            task["semantic_checkpoint"] = p["semantic_checkpoint"]
            self._state["lease"] = p["lease"]
            return True
        if t == "merge" and task and task.get("task_id") == p.get("task_id") and isinstance(p.get("task"), dict):
            self._state["active_task"] = p["task"]
            return True
        if t in ("complete", "fail") and isinstance(p.get("state"), dict):
            self._state = p["state"]
            self._state["vector"] = dict(seq)
            return True
        self._state["vector"] = dict(cur)
        return False

    # ---- lease ----

    def _lease_valid(self, holder: Optional[str] = None) -> bool:
        lease = self._state.get("lease")
        if not lease:
            return False
        if holder and lease.get("holder") != holder:
            return False
        return float(lease.get("expires_at", 0)) > time.time()

    def acquire_lease(self, holder: str, task_id: Optional[str] = None) -> bool:
        """Acquire a free or expired lease; handoff transfers live leases explicitly."""
        with self._lock:
            lease = self._state.get("lease")
            now = time.time()
            if lease and float(lease.get("expires_at", 0)) > now:
                if lease.get("holder") != holder:
                    return False
            new_lease = {
                "holder": holder,
                "task_id": task_id or (self._state.get("active_task") or {}).get("task_id"),
                "expires_at": now + self.lease_ttl,
                "renewed_at": _now_iso(),
            }
            self._append_wal("lease", {"lease": new_lease, "action": "acquire"}, who=holder)
            self._state["lease"] = new_lease
            self.save(force=True)
            return True

    def renew_lease(self, holder: str) -> bool:
        with self._lock:
            if not self._lease_valid(holder):
                return False
            new_lease = dict(self._state["lease"])
            new_lease["expires_at"] = time.time() + self.lease_ttl
            new_lease["renewed_at"] = _now_iso()
            self._append_wal("lease", {"lease": new_lease, "action": "renew"}, who=holder)
            self._state["lease"] = new_lease
            return True

    def release_lease(self, holder: str = None):
        with self._lock:
            lease = self._state.get("lease")
            if lease and holder and lease.get("holder") != holder:
                return
            if lease is None:
                return
            self._append_wal("lease", {"lease": None, "action": "release"}, who=holder or lease["holder"])
            self._state["lease"] = None
            self.save(force=True)

    # ---- task lifecycle ----

    def begin_task(
        self,
        user_text: str,
        intent: str,
        route: Dict[str, Any],
        context_extra: str = "",
        plan_steps: Optional[List[Dict]] = None,
    ) -> str:
        with self._lock:
            task_id = f"task-{uuid.uuid4().hex[:10]}"
            target = route.get("target", "local")
            who = "cloud" if target == "cloud" else "edge"
            task = {
                "task_id": task_id,
                "user_text": user_text,
                "intent": intent,
                "route": route,
                "context_extra": context_extra,
                "plan_steps": plan_steps or [],
                "step_status": [
                    {"step": i + 1, "status": "pending", "detail": s}
                    for i, s in enumerate(plan_steps or [])
                ],
                "partial_response": "",
                "execution_target": target,
                "started_at": _now_iso(),
                "status": "running",
                "vector_at_start": dict(self._state.get("vector") or {}),
                "saga_phase": SagaPhase.ROUTED,
                "saga_log": [],
                "checkpoints": [],
                "latest_checkpoint": None,
                "partial_log": [],
                "semantic_checkpoint": None,
            }
            now = time.time()
            lease = {
                "holder": who if target == "cloud" else "edge",
                "task_id": task_id,
                "expires_at": now + self.lease_ttl,
                "renewed_at": _now_iso(),
            }
            task["saga_log"] = [
                {"phase": SagaPhase.BEGIN, "detail": f"target={target}", "at": _now_iso()},
                {"phase": SagaPhase.ROUTED, "detail": route.get("reason", ""), "at": _now_iso()},
            ]
            self._append_wal("begin", {"task": task, "lease": lease}, who="edge")
            self._state["active_task"] = task
            self._state["lease"] = lease
            self._append_wal(
                "saga",
                {"task_id": task_id, "phase": SagaPhase.ROUTED, "detail": route.get("reason", "")},
                who="edge",
            )
            self._write_checkpoint_nolock(reason="begin", backend=target, force=True)
            self._update_semantic_checkpoint_nolock()
            self.save(force=True)
            return task_id

    def mark_step(self, step_index: int, status: str, detail: str = ""):
        with self._lock:
            task = self._state.get("active_task") or {}
            steps = task.get("step_status") or []
            tid = task.get("task_id")
            self._append_wal(
                "step",
                {"task_id": tid, "step_index": step_index, "status": status, "detail": detail},
                who="edge",
            )
            if 0 <= step_index < len(steps):
                steps[step_index]["status"] = status
                if detail:
                    steps[step_index]["detail"] = detail
            self._update_semantic_checkpoint_nolock()
            # steps are rare — flush
            self.save(force=True)

    def append_partial(self, text: str, who: str = None):
        """Stream token progress: WAL + memory; snapshot only every N tokens."""
        if not text:
            return
        with self._lock:
            task = self._state.get("active_task")
            if not task:
                return
            target = task.get("execution_target") or "local"
            writer = who or ("cloud" if target == "cloud" else "edge")
            lease = self._state.get("lease")
            if self._lease_valid() and lease.get("holder") != writer:
                raise PermissionError(f"active lease held by {lease['holder']}, not {writer}")
            vc = dict(self._state.get("vector") or {"edge": 0, "cloud": 0})
            key = "cloud" if writer == "cloud" else "edge"
            vc[key] = int(vc.get(key, 0)) + 1
            log_entry = {
                "id": f"pl-{uuid.uuid4().hex[:6]}",
                "who": writer, "seq": dict(vc), "text": text, "at": _now_iso(),
            }
            next_log = (task.get("partial_log") or []) + [log_entry]
            next_log = next_log[-self.MAX_PARTIAL_LOG:]
            next_partial = (task.get("partial_response") or "") + text
            renewed_lease = dict(lease) if lease and lease.get("holder") == writer else None
            if renewed_lease is not None:
                renewed_lease["expires_at"] = time.time() + self.lease_ttl
                renewed_lease["renewed_at"] = _now_iso()
            self._append_wal(
                "partial",
                {
                    "task_id": task.get("task_id"),
                    "partial_len": len(next_partial),
                    "partial_hash": _partial_hash(next_partial),
                    "log_entry": log_entry,
                    "lease": renewed_lease if renewed_lease is not None else lease,
                },
                who=writer,
                vc=vc,
            )
            task["partial_log"] = next_log
            task["partial_response"] = next_partial
            if renewed_lease is not None:
                self._state["lease"] = renewed_lease
            self._partial_since_flush += 1
            self._partial_since_checkpoint += 1
            if self._partial_since_checkpoint >= self.CHECKPOINT_EVERY_PARTIALS:
                self._write_checkpoint_nolock(reason="partial_stream", backend=writer)
            else:
                self._touch_checkpoint_nolock()
            if self._partial_since_flush % self.PARTIAL_FLUSH_EVERY == 0:
                self._update_semantic_checkpoint_nolock()
            if self._partial_since_flush >= self.PARTIAL_FLUSH_EVERY:
                self.save(force=True)

    def switch_target(self, new_target: str, reason: str = ""):
        """Record mid-task local↔cloud handoff; transfer lease to new holder."""
        with self._lock:
            task = self._state.get("active_task")
            if not task:
                return
            self._write_checkpoint_nolock(reason="handoff", backend=new_target, force=True)
            old = task.get("execution_target")
            hop = {
                "from": old,
                "to": new_target,
                "reason": reason,
                "at": _now_iso(),
                "partial_len": len(task.get("partial_response") or ""),
                "vector": dict(self._state.get("vector") or {}),
            }
            route = copy.deepcopy(task.get("route"))
            if route:
                route["target"] = new_target
                route["handoff_reason"] = reason
            holder = "cloud" if new_target == "cloud" else "edge"
            lease = {
                "holder": holder,
                "task_id": task.get("task_id"),
                "expires_at": time.time() + self.lease_ttl,
                "renewed_at": _now_iso(),
            }
            self._append_wal(
                "handoff",
                {"task_id": task.get("task_id"), "to": new_target, "hop": hop,
                 "route": route, "lease": lease},
                who="edge",
            )
            task.setdefault("handoffs", []).append(hop)
            task["execution_target"] = new_target
            task["route"] = route
            self._state["last_route"] = route
            self._state["lease"] = lease
            self._advance_saga(SagaPhase.HANDOFF, detail=reason, who="edge", persist=False)
            self._update_semantic_checkpoint_nolock()
            self.save(force=True)
            if self.logger:
                self.logger.info(f"State sync handoff → {new_target}: {reason}")

    def complete_task(self, response_text: str, target: str):
        with self._lock:
            task = self._state.get("active_task")
            if not task:
                return
            self._write_checkpoint_nolock(reason="complete", backend=target, force=True)
            staged = copy.deepcopy(self._state)
            finished = staged["active_task"]
            finished["status"] = "done"
            finished["final_response"] = response_text
            finished["execution_target"] = target
            finished["finished_at"] = _now_iso()
            finished["saga_phase"] = SagaPhase.COMPLETE
            finished.setdefault("saga_log", []).append({
                "phase": SagaPhase.COMPLETE, "detail": target, "at": _now_iso(),
            })
            turn_id = f"t-{uuid.uuid4().hex[:8]}"
            conv = staged.get("conversation") or []
            conv.extend([
                {"id": turn_id + "u", "role": "user", "content": finished.get("user_text", "")},
                {"id": turn_id + "a", "role": "assistant", "content": response_text},
            ])
            staged["conversation"] = conv[-self.CONV_LIMIT:]
            staged["last_route"] = finished.get("route")
            staged["active_task"] = None
            staged["lease"] = None
            ev = self._append_wal("complete", {"task_id": finished["task_id"], "state": staged},
                                  who="edge" if target != "cloud" else "cloud")
            staged["vector"] = dict(ev["seq"])
            self._state = staged
            self.save(force=True)
            self._compact_wal()

    def fail_task(self, error: str):
        with self._lock:
            task = self._state.get("active_task")
            if not task:
                return
            self._write_checkpoint_nolock(reason="fail", force=True)
            staged = copy.deepcopy(self._state)
            failed = staged["active_task"]
            failed["status"] = "failed"
            failed["error"] = error
            failed["finished_at"] = _now_iso()
            failed["saga_phase"] = SagaPhase.FAILED
            failed.setdefault("saga_log", []).append({
                "phase": SagaPhase.FAILED, "detail": error, "at": _now_iso(),
            })
            staged["lease"] = None
            ev = self._append_wal("fail", {"task_id": failed["task_id"], "state": staged}, who="edge")
            staged["vector"] = dict(ev["seq"])
            self._state = staged
            self.save(force=True)

    # ---- edge↔cloud collaboration packets ----

    def snapshot_for_cloud(
        self,
        sanitized_user: str,
        sanitized_context: str,
        sanitize_text: Callable[[str], str],
    ) -> Dict[str, Any]:
        """Compact portable packet: vector + lease + delta progress (not full dump)."""
        with self._lock:
            task = dict(self._state.get("active_task") or {})
            conv = list(self._state.get("conversation") or [])[-6:]
            lease = dict(self._state.get("lease") or {})
            self._write_checkpoint_nolock(reason="cloud_packet", backend="cloud", force=True)
            live = self._state.get("active_task") or {}
            cp = dict(live.get("latest_checkpoint") or {})
            task = dict(live)
            vc = dict(self._state.get("vector") or {})
            sem = build_semantic_checkpoint(
                intent=task.get("intent") or "",
                user_text=sanitized_user,
                partial_response=task.get("partial_response") or "",
                step_status=task.get("step_status") or [],
                route=task.get("route") or {},
                saga_phase=task.get("saga_phase") or "",
            )
            sem["at"] = _now_iso()
            # Renew cloud lease expectation in packet
            if task:
                lease = {
                    "holder": "cloud",
                    "task_id": task.get("task_id"),
                    "expires_at": time.time() + self.lease_ttl,
                    "renewed_at": _now_iso(),
                }
        partial = task.get("partial_response") or ""
        packet = {
            "protocol": "med_agent_delta_v3",
            "task_id": task.get("task_id"),
            "intent": task.get("intent"),
            "vector": vc,
            "lease": {
                "holder": lease.get("holder"),
                "ttl_sec": self.lease_ttl,
                "expires_at": lease.get("expires_at"),
            },
            "saga_phase": task.get("saga_phase"),
            "checkpoint": cp,
            "semantic_checkpoint": sem,
            "plan_progress": task.get("step_status") or [],
            "partial_response": "",
            "partial_len": len(partial),
            "partial_offset": cp.get("partial_offset", len(partial)),
            "partial_hash": cp.get("partial_hash") or _partial_hash(partial),
            "recent_conversation": conv,
            "user_text_sanitized": sanitized_user,
            "context_sanitized": sanitized_context[:1500],
            "note": (
                "端侧权威；云端仅基于本脱敏增量续写。"
                "从 partial_offset 处接着写，勿重复已生成内容。"
                "可返回 partial_chunks（带 seq）或 full partial + hash。"
                "请在回复末尾附 JSON 块 "
                "{\"delta\":{\"partial_len\":N,\"partial_offset\":N,\"partial_hash\":\"...\","
                "\"partial_chunks\":[...],\"vector\":{...}}} 便于端侧序重放合并。"
            ),
        }

        def sanitize_value(value: Any) -> Any:
            if isinstance(value, str):
                return sanitize_text(value)
            if isinstance(value, list):
                return [sanitize_value(item) for item in value]
            if isinstance(value, dict):
                return {key: sanitize_value(item) for key, item in value.items()}
            return value

        packet = sanitize_value(packet)
        safe_partial = sanitize_text(partial)
        packet["partial_response"] = safe_partial[-600:]
        packet["partial_len"] = len(safe_partial)
        packet["partial_offset"] = len(safe_partial)
        packet["partial_hash"] = _partial_hash(safe_partial)
        packet["checkpoint"]["partial_offset"] = len(safe_partial)
        packet["checkpoint"]["partial_hash"] = _partial_hash(safe_partial)
        projection_id = f"projection-{uuid.uuid4().hex[:12]}"
        with self._lock:
            live = self._state.get("active_task")
            if (not live or live.get("task_id") != task.get("task_id")
                    or live.get("partial_response") != partial
                    or self._state.get("vector") != vc):
                raise RuntimeError("task changed while preparing cloud packet")
            projection_vector = dict(vc)
            projection_vector["edge"] = int(projection_vector.get("edge", 0)) + 1
            projection = {
                "id": projection_id,
                "raw_hash": _partial_hash(partial),
                "raw_offset": len(partial),
                "safe_hash": _partial_hash(safe_partial),
                "safe_offset": len(safe_partial),
                "vector": projection_vector,
                "accepted_hash": None,
            }
            self._append_wal(
                "projection",
                {"task_id": task.get("task_id"), "projection": projection,
                 "semantic_checkpoint": sem, "lease": lease},
                who="edge", vc=projection_vector,
            )
            live["cloud_projection"] = projection
            live["semantic_checkpoint"] = sem
            self._state["lease"] = lease
            self.save(force=True)
            packet["vector"] = dict(self._state.get("vector") or {})
        packet["projection_id"] = projection_id
        packet["note"] = (
            "端侧保存原文，仅用脱敏片段作为续写上下文。"
            "请只返回新增文本，并在回复末尾附 JSON 块 "
            "{\"delta\":{\"task_id\":\"...\",\"projection_id\":\"...\","
            "\"continuation\":\"新增文本\",\"continuation_hash\":\"SHA256前16位\","
            "\"vector\":{\"edge\":N,\"cloud\":N}}}。"
        )
        return packet

    def _commit_remote_merge_nolock(self, staged_task: Dict, decision: str,
                                    remote_vc: Dict, added: int = 0) -> Dict[str, int]:
        current = self._state.get("vector") or {}
        vector = {
            "edge": max(int(current.get("edge", 0)), int(remote_vc.get("edge", 0))),
            "cloud": max(int(current.get("cloud", 0)), int(remote_vc.get("cloud", 0))) + 1,
        }
        if decision != "skip":
            partial = staged_task.get("partial_response") or ""
            cp = self._make_checkpoint(backend="cloud", reason=decision)
            cp["partial_offset"] = len(partial)
            cp["partial_hash"] = _partial_hash(partial)
            cp["vector"] = dict(vector)
            staged_task["latest_checkpoint"] = cp
        sc = build_semantic_checkpoint(
            intent=staged_task.get("intent") or "",
            user_text=staged_task.get("user_text") or "",
            partial_response=staged_task.get("partial_response") or "",
            step_status=staged_task.get("step_status") or [],
            route=staged_task.get("route") or {},
            saga_phase=staged_task.get("saga_phase") or "",
        )
        sc["at"] = _now_iso()
        staged_task["semantic_checkpoint"] = sc
        self._append_wal(
            "merge",
            {"task_id": staged_task.get("task_id"), "decision": decision,
             "added": added, "remote_vc": remote_vc, "task": staged_task},
            who="cloud", vc=vector,
        )
        self._state["active_task"] = staged_task
        self.save(force=True)
        return dict(self._state["vector"])

    def merge_remote_delta(self, delta: Dict[str, Any]) -> Dict[str, Any]:
        """Merge cloud progress after verifying hash, prefix, and chunk order."""
        with self._lock:
            if not delta:
                return {"merged": False, "reason": "empty"}
            # Allow nested {"delta": {...}}
            if "delta" in delta and isinstance(delta["delta"], dict):
                delta = delta["delta"]
            task = self._state.get("active_task")
            if not task:
                return {"merged": False, "reason": "no_active_task"}
            if delta.get("task_id") and delta["task_id"] != task.get("task_id"):
                return {"merged": False, "reason": "task_mismatch"}

            if "projection_id" in delta or "continuation" in delta:
                projection = task.get("cloud_projection") or {}
                if not delta.get("task_id") or delta.get("projection_id") != projection.get("id"):
                    return {"merged": False, "reason": "projection_mismatch"}
                continuation = delta.get("continuation")
                if not isinstance(continuation, str) or not continuation:
                    return {"merged": False, "reason": "empty_continuation"}
                continuation_hash = delta.get("continuation_hash") or ""
                if _partial_hash(continuation) != continuation_hash:
                    return {"merged": False, "reason": "continuation_hash_mismatch"}
                if projection.get("accepted_hash") is not None:
                    if projection["accepted_hash"] == continuation_hash:
                        return {"merged": True, "reason": "already_merged", "added": 0}
                    return {"merged": False, "reason": "projection_already_used"}
                raw = task.get("partial_response") or ""
                if (len(raw) != projection.get("raw_offset")
                        or _partial_hash(raw) != projection.get("raw_hash")):
                    return {"merged": False, "reason": "local_checkpoint_changed"}
                if (task.get("execution_target") != "cloud"
                        or (self._state.get("lease") or {}).get("holder") != "cloud"):
                    return {"merged": False, "reason": "cloud_lease_released"}
                remote_vc = delta.get("vector") or {}
                base_vc = projection.get("vector") or {}
                if not _vc_dominates(remote_vc, base_vc):
                    return {"merged": False, "reason": "stale_projection_vector"}
                if not _vc_dominates(remote_vc, self._state.get("vector") or {}):
                    return {"merged": False, "reason": "stale_local_vector"}
                entry = {
                    "id": f"pl-{uuid.uuid4().hex[:6]}",
                    "who": "cloud", "seq": dict(remote_vc),
                    "text": continuation, "at": _now_iso(),
                }
                next_log = ((task.get("partial_log") or []) + [entry])[-self.MAX_PARTIAL_LOG:]
                next_partial = (task.get("partial_response") or "") + continuation
                checkpoint = {
                    "checkpoint_id": f"cp-{uuid.uuid4().hex[:8]}",
                    "task_id": task.get("task_id"),
                    "partial_offset": len(next_partial),
                    "partial_hash": _partial_hash(next_partial),
                    "vector": dict(remote_vc),
                    "backend": "cloud",
                    "saga_phase": task.get("saga_phase"),
                    "reason": "projection_merge",
                    "at": _now_iso(),
                }
                self._append_wal("partial", {
                    "task_id": task.get("task_id"),
                    "partial_len": len(next_partial),
                    "log_entry": entry,
                    "projection_accepted_hash": continuation_hash,
                    "checkpoint": checkpoint,
                }, who="cloud", vc=remote_vc)
                task["partial_log"] = next_log
                task["partial_response"] = next_partial
                projection["accepted_hash"] = continuation_hash
                task["latest_checkpoint"] = checkpoint
                self._update_semantic_checkpoint_nolock()
                self.save(force=True)
                return {"merged": True, "reason": "projection_continuation", "added": 1,
                        "partial_len": len(task["partial_response"])}

            if task.get("cloud_projection") and any(
                delta.get(key) for key in ("partial_chunks", "partial_log_tail", "partial_response", "partial")
            ):
                return {"merged": False, "reason": "projection_required"}

            remote_vc = delta.get("vector") or {}
            local_vc = dict(self._state.get("vector") or {})
            remote_chunks = delta.get("partial_chunks") or delta.get("partial_log_tail") or []
            if remote_chunks:
                remote_hash = delta.get("partial_hash") or ""
                if not remote_hash:
                    return {"merged": False, "reason": "missing_hash"}
                original_log = list(task.get("partial_log") or [])
                known = {self._chunk_key(entry) for entry in original_log}
                last_seq = (original_log[-1].get("seq") or {}) if original_log else {}
                for chunk in remote_chunks:
                    if not isinstance(chunk, dict) or not isinstance(chunk.get("seq"), dict):
                        return {"merged": False, "reason": "invalid_chunk"}
                    if self._chunk_key(chunk) not in known and last_seq and not _vc_dominates(chunk["seq"], last_seq):
                        return {"merged": False, "reason": "stale_chunk"}
                staged_task = copy.deepcopy(task)
                added = self._merge_partial_chunks_nolock(remote_chunks, task=staged_task)
                local_partial = staged_task.get("partial_response") or ""
                if _partial_hash(local_partial) != remote_hash:
                    return {"merged": False, "reason": "hash_mismatch_after_replay", "added": 0}
                vector = self._commit_remote_merge_nolock(staged_task, "seq_replay", remote_vc, added)
                return {
                    "merged": True,
                    "reason": "seq_replay",
                    "added": added,
                    "vector": vector,
                    "partial_len": len(local_partial),
                }

            remote_partial = delta.get("partial_response") or delta.get("partial") or ""
            remote_len = int(delta.get("partial_len") or len(remote_partial))
            remote_hash = delta.get("partial_hash") or ""
            local_partial = task.get("partial_response") or ""

            if remote_partial and not remote_hash:
                return {"merged": False, "reason": "missing_hash"}
            if remote_partial and remote_hash and _partial_hash(remote_partial) != remote_hash:
                return {
                    "merged": False,
                    "reason": "hash_mismatch",
                    "remote_len": remote_len,
                }
            if remote_partial and remote_len != len(remote_partial):
                return {"merged": False, "reason": "length_mismatch"}
            if remote_partial and local_partial and not remote_partial.startswith(local_partial):
                return {"merged": False, "reason": "prefix_mismatch"}

            decision = "skip"
            if _vc_dominates(remote_vc, local_vc) or (
                _vc_concurrent(remote_vc, local_vc) and remote_len > len(local_partial)
            ):
                staged_task = copy.deepcopy(task)
                if remote_partial and len(remote_partial) >= len(local_partial):
                    self._set_partial_from_remote_nolock(remote_partial, who="cloud", remote_vc=remote_vc, task=staged_task)
                    decision = "take_remote_partial"
                elif remote_len > len(local_partial) and remote_partial:
                    self._set_partial_from_remote_nolock(remote_partial, who="cloud", remote_vc=remote_vc, task=staged_task)
                    decision = "take_remote_partial"
                vector = self._commit_remote_merge_nolock(staged_task, decision, remote_vc)
                return {"merged": True, "reason": decision, "vector": vector}

            if remote_len > len(local_partial) and remote_partial and _vc_concurrent(remote_vc, local_vc):
                # A concurrent continuation may extend the same local prefix.
                staged_task = copy.deepcopy(task)
                self._set_partial_from_remote_nolock(remote_partial, who="cloud", remote_vc=remote_vc, task=staged_task)
                vector = self._commit_remote_merge_nolock(staged_task, "lww_length", remote_vc)
                return {"merged": True, "reason": "lww_length", "vector": vector}

            return {
                "merged": False,
                "reason": "local_newer_or_equal",
                "vector": local_vc,
                "local_len": len(local_partial),
                "remote_len": remote_len,
            }

    def resume_prompt_suffix(self) -> str:
        """Inject into local system prompt when resuming after handoff/failure."""
        with self._lock:
            task = self._state.get("active_task")
            if not task:
                return ""
            partial = task.get("partial_response") or ""
            hops = task.get("handoffs") or []
            vc = self._state.get("vector") or {}
            lease = self._state.get("lease") or {}
            cp = task.get("latest_checkpoint") or {}
            offset = int(cp.get("partial_offset") or len(partial))
            phash = cp.get("partial_hash") or _partial_hash(partial)
            saga = task.get("saga_phase") or SagaPhase.REASONING
            sem = task.get("semantic_checkpoint") or {}
            lines = ["【端云任务续接 · 幂等续写】"]
            lines.append(
                f"task_id={task.get('task_id')} intent={task.get('intent')} "
                f"saga={saga} vc=edge:{vc.get('edge', 0)}/cloud:{vc.get('cloud', 0)}"
            )
            lines.append(
                f"partial_offset={offset} partial_hash={phash} "
                f"（从 offset 处接着写，勿重复已生成内容）"
            )
            if lease:
                left = max(0.0, float(lease.get("expires_at", 0)) - time.time())
                lines.append(f"lease={lease.get('holder')} remain={left:.1f}s")
            if hops:
                last = hops[-1]
                lines.append(
                    f"刚从{last.get('from')}切换到{last.get('to')}：{last.get('reason')}"
                )
            if partial:
                lines.append(f"已生成片段 len={len(partial)}（勿重复，接着写）：{partial[:400]}")
            steps = task.get("step_status") or []
            done = [s for s in steps if s.get("status") == "done"]
            if done:
                lines.append(f"已完成工具步骤数：{len(done)}")
            if sem:
                topic = sem.get("topic") or sem.get("intent")
                if topic:
                    lines.append(f"语义摘要 topic={topic} {sem.get('tool_summary', '')}")
                if sem.get("entities_generalized"):
                    lines.append(f"实体(泛化): {', '.join(sem['entities_generalized'][:4])}")
                if sem.get("risk_flags"):
                    lines.append(f"风险标记: {', '.join(sem['risk_flags'])}")
                if sem.get("partial_summary"):
                    lines.append(f"进度摘要: {sem['partial_summary'][:120]}")
            return "\n".join(lines)

    def get_public_status(self) -> Dict[str, Any]:
        with self._lock:
            task = self._state.get("active_task")
            lease = self._state.get("lease")
            lease_ok = bool(lease) and float(lease.get("expires_at", 0)) > time.time()
            cp = (task or {}).get("latest_checkpoint") or {}
            sem = (task or {}).get("semantic_checkpoint") or {}
            return {
                "has_active_task": bool(task),
                "task_id": (task or {}).get("task_id"),
                "task_status": (task or {}).get("status"),
                "execution_target": (task or {}).get("execution_target"),
                "saga_phase": (task or {}).get("saga_phase"),
                "last_route": self._state.get("last_route"),
                "conversation_turns": len(self._state.get("conversation") or []) // 2,
                "updated_at": self._state.get("updated_at"),
                "sync_mode": self._state.get("sync_mode", self.SYNC_MODE),
                "vector": dict(self._state.get("vector") or {}),
                "lease_holder": (lease or {}).get("holder") if lease_ok else None,
                "lease_alive": lease_ok,
                "wal_lines": self._wal_lines,
                "wal_replay_error": self._wal_replay_error,
                "partial_len": len((task or {}).get("partial_response") or ""),
                "partial_log_len": len((task or {}).get("partial_log") or []),
                "partial_offset": cp.get("partial_offset"),
                "partial_hash": cp.get("partial_hash"),
                "checkpoint_id": cp.get("checkpoint_id"),
                "partial_integrity_ok": self._verify_partial_integrity_nolock() if task else None,
                "semantic_topic": sem.get("topic"),
                "semantic_tool_summary": sem.get("tool_summary"),
            }
