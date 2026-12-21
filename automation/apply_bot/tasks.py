"""本机后台任务机制（R7）。

目标：耗时爬取 / 填表任务不阻塞普通 HTTP 请求。请求返回 task ID，后台
搜索和申请各用一个串行线程，前端轮询进度；失败状态可恢复可见。

约束：
- 只执行本模块登记的固定任务类型，参数经校验；绝不接受网页传入的
  shell 命令、可执行文件或任意路径。
- 同一 (kind, key) 幂等：pending/running 时重复请求返回同一 task ID。
- 浏览器申请任务天然串行（单 worker），同一申请同时只有一个自动化任务。
- 任务状态持久化到 state/tasks.json；服务重启时上一进程遗留的 queued 和 running
  标记为 interrupted（不伪造完成）。

各任务类型的执行体见 ``job_tasks.py``。
"""
from __future__ import annotations

from copy import deepcopy
import json
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import config

TASKS_PATH = config.STATE_DIR / "tasks.json"

TASK_KINDS = {
    "discover_preview": {"params": {"scheduled": bool}},
    "fill_job": {"params": {"job_id": str}},
    "check_entry": {"params": {"job_id": str}},
    "refresh_source": {"params": {"source": str, "keyword": str, "location": str}},
}

_lock = threading.RLock()
_write_lock = threading.Lock()
_queue: "queue.Queue[str]" = queue.Queue()
_search_queue: "queue.Queue[str]" = queue.Queue()
_tasks: dict[str, dict[str, Any]] = {}
_worker: threading.Thread | None = None
_started = False


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _load_persisted() -> None:
    try:
        payload = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), dict):
        return
    for task_id, task in payload["tasks"].items():
        if not isinstance(task, dict) or not isinstance(task.get("created_at", ""), str):
            continue
        if not isinstance(task.get("status"), str) or not isinstance(task.get("params", {}), dict):
            continue
        if task.get("status") in {"queued", "running"}:
            task["status"] = "interrupted"
            task["error"] = "服务重启导致任务中断；请重新发起"
        _tasks[task_id] = task


def _persist() -> bool:
    try:
        config.ensure_dirs()
        with _lock:
            # 只淘汰最早结束的任务，保留运行中任务和最近一次发现记录。
            finished = [key for key, task in _tasks.items() if task.get("status") not in {"queued", "running"}]
            last = next((k for k in reversed(finished) if _tasks[k].get("kind") == "discover_preview"), None)
            for key in finished[:-200]:
                if key != last:
                    del _tasks[key]
            tmp = TASKS_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"tasks": _tasks}, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(TASKS_PATH)
        return True
    except (OSError, ValueError, TypeError) as error:
        print(f"任务状态未能保存（{type(error).__name__}），重启后请核对任务进度")
        return False


def start_worker() -> None:
    """在 dashboard 服务进程启动时调用一次。"""
    global _worker, _started
    with _lock:
        if _started:
            return
        _load_persisted()
        if config.APPLICATION_DB.exists():
            from . import job_catalog
            with job_catalog.connect() as conn:
                conn.execute("""UPDATE job_decisions SET queue_status='blocked',queue_reason=?
                                WHERE queue_status='filling'""",
                             ("服务中断，可能已上传。请本人检查原申请，暂不自动重试。",))
                conn.commit()
        _started = True
        _worker = threading.Thread(target=_run_worker, args=(_queue,), name="oh-task-worker", daemon=True)
        _worker.start()
        threading.Thread(target=_run_worker, args=(_search_queue,), name="oh-search-worker", daemon=True).start()


def _run_worker(pending):
    while True:
        task_id = pending.get()
        try:
            if task_id is None:
                return
            _run_one(task_id)
        finally:
            pending.task_done()


def _run_one(task_id):
    with _lock:
        task = _tasks.get(task_id)
        if task is None or task.get("status") != "queued":
            return
        task.update(status="running", started_at=_now())
    try:
        if _persist() is False:
            raise ValueError("任务状态无法保存，未启动外部操作")
        runner = _resolve_runner(task)

        def run():
            last_flush = None

            def report(message):
                nonlocal last_flush
                now = time.monotonic()
                flush = last_flush is None or now - last_flush >= 1
                _progress(task_id, message, flush=flush)
                if flush:
                    last_flush = now

            return runner(task["params"], report)

        if task["kind"] in {"fill_job", "refresh_source"}:
            # 刷新正式岗位和填表不能同时改变岗位状态。只读预览无需持锁。
            with _write_lock:
                result = run()
        else:
            result = run()
        status = "blocked" if result.get("blocked") else ("partial" if result.get("partial") else "succeeded")
        changes = dict(status=status, result=result)
    except Exception as error:  # noqa: BLE001
        changes = dict(status="failed", error=f"{type(error).__name__}: {error}")
    with _lock:
        task.update(changes, finished_at=_now())
        _persist()


