"""本地业务数据快照。恢复到全新目录，绝不直接写回正在使用的文件。"""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import uuid

from . import config, discovery_runtime
from .local_files import atomic_json

DB = "automation/apply_bot/state/job_search.db"
KIND = "internagent-data-v1"


def files():
    state = "automation/apply_bot/state/"
    paths = {
        DB: config.APPLICATION_DB,
        "job_search_tracker.csv": config.TRACKER_CSV,
        "job_scraper/seen_jobs.json": config.SEEN_JOBS_JSON,
        state + "apply_log.json": config.APPLY_LOG,
        state + "source_runs.jsonl": config.SOURCE_RUN_LOG,
    }
    for name in ("discovery.json", "company_sources.json"):
        paths["automation/profile/" + name] = config.AUTOMATION_DIR / "profile" / name
    for name in ("history.json", "latest.json", "latest.txt", "campus-index.json", "last-run.json"):
        paths[state + "discovery/" + name] = config.STATE_DIR / "discovery" / name
    return paths


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def regular_file(root, name):
    path = root / name
    # 只允许清单中的固定相对路径，拒绝符号链接及 Windows 目录联接。
    if not path.is_file() or path.resolve() != root.resolve() / name:
        raise ValueError(f"缺失文件或路径异常 {name}")
    return path


def verify(root):
    root = Path(root)
    manifest = json.loads(regular_file(root, "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("kind") != KIND:
        raise ValueError("备份版本不匹配")
    hashes = manifest.get("sha256")
    if not isinstance(hashes, dict) or DB not in hashes or hashes.keys() - files().keys():
        raise ValueError("备份清单异常")
    for name, expected in hashes.items():
        path = regular_file(root, name)
        if digest(path) != expected:
            raise ValueError(f"文件校验失败 {name}")
        if name.endswith(".json"):
            json.loads(path.read_text(encoding="utf-8-sig"))
    uri = (root / DB).resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("数据库完整性检查未通过")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"jobs", "applications"} & tables:
            raise ValueError("缺少业务数据表")
    return manifest


def _publish(stage, target):
    # 仅对已验证的临时目录改名，不合并、不删除既有目录。
    verify(stage)
    if target.exists() or target.is_symlink():
        raise FileExistsError("目标已存在，请指定全新目录")
    stage.rename(target)
    return target


def create():
    root = config.STATE_DIR / "backups"
    root.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    dest = root / (now.strftime("business-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    with discovery_runtime.claim(config.STATE_DIR / "discovery") as acquired:
        if not acquired:
            raise RuntimeError("搜索进行中，请在完成后备份")
        with TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "snapshot"
            hashes = {}
            for name, source in files().items():
                if not source.exists() and name != DB:
                    continue
                if not source.is_file() or source.is_symlink():
                    raise ValueError(f"源文件缺失或异常 {name}")
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if name == DB:
                    uri = source.resolve().as_uri() + "?mode=ro"
                    with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(target)) as dst:
                        src.backup(dst)
                        dst.execute("PRAGMA journal_mode=DELETE")
                else:
                    shutil.copyfile(source, target)
                hashes[name] = digest(target)
            atomic_json(stage / "manifest.json", {"kind": KIND, "created": now.isoformat(), "sha256": hashes})
            return _publish(stage, dest)


def restore(root, target):
    root, target = Path(root), Path(target).absolute()
    manifest = verify(root)
    if target.exists() or target.is_symlink():
        raise FileExistsError("目标已存在，请指定全新目录")
    if target.resolve().is_relative_to(root.resolve()):
        raise ValueError("恢复目录不可位于原备份内")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "recovered"
        for name in manifest["sha256"]:
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(regular_file(root, name), dest)
        atomic_json(stage / "manifest.json", manifest)
        return _publish(stage, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("create")
    commands.add_parser("verify").add_argument("backup", type=Path)
    recovery = commands.add_parser("restore")
    recovery.add_argument("backup", type=Path)
    recovery.add_argument("--to", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.action == "create":
            print(create())
        elif args.action == "verify":
            print("校验通过，共", len(verify(args.backup)["sha256"]), "份业务文件")
        else:
            print("已恢复到独立目录", restore(args.backup, args.to))
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
