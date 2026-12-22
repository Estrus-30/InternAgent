"""InternAgent 本机启动器。默认只检查和启动，安装依赖需显式指定 --install。"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from automation.apply_bot import desktop

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "automation/dashboard"
VENV = ROOT / ".venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NEXT = WEB / "node_modules/next/dist/bin/next"


def check_tools():
    if not desktop.supported():
        raise ValueError(desktop.UNSUPPORTED)
    if sys.version_info < (3, 10):
        raise ValueError("请先安装 Python 3.10 或更新版本，建议使用 3.12")
    node = shutil.which("node")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not node or not npm:
        raise ValueError("请先安装 Node.js 22.13 或更新版本和 npm，然后重新打开启动器")
    version = subprocess.check_output([node, "--version"], text=True).strip()
    match = re.match(r"v(\d+)\.(\d+)", version)
    if not match or tuple(map(int, match.groups())) < (22, 13):
        raise ValueError(f"Node.js {version} 过旧，请升级到 22.13 或更新版本")
    print(f"Node.js {version}", flush=True)
    return npm


def install(npm):
    if not PY.is_file():
        if VENV.exists():
            raise ValueError(".venv 已存在但缺少解释器，请先检查原环境")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    subprocess.run([str(PY), "-m", "pip", "install", "-r", str(ROOT / "automation/apply_bot/requirements.txt")],
                   check=True)
    if not NEXT.is_file():
        # 首次使用锁文件。中断重试时补齐依赖，避免清空已有目录。
        action = ["install", "--no-save"] if (WEB / "node_modules").exists() else ["ci"]
        subprocess.run([npm, *action, "--ignore-scripts", "--no-audit", "--no-fund"], cwd=WEB, check=True)
    else:
        print("已保留原有 node_modules，未重新安装前端依赖。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--install", action="store_true", help="首次安装到项目 .venv 和 dashboard/node_modules")
    action.add_argument("--check", action="store_true", help="离线检查环境，不启动服务")
    parser.add_argument("--no-open", action="store_true", help="不自动打开网页")
    parser.add_argument("--prod", action="store_true", help="使用已构建的生产前端")
    args = parser.parse_args()
    os.environ.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", NEXT_TELEMETRY_DISABLED="1")
    try:
        npm = check_tools()
        if args.install:
            install(npm)
        python = str(PY) if PY.is_file() else sys.executable
        if not NEXT.is_file():
            raise ValueError("缺少前端依赖。新安装请运行 python start.py --install，已有残缺依赖请先检查 automation/dashboard/node_modules")
        check = subprocess.run([python, "-c",
            "import sys; from playwright.sync_api import sync_playwright; "
            "from apply_bot import dashboard, daily_discovery; daily_discovery.settings(); "
            "print('Python', sys.version.split()[0], '· Playwright 和搜索配置就绪'); "
            "print('Bun', daily_discovery.find_bun())"],
            cwd=ROOT / "automation", capture_output=True, text=True, encoding="utf-8")
        if check.returncode:
            problem = check.stderr.strip().splitlines()
            raise ValueError((problem[-1] if problem else "环境自检失败") +
                             "\n请检查 Python 依赖、Bun 和搜索配置。首次安装请运行 python start.py --install")
        print(check.stdout.strip(), flush=True)
        if args.check or args.install:
            launch = "python start.py 或双击 start.cmd" if os.name == "nt" else "python3 start.py"
            print(f"环境检查通过。运行 {launch} 启动。")
            return 0
        command = [python, "-m", "apply_bot.dashboard", "--real"]
        if args.no_open:
            command.append("--no-open")
        if args.prod:
            command.append("--prod")
        return subprocess.call(command, cwd=ROOT / "automation")
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"未完成启动或安装。{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
