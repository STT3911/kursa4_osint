using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Windows.Forms;

sealed class Launcher : Form
{
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    readonly Label status = new Label();
    readonly Button open = new Button();
    readonly Timer timer = new Timer();
    readonly Stopwatch clock = new Stopwatch();
    Process server;
    string url;

    static Process Python(string args)
    {
        var info = new ProcessStartInfo(Path.Combine(Root, @"runtime\python.exe"), "-B -E -s -X utf8 " + args);
        info.WorkingDirectory = Path.Combine(Root, "app");
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.WindowStyle = ProcessWindowStyle.Hidden;
        info.EnvironmentVariables["STREAMLIT_SERVER_HEADLESS"] = "true";
        return Process.Start(info);
    }

    static Process StartServer(out string url)
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        int port;
        listener.Start();
        try { port = ((IPEndPoint)listener.LocalEndpoint).Port; }
        finally { listener.Stop(); }
        url = "http://127.0.0.1:" + port;
        return Python("-m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port "
                      + port + " --server.headless true --server.fileWatcherType none"
                      + " --browser.gatherUsageStats false --server.baseUrlPath / -- --demo");
    }

    static bool Ready(string url)
    {
        var request = (HttpWebRequest)WebRequest.Create(url + "/_stcore/health");
        request.Proxy = null;
        request.AllowAutoRedirect = false;
        request.Timeout = 400;
        request.ReadWriteTimeout = 400;
        try
        {
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream()))
                return response.StatusCode == HttpStatusCode.OK && reader.ReadToEnd().Trim() == "ok";
        }
        catch (WebException e)
        {
            if (e.Response != null) e.Response.Close();
            return false;
        }
    }

    static void Stop(Process child)
    {
        if (child == null) return;
        try
        {
            if (!child.HasExited) child.Kill();
            child.WaitForExit(5000);
        }
        catch (InvalidOperationException) { }
        finally { child.Dispose(); }
    }

    static int Check()
    {
        Process child = Python("scripts/check_demo.py");
        try
        {
            if (!child.WaitForExit(60000)) return 2;
            if (child.ExitCode != 0) return 3;
        }
        finally { Stop(child); }
        string address;
        child = StartServer(out address);
        try
        {
            for (int i = 0; i < 80; i++)
            {
                if (child.WaitForExit(200)) return 4;
                if (Ready(address) && !child.HasExited) return 0;
            }
            return 5;
        }
        finally { Stop(child); }
    }

    void Browse()
    {
        try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) { status.Text = "Откройте в браузере " + url; }
    }

    void Poll(object sender, EventArgs e)
    {
        if (server.HasExited || (!open.Enabled && clock.Elapsed.TotalSeconds > 60))
        {
            timer.Stop();
            open.Enabled = false;
            status.Text = "Сервер недоступен. Проверьте распаковку архива.";
        }
        else if (!open.Enabled && Ready(url))
        {
            status.Text = "Запущено на " + url;
            open.Enabled = true;
            timer.Interval = 2000;
            Browse();
        }
    }

    Launcher()
    {
        Text = "OSINT  /  Демонстрация";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(480, 210);
        BackColor = Color.FromArgb(12, 20, 30);
        ForeColor = Color.FromArgb(237, 243, 250);
        Font = new Font("Segoe UI", 10);
        var mint = Color.FromArgb(83, 213, 189);
        var title = new Label { Text = "Сопоставление профилей", Font = new Font(Font, FontStyle.Bold),
                                ForeColor = mint, AutoSize = true, Location = new Point(24, 21) };
        status.Text = "Запускается локальный сервер…";
        status.SetBounds(24, 58, 436, 40);
        var note = new Label { Text = "При закрытии окна демонстрация остановится.", AutoSize = true,
                               ForeColor = Color.LightSteelBlue, Location = new Point(24, 100) };
        open.Text = "Открыть в браузере";
        open.Enabled = false;
        open.BackColor = mint;
        open.ForeColor = BackColor;
        open.FlatStyle = FlatStyle.Flat;
        open.SetBounds(24, 145, 202, 40);
        open.Click += delegate { Browse(); };
        var close = new Button { Text = "Завершить", FlatStyle = FlatStyle.Flat };
        close.SetBounds(316, 145, 140, 40);
        close.Click += delegate { Close(); };
        Controls.AddRange(new Control[] {title, status, note, open, close});
        timer.Interval = 350;
        timer.Tick += Poll;
        Shown += delegate {
            try
            {
                server = StartServer(out url);
                clock.Start();
                timer.Start();
            }
            catch (Exception) { status.Text = "Не удалось запустить сервер. Распакуйте архив целиком."; }
        };
        FormClosed += delegate { timer.Dispose(); Stop(server); };
    }

    [STAThread]
    static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--check")
        {
            try { return Check(); }
            catch (Exception) { return 1; }
        }
        Application.EnableVisualStyles();
        Application.Run(new Launcher());
        return 0;
    }
}
