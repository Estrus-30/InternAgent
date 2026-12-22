using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;

sealed class Launcher : Form
{
    const string Home = "http://127.0.0.1:4173/today?mode=real";
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    readonly Label status = new Label();
    readonly Button open = new Button();
    readonly Button stop = new Button();
    Process service;
    bool stopping;
    bool ready;
    string failure;

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        bool first;
        using (var mutex = new Mutex(true, @"Local\InternAgent.Desktop", out first))
        {
            if (!first)
            {
                MessageBox.Show("InternAgent 已打开或正在安装。请在任务栏找到原窗口。", "InternAgent");
                return;
            }
            Application.Run(new Launcher());
        }
    }

    Launcher()
    {
        Text = "InternAgent  ·  实习助手";
        Font = new Font("Microsoft YaHei UI", 10);
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Font;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        BackColor = Color.White;
        ClientSize = new Size(482, 218);
        var title = new Label {Text = "InternAgent", Font = new Font("Segoe UI", 22, FontStyle.Bold),
            ForeColor = Color.FromArgb(20, 84, 78), AutoSize = true, Location = new Point(24, 18)};
        status.SetBounds(28, 78, 428, 58);
        open.SetBounds(28, 146, 162, 43);
        open.FlatStyle = FlatStyle.Flat;
        open.BackColor = Color.FromArgb(18, 108, 97);
        open.ForeColor = Color.White;
        open.Text = "打开求职看板";
        open.Click += delegate { if (ready) Browse(Home); else StartService(); };
        var folder = new Button { Text = "打开项目目录" };
        folder.SetBounds(201, 146, 130, 43);
        folder.Click += delegate { Browse(Root); };
        stop.SetBounds(342, 146, 111, 43);
        stop.Text = "停止并退出";
        stop.Click += delegate { Close(); };
        Controls.AddRange(new Control[] {title, status, open, folder, stop});
        Shown += delegate { StartService(); };
        FormClosing += OnClose;
    }

    void Browse(string target)
    {
        try { Process.Start(new ProcessStartInfo(target) { UseShellExecute = true }); }
        catch (Exception) { status.Text = "请手动打开 " + target; }
    }

    internal static ProcessStartInfo ServiceInfo()
    {
        string runtime = Path.Combine(Root, "runtime");
        var info = new ProcessStartInfo(Path.Combine(runtime, "python.exe"),
            "-I -B -u -X utf8 -m apply_bot.dashboard --prod --managed --no-open --real");
        info.WorkingDirectory = Path.Combine(Root, "automation");
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = info.RedirectStandardInput = info.RedirectStandardError = true;
        info.StandardOutputEncoding = info.StandardErrorEncoding = Encoding.UTF8;
        var env = info.EnvironmentVariables;
        env["PATH"] = runtime + ";" + Path.Combine(runtime, "playwright", "driver") + ";" + env["PATH"];
        env["OH_BUN"] = Path.Combine(runtime, "bun.exe");
        env["OH_STATE_DIR"] = Path.Combine(info.WorkingDirectory, "apply_bot", "state");
        env["OH_DB_PATH"] = Path.Combine(env["OH_STATE_DIR"], "job_search.db");
        env["OH_QUIET_LOG"] = "1";
        env["NEXT_TELEMETRY_DISABLED"] = "1";
        env.Remove("NODE_OPTIONS");
        env.Remove("NODE_PATH");
        env.Remove("OH_PUBLIC_MODE");
        return info;
    }

    void StartService()
    {
        if (service != null) return;
        status.Text = "正在启动本机看板…";
        failure = "启动失败。请检查项目目录的写入权限，或重新安装。";
        open.Enabled = false;
        var child = new Process { StartInfo = ServiceInfo() };
        service = child;
        child.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) {
            if (e.Data == null) return;
            if (e.Data.Contains("端口不可用"))
                failure = "本机端口已被占用。请检查是否已启动其他版本的看板，再点击重试。";
            if (e.Data.StartsWith("InternAgent 已启动 "))
                BeginInvoke((Action)delegate {
                    if (service != child || stopping || child.HasExited) return;
                    ready = open.Enabled = true;
                    open.Text = "打开求职看板";
                    status.Text = "看板正在运行。可以最小化此窗口，任务完成后再退出。";
                    Browse(Home);
                });
        };
        child.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) {
            if (e.Data != null && e.Data.Contains("PermissionError"))
                failure = "请检查安装目录的写入权限，关闭正在占用文件的程序后重试。";
        };
        var worker = new Thread(delegate() {
            try {
                child.Start();
                child.BeginOutputReadLine();
                child.BeginErrorReadLine();
                child.WaitForExit();
            }
            catch (Exception) { failure = "未能启动内置运行环境。请重新安装 InternAgent。"; }
            BeginInvoke((Action)delegate {
                service = null;
                child.Dispose();
                ready = false;
                if (stopping) { Close(); return; }
                status.Text = failure;
                open.Text = "重试启动";
                open.Enabled = true;
            });
        });
        worker.IsBackground = true;
        worker.Start();
    }

    void OnClose(object sender, FormClosingEventArgs e)
    {
        if (service == null) return;
        e.Cancel = true;
        if (stopping) return;
        if (MessageBox.Show("退出会中断正在运行的搜索或表单操作。确定退出吗？",
            Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
        if (service == null) { e.Cancel = false; return; }
        try { service.StandardInput.Close(); }
        catch (InvalidOperationException) { status.Text = "正在启动，请稍后再退出。"; return; }
        catch (IOException) { }
        stopping = true;
        open.Enabled = stop.Enabled = false;
        status.Text = "正在停止本机服务…";
    }
}