def _progress(task_id: str, message: str, *, flush=True) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task is not None:
            task.setdefault("progress", []).append({"ts": _now(), "message": str(message)[:500]})
            task["progress"] = task["progress"][-200:]
            if flush:
                _persist()


def _resolve_runner(task: dict[str, Any]) -> Callable[[dict, Callable[[str], None]], dict]:
    kind = task["kind"]
    if kind == "discover_preview":
        from . import daily_discovery

        return daily_discovery.run
    if kind == "check_entry":
        from .job_tasks import run_entry_check
        return run_entry_check
    if kind == "fill_job":
        from . import job_tasks

        return job_tasks.run_fill_job
    if kind == "refresh_source":
        from . import job_tasks

        return job_tasks.run_refresh_source
    raise ValueError(f"未知任务类型 {kind}")


def submit_task(kind: str, params: dict[str, Any]) -> dict[str, Any]:
    """登记任务。只接受登记过的 kind 与已校验参数；幂等。"""
    if kind not in TASK_KINDS:
        raise ValueError(f"不支持的任务类型: {kind}")
    if not isinstance(params, dict):
        raise ValueError("任务参数必须是对象")
    expected = TASK_KINDS[kind]["params"]
    clean: dict[str, Any] = {}
    for name, typ in expected.items():
        value = params.get(name)
        if value is None:
            continue
        if typ is bool and type(value) is not bool:
            raise ValueError(f"参数 {name} 必须是布尔值")
        if typ is str and not isinstance(value, str):
            raise ValueError(f"参数 {name} 必须是字符串")
        if typ is str and len(value) > 300:
            raise ValueError(f"参数 {name} 过长")
        clean[name] = value
    if kind in {"fill_job", "check_entry"} and not clean.get("job_id"):
        raise ValueError(f"{kind} 需要 job_id")
    if kind == "refresh_source" and not clean.get("source"):
        raise ValueError("refresh_source 需要 source")
    key = kind + ":" + json.dumps(clean, ensure_ascii=False, sort_keys=True)
    with _lock:
        for task in _tasks.values():
            same = task.get("idempotency_key") == key or kind == task.get("kind") == "discover_preview"
            if same and task.get("status") in {"queued", "running"}:
                return deepcopy(task)
            if (kind in {"check_entry", "fill_job"} and task.get("kind") in {"check_entry", "fill_job"}
                    and task.get("status") in {"queued", "running"}
                    and (task.get("params") or {}).get("job_id") == clean["job_id"]):
                raise ValueError("该岗位正在检查或填写，请先等待任务结束")
        if kind == "fill_job":
            from . import job_catalog
            from .job_tasks import fill_version
            job = job_catalog.get_job(clean["job_id"], include_private=True)
            if not job:
                raise ValueError("岗位不存在")
            clean["approved_version"] = fill_version(job)
        task_id = uuid.uuid4().hex[:20]
        task = {
            "id": task_id,
            "kind": kind,
            "params": clean,
            "idempotency_key": key,
            "status": "queued",
            "progress": [],
            "created_at": _now(),
        }
        _tasks[task_id] = task
        if _persist() is False:
            del _tasks[task_id]
            raise ValueError("任务记录无法保存，未启动任务")
        pending = _search_queue if kind in {"refresh_source", "discover_preview"} else _queue
        pending.put(task_id)
        return deepcopy(task)


def get_task(task_id: str) -> dict[str, Any] | None:
    with _lock:
        return deepcopy(_tasks.get(task_id))


def last_discovery():
    with _lock:
        return deepcopy(max((t for t in reversed(_tasks.values()) if t.get("kind") == "discover_preview"),
                        key=lambda t: t.get("created_at", ""), default={}))


def list_tasks(limit: int = 50) -> list[dict[str, Any]]:
    with _lock:
        tasks = sorted(reversed(_tasks.values()), key=lambda t: t.get("created_at") or "", reverse=True)
        return deepcopy(tasks[: max(1, min(limit, 200))])


def active_fill_job_ids() -> set[str]:
    with _lock:
        return {
            t["params"].get("job_id")
            for t in _tasks.values()
            if t.get("kind") == "fill_job" and t.get("status") in {"queued", "running"}
        }
