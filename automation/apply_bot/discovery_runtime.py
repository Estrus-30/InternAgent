"""供命令行和看板共用的单机搜索锁及最近一次运行记录。"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


@contextmanager
def claim(root):
    # 内核在进程退出时释放锁。保留空锁文件，避免两个进程锁住不同文件。
    root.mkdir(parents=True, exist_ok=True)
    with (root / "search.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            yield False
        else:
            yield True


def record(root, state):
    # 不记录关键词、个人信息、请求 URL 或异常内容。
    with NamedTemporaryFile(dir=root, encoding="utf-8", mode="w", delete=False) as tmp:
        json.dump(state, tmp, ensure_ascii=False)
    Path(tmp.name).replace(root / "last-run.json")


def read(root):
    path = root / "last-run.json"
    if not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not isinstance(state.get("status"), str):
            raise ValueError
        return state
    except ValueError as exc:
        raise ValueError("上次搜索状态无法核实，请检查 last-run.json。已暂停自动搜索。") from exc


def recent(root, task=None):
    state = read(root)
    if state.get("status") == "running":
        with claim(root) as acquired:
            if not acquired:
                return state
            state = read(root)
            if state.get("status") == "running":
                state["status"] = "interrupted"
    if not task or task.get("status") not in {"queued", "running"} and state.get("started_at", "") >= task.get("created_at", ""):
        return state
    return task
