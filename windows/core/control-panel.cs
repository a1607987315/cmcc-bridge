using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Management;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace CmccBridgeControlPanel
{
    public class MainForm : Form
    {
        private Label lblService;
        private Label lblExe;
        private Label lblZip;
        private TextBox txtLog;
        private Button btnStart;
        private Button btnStopKeep;
        private Button btnStopDelete;
        private Button btnOpen;
        private Button btnRefresh;
        private Button btnExit;
        private Process _serviceProc;
        private System.Windows.Forms.Timer _logTimer;
        private string _logPath;
        private long _logOffset;

        private static readonly Color C_Bg = Color.FromArgb(245, 246, 248);
        private static readonly Color C_Card = Color.FromArgb(255, 255, 255);
        private static readonly Color C_Blue = Color.FromArgb(37, 99, 235);
        private static readonly Color C_Green = Color.FromArgb(22, 163, 74);
        private static readonly Color C_Red = Color.FromArgb(220, 38, 38);
        private static readonly Color C_Amber = Color.FromArgb(217, 119, 6);
        private static readonly Color C_Gray = Color.FromArgb(107, 114, 128);
        private static readonly Color C_Text = Color.FromArgb(31, 41, 55);

        public MainForm()
        {
            Text = "CMCC Bridge 控制面板";
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            ClientSize = new Size(520, 442);
            BackColor = C_Bg;
            Font = new Font("Microsoft YaHei UI", 9F);

            Panel topBar = new Panel();
            topBar.Location = new Point(0, 0);
            topBar.Size = new Size(520, 4);
            topBar.BackColor = C_Blue;
            Controls.Add(topBar);

            Label title = new Label();
            title.Text = "CMCC Bridge 控制面板";
            title.Location = new Point(16, 12);
            title.Size = new Size(300, 28);
            title.Font = new Font("Microsoft YaHei UI", 14F, FontStyle.Bold);
            title.ForeColor = C_Blue;
            Controls.Add(title);

            Label subtitle = new Label();
            subtitle.Text = "移动摄像头 · RTSP / ONVIF 桥接";
            subtitle.Location = new Point(16, 40);
            subtitle.Size = new Size(300, 18);
            subtitle.ForeColor = C_Gray;
            Controls.Add(subtitle);

            Panel card = new Panel();
            card.Location = new Point(12, 64);
            card.Size = new Size(496, 72);
            card.BackColor = C_Card;
            Controls.Add(card);

            lblService = NewLabel(12, 72, 472, 20, 9F, FontStyle.Bold, C_Text);
            lblExe = NewLabel(12, 96, 472, 18, 9F, FontStyle.Regular, C_Gray);
            lblZip = NewLabel(12, 116, 472, 18, 9F, FontStyle.Regular, C_Gray);
            card.Controls.Add(lblService);
            card.Controls.Add(lblExe);
            card.Controls.Add(lblZip);
            // 相对 card 定位
            lblService.Location = new Point(16, 8);
            lblExe.Location = new Point(16, 32);
            lblZip.Location = new Point(16, 52);

            btnStart = NewButton("启动服务", 12, 148, 150, 38, C_Blue);
            btnStopKeep = NewButton("停止（保留 exe）", 170, 148, 170, 38, C_Amber);
            btnStopDelete = NewButton("停止并删除 exe", 348, 148, 160, 38, C_Red);
            btnOpen = NewButton("打开状态页", 12, 194, 240, 38, C_Blue);
            btnRefresh = NewButton("刷新状态", 260, 194, 120, 38, C_Gray);
            btnExit = NewButton("退出", 388, 194, 120, 38, C_Gray);

            btnStart.Click += BtnStart_Click;
            btnStopKeep.Click += BtnStopKeep_Click;
            btnStopDelete.Click += BtnStopDelete_Click;
            btnOpen.Click += BtnOpen_Click;
            btnRefresh.Click += BtnRefresh_Click;
            btnExit.Click += BtnExit_Click;

            Label logTitle = new Label();
            logTitle.Text = "运行日志";
            logTitle.Location = new Point(14, 244);
            logTitle.Size = new Size(120, 18);
            logTitle.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Bold);
            logTitle.ForeColor = C_Gray;
            Controls.Add(logTitle);

            txtLog = new TextBox();
            txtLog.Location = new Point(12, 264);
            txtLog.Size = new Size(496, 166);
            txtLog.Multiline = true;
            txtLog.ReadOnly = true;
            txtLog.ScrollBars = ScrollBars.Vertical;
            txtLog.BackColor = Color.FromArgb(30, 30, 30);
            txtLog.ForeColor = Color.FromArgb(220, 220, 220);
            txtLog.Font = new Font("Consolas", 9F);
            txtLog.BorderStyle = BorderStyle.None;
            Controls.Add(txtLog);

            Controls.Add(btnStart);
            Controls.Add(btnStopKeep);
            Controls.Add(btnStopDelete);
            Controls.Add(btnOpen);
            Controls.Add(btnRefresh);
            Controls.Add(btnExit);

            // 日志用文件轮询：PowerShell 的 Write-Host 在输出重定向时不进 stdout 管道，
            // 直接重定向进程输出会一条日志都收不到。改成脚本把日志写文件，面板定时读取。
            _logPath = Path.Combine(RuntimeDir, "bridge-console.log");
            // 面板启动时跳过历史日志：从文件当前末尾开始读，只显示本次会话新产生的内容，
            // 避免把上次运行的旧日志（如"解压完成"）误显示成刚刚发生的。
            _logOffset = 0;
            try { if (File.Exists(_logPath)) _logOffset = new FileInfo(_logPath).Length; } catch { }
            _logTimer = new System.Windows.Forms.Timer();
            _logTimer.Interval = 400;
            _logTimer.Tick += LogTimer_Tick;
            _logTimer.Start();

            RefreshStatus();
            Log("控制面板已就绪。");
            Log("提示：停止并删除 exe 只删除解压出的文件，windows-bin.zip 会保留。");
        }

        private Label NewLabel(int x, int y, int w, int h, float size, FontStyle style, Color color)
        {
            Label l = new Label();
            l.Location = new Point(x, y);
            l.Size = new Size(w, h);
            l.Font = new Font("Microsoft YaHei UI", size, style);
            l.ForeColor = color;
            return l;
        }

        private Button NewButton(string text, int x, int y, int w, int h, Color color)
        {
            Button b = new Button();
            b.Text = text;
            b.Location = new Point(x, y);
            b.Size = new Size(w, h);
            b.Font = new Font("Microsoft YaHei UI", 9F);
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderSize = 0;
            b.BackColor = color;
            b.ForeColor = Color.White;
            b.Cursor = Cursors.Hand;
            return b;
        }

        private void LogTimer_Tick(object sender, EventArgs e)
        {
            if (!File.Exists(_logPath)) return;
            try
            {
                using (FileStream fs = new FileStream(_logPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                {
                    if (fs.Length <= _logOffset) return;
                    fs.Position = _logOffset;
                    using (StreamReader sr = new StreamReader(fs, new UTF8Encoding(false)))
                    {
                        string rest = sr.ReadToEnd();
                        _logOffset = fs.Length;
                        string[] lines = rest.Replace("\r", "").Split('\n');
                        foreach (string line in lines)
                        {
                            if (!String.IsNullOrWhiteSpace(line)) Log(line);
                        }
                    }
                }
            }
            catch { }
        }

        private string AppDir
        {
            get { return Application.StartupPath; }
        }

        private string CoreDir
        {
            get { return Path.Combine(AppDir, "core"); }
        }

        private string RuntimeDir
        {
            get { return Path.Combine(AppDir, "runtime"); }
        }

        private void Log(string text)
        {
            if (String.IsNullOrEmpty(text)) return;
            string clean = text.Replace("\r", "").Replace("\n", "\r\n");
            txtLog.AppendText("[" + DateTime.Now.ToString("HH:mm:ss") + "] " + clean + "\r\n");
            txtLog.SelectionStart = txtLog.TextLength;
            txtLog.ScrollToCaret();
        }

        private bool PathInAppDir(string path)
        {
            if (String.IsNullOrEmpty(path)) return false;
            string root = RuntimeDir.TrimEnd('\\') + "\\";
            return path.StartsWith(root, StringComparison.OrdinalIgnoreCase);
        }

        private void RefreshStatus()
        {
            bool bridge = false;
            bool mtx = false;
            bool ffmpeg = false;

            try
            {
                ManagementObjectSearcher searcher = new ManagementObjectSearcher(
                    "SELECT Name, CommandLine, ExecutablePath FROM Win32_Process");
                foreach (ManagementObject obj in searcher.Get())
                {
                    string name = (obj["Name"] == null) ? "" : obj["Name"].ToString();
                    string cmd = (obj["CommandLine"] == null) ? "" : obj["CommandLine"].ToString();
                    string exePath = (obj["ExecutablePath"] == null) ? "" : obj["ExecutablePath"].ToString();

                    if (name.Equals("mediamtx.exe", StringComparison.OrdinalIgnoreCase) && PathInAppDir(exePath))
                        mtx = true;

                    if (name.Equals("ffmpeg.exe", StringComparison.OrdinalIgnoreCase) && PathInAppDir(exePath))
                        ffmpeg = true;

                    if ((name.Equals("python.exe", StringComparison.OrdinalIgnoreCase) ||
                         name.Equals("pythonw.exe", StringComparison.OrdinalIgnoreCase)) &&
                        cmd.IndexOf("bridge.py", StringComparison.OrdinalIgnoreCase) >= 0)
                        bridge = true;

                    if (name.Equals("bridge.exe", StringComparison.OrdinalIgnoreCase) && PathInAppDir(exePath))
                        bridge = true;
                }
            }
            catch (Exception ex)
            {
                Log("[状态读取失败] " + ex.Message);
            }

            lblService.Text = "服务状态：桥接 " + (bridge ? "● 运行中" : "○ 未运行") +
                              "   MediaMTX " + (mtx ? "● 运行中" : "○ 未运行") +
                              "   ffmpeg " + (ffmpeg ? "● 运行中" : "○ 未运行");
            lblService.ForeColor = bridge ? C_Green : C_Gray;

            string ffmpegExe = Path.Combine(RuntimeDir, "ffmpeg.exe");
            string mtxExe = Path.Combine(RuntimeDir, "mediamtx.exe");
            lblExe.Text = "解压文件：ffmpeg.exe " + (File.Exists(ffmpegExe) ? "存在" : "未解压") +
                          " ｜ mediamtx.exe " + (File.Exists(mtxExe) ? "存在" : "未解压");

            string zip = Path.Combine(RuntimeDir, "windows-bin.zip");
            bool zipOk = File.Exists(zip);
            lblZip.Text = "工具包：windows-bin.zip " + (zipOk ? "正常" : "缺失");
            lblZip.ForeColor = zipOk ? C_Green : C_Red;
        }

        private void RunStopScript(string extraArgs, string title)
        {
            string script = Path.Combine(CoreDir, "stop-cleanup.ps1");
            if (!File.Exists(script))
            {
                Log("[错误] 找不到 stop-cleanup.ps1");
                return;
            }

            Log(title);
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = "powershell.exe";
            psi.Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"" + script + "\"" +
                            (String.IsNullOrEmpty(extraArgs) ? "" : " " + extraArgs);
            psi.WorkingDirectory = AppDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;

            try
            {
                Process p = Process.Start(psi);
                string output = p.StandardOutput.ReadToEnd();
                string error = p.StandardError.ReadToEnd();
                p.WaitForExit();
                Log(output);
                if (!String.IsNullOrEmpty(error)) Log("[错误输出] " + error);
                Log("完成，退出码：" + p.ExitCode);
            }
            catch (Exception ex)
            {
                Log("[执行失败] " + ex.Message);
            }

            _serviceProc = null;
            RefreshStatus();
        }

        private void BtnStart_Click(object sender, EventArgs e)
        {
            if (_serviceProc != null && !_serviceProc.HasExited)
            {
                Log("服务已在运行，无需重复启动。");
                RefreshStatus();
                return;
            }

            string script = Path.Combine(CoreDir, "start.ps1");
            if (!File.Exists(script))
            {
                Log("[错误] 找不到 core\\start.ps1");
                return;
            }

            Log("正在启动服务（日志显示在本窗口，不再弹出黑色控制台）...");
            try
            {
                // 先把日志文件的读取位置归零，避免读到上一次的旧内容
                try { File.WriteAllText(_logPath, "", new UTF8Encoding(false)); } catch { }
                _logOffset = 0;

                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = "powershell.exe";
                // 关键：用 -Command 把 start.ps1 的所有输出流（含 Write-Host 的 Information 流）
                // 合并后写入日志文件，面板再定时读取该文件显示。
                string escapedScript = script.Replace("'", "''");
                string escapedLog = _logPath.Replace("'", "''");
                psi.Arguments = "-NoProfile -ExecutionPolicy Bypass -Command \"& '" + escapedScript +
                                "' *>&1 | Out-File -FilePath '" + escapedLog + "' -Encoding utf8 -Append\"";
                psi.WorkingDirectory = AppDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";

                _serviceProc = Process.Start(psi);
                Thread.Sleep(1500);
                RefreshStatus();
            }
            catch (Exception ex)
            {
                Log("[启动失败] " + ex.Message);
            }
        }

        private void BtnStopKeep_Click(object sender, EventArgs e)
        {
            RunStopScript("-KeepExe", "正在停止服务（保留 exe）...");
        }

        private void BtnStopDelete_Click(object sender, EventArgs e)
        {
            DialogResult r = MessageBox.Show(
                "将停止桥接 / MediaMTX / ffmpeg，并删除解压出的 exe。\r\n" +
                "windows-bin.zip 会保留，下次启动会自动重新解压。\r\n\r\n继续吗？",
                "停止并删除",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question);
            if (r == DialogResult.Yes)
                RunStopScript("", "正在停止服务并删除 exe...");
        }

        private void BtnOpen_Click(object sender, EventArgs e)
        {
            try
            {
                Process.Start("http://localhost:9080/");
                Log("已打开状态页：http://localhost:9080/");
            }
            catch (Exception ex)
            {
                Log("[打开失败] " + ex.Message);
            }
        }

        private void BtnRefresh_Click(object sender, EventArgs e)
        {
            RefreshStatus();
            Log("状态已刷新。");
        }

        private void BtnExit_Click(object sender, EventArgs e)
        {
            Close();
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }
}
