"""InternAgent 图形启动器。后台线程只通过队列更新界面。"""
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except ImportError:
    if sys.platform == "darwin":
        subprocess.run(["osascript", "-e", 'display alert "请安装包含 Tk 的 Python 3.12（python.org），再打开 InternAgent。"'])
    elif os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "请安装包含 Tcl/Tk 的 Python 3.12，再打开启动器。", "InternAgent", 16)
    raise

import start

PYTHON = Path(sys.executable)
if PYTHON.name.lower() == "pythonw.exe":
    PYTHON = PYTHON.with_name("python.exe")
URL = "http://127.0.0.1:4173/"
LINKS = {"Python": "https://www.python.org/downloads/", "Node.js": "https://nodejs.org/",
         "Bun": "https://bun.sh/"}


def spawn(args, cwd):
    return subprocess.Popen(
        [str(arg) for arg in args], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
             "PYTHONUNBUFFERED": "1", "NEXT_TELEMETRY_DISABLED": "1"})


def run(events, stop, install):
    try:
        if not start.desktop.supported():
            raise ValueError(start.desktop.UNSUPPORTED)
        if sys.version_info < (3, 10):
            raise ValueError("请安装 Python 3.10 或以上版本，建议使用 3.12。")
        from automation.apply_bot.daily_discovery import find_bun
        try:
            find_bun()
        except RuntimeError:
            raise ValueError("未找到 Bun。请点击下方 Bun 安装，再重新打开启动器。") from None
        with spawn([PYTHON, "start.py", "--install" if install else "--check"], start.ROOT) as check:
            last = ""
            for line in check.stdout:
                line = line.strip()
                if line:
                    last = line
                if line.startswith("Successfully installed") or line.startswith("Requirement already satisfied"):
                    events.put(("status", "正在准备看板，首次安装需要联网，请稍候。"))
                if line.startswith("未完成"):
                    events.put(("detail", line))
            if check.wait():
                raise ValueError(last or "安装检查失败，请确认网络和依赖。")
        events.put(("status", "正在启动本机看板，首次编译可能需要一会儿…"))
        python = start.PY if start.PY.is_file() else PYTHON
        with spawn([python, "-m", "apply_bot.dashboard", "--managed", "--real", "--no-open"],
                   start.ROOT / "automation") as service:
            def monitor():
                stop.wait()
                service.stdin.close()

            threading.Thread(target=monitor, daemon=True).start()
            last = ""
            for line in service.stdout:
                if line.startswith("InternAgent 已启动 "):
                    events.put(("ready", "看板已启动，使用期间请保留此窗口。"))
                elif line.strip():
                    last = line.strip()
            if service.wait() and not stop.is_set():
                raise ValueError(last or "看板启动失败，请检查端口和依赖。")
        events.put(("end", "服务已停止，可随时重新打开。"))
    except Exception as exc:
        events.put(("end", str(exc)[:220]))
    finally:
        stop.set()


class Launcher:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.running = self.busy = self.closing = False
        self.detail = ""
        self.retry_install = False
        root.title("InternAgent  ·  实习助手")
        root.configure(bg="#f3f6f6")
        root.protocol("WM_DELETE_WINDOW", self.close)
        font = "Microsoft YaHei UI" if os.name == "nt" else "PingFang SC"
        root.option_add("*Font", (font, 11))
        card = tk.Frame(root, bg="white", padx=30, pady=26)
        card.pack(fill="both", expand=True, padx=18, pady=18)

        def label(text, size, color, weight="normal"):
            widget = tk.Label(card, text=text, font=(font, size, weight), fg=color, bg="white",
                              justify="left", anchor="w", wraplength=490)
            widget.pack(fill="x", pady=4)
            return widget

        label("InternAgent", 23, "#18443e", "bold")
        label("发现实习机会，管理每一次申请", 13, "#283e47")
        self.status = label("", 11, "#396a66")
        self.progress = ttk.Progressbar(card, length=480, mode="indeterminate")
        self.progress.pack(fill="x", pady=12)
        actions = tk.Frame(card, bg="white")
        actions.pack(fill="x", pady=6)
        self.primary = tk.Button(actions, command=self.launch, bg="#126d60", fg="white" if os.name == "nt" else "black",
                                 padx=16, pady=9, relief="flat", cursor="hand2")
        self.primary.pack(side="left")
        self.demo = ttk.Button(actions, text="查看演示", command=lambda: self.launch(True))
        self.demo.pack(side="left", padx=10)
        self.stop_button = ttk.Button(actions, text="停止服务", command=self.stop)
        self.stop_button.pack(side="right")
        label("首次使用请先安装以下工具，安装后重新打开本窗口。", 10, "#556877")
        links = tk.Frame(card, bg="white")
        links.pack(fill="x")
        for name, url in LINKS.items():
            link = tk.Label(links, text=name, fg="#106b67", bg="white", cursor="hand2", padx=6)
            link.bind("<Button-1>", lambda _, target=url: webbrowser.open(target))
            link.pack(side="left")
        self.reset("准备好后点击下方按钮。首次安装会联网下载项目依赖。")
        root.after(100, self.poll)

    def reset(self, message):
        self.running = self.busy = False
        self.progress.stop()
        self.status.configure(text=message)
        self.primary.configure(text="重试安装并打开" if self.retry_install else
                               "打开求职看板" if self.installed() else "安装并打开看板", state="normal")
        self.demo.configure(state="normal" if self.installed() and not self.retry_install else "disabled")
        self.stop_button.configure(state="disabled")

    @staticmethod
    def installed():
        return start.PY.is_file() and start.NEXT.is_file()

    def launch(self, demo=False):
        self.page = URL + ("jobs?mode=demo" if demo else "today?mode=real")
        if self.running:
            self.open_page()
        elif not self.busy:
            self.busy = True
            self.detail = ""
            self.signal = threading.Event()
            self.status.configure(text="正在检查环境和项目依赖…")
            self.progress.start()
            self.primary.configure(state="disabled")
            self.demo.configure(state="disabled")
            install = self.retry_install or not self.installed()
            self.retry_install = False
            threading.Thread(target=run, args=(self.events, self.signal, install), daemon=True).start()

    def open_page(self):
        try:
            if webbrowser.open(self.page):
                return
        except OSError:
            pass
        self.status.configure(text="请在浏览器打开 " + self.page)

    def poll(self):
        while not self.events.empty():
            event, message = self.events.get()
            if event == "end":
                if self.closing:
                    self.root.destroy()
                    return
                self.reset(self.detail or message)
            elif event == "detail":
                self.retry_install = "playwright" in message.lower() or "returned non-zero exit status" in message
                if self.retry_install:
                    self.detail = "依赖安装不完整。请检查网络和文件夹写入权限，再点击重试。"
                else:
                    self.detail = message
            elif event == "ready":
                self.reset(message)
                self.running = True
                self.stop_button.configure(state="normal")
                self.open_page()
            else:
                self.status.configure(text=message)
        self.root.after(100, self.poll)

    def stop(self, close=False):
        if not messagebox.askyesno("停止本机看板", "这会中断正在执行的任务。确定停止此窗口启动的服务吗？"):
            return
        self.closing = close
        self.signal.set()
        self.running = False
        self.busy = True
        for button in (self.primary, self.demo, self.stop_button):
            button.configure(state="disabled")
        self.status.configure(text="正在停止服务…")

    def close(self):
        if self.running:
            self.stop(True)
        elif self.busy:
            messagebox.showinfo("InternAgent", "正在处理，请稍后再关闭。")
        else:
            self.root.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    Launcher(window)
    window.mainloop()
