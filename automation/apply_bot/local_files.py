"""本地写入互斥。进程退出后系统自动释放锁，保留空锁文件避免竞争。"""
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import os


@contextmanager
def exclusive(path: Path):
    """调用者持锁完成整个读取、判断、写入过程。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def atomic_text(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
    try:
        with name.open("wb") as stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def atomic_json(path: Path, data):
    atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
