using System;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace SigerCadAddin
{
    [ComVisible(true)]
    [Guid("5E4F6F01-1954-4C39-934B-9D8F3DCAC151")]
    [ProgId(ProgId)]
    [ClassInterface(ClassInterfaceType.AutoDispatch)]
    public sealed class SigerTaskPaneControl : UserControl
    {
        public const string ProgId = "SigerCad.TaskPaneControl";
        private WebView2? _webView;
        private Panel? _statusPanel;
        private Label? _statusLabel;
        private Button? _retryButton;
        private bool _webViewInitialized;
        private int _initializationId;

        public SigerTaskPaneControl()
        {
            try
            {
                SigerAddin.LogStage("Task Pane control constructor started.");
                AddAddinDirectoryToNativeSearchPath();

                Dock = DockStyle.Fill;
                BackColor = Color.FromArgb(18, 18, 18);

                _webView = new WebView2
                {
                    Dock = DockStyle.Fill,
                    Visible = false
                };

                _statusPanel = new Panel
                {
                    Dock = DockStyle.Fill,
                    BackColor = Color.FromArgb(18, 18, 18),
                    Padding = new Padding(18)
                };
                _statusLabel = new Label
                {
                    Dock = DockStyle.Top,
                    Height = 96,
                    Text = "Memulai S.I.G.E.R. CAD Engine...",
                    TextAlign = ContentAlignment.MiddleCenter,
                    ForeColor = Color.Gainsboro,
                    BackColor = Color.FromArgb(18, 18, 18),
                    Font = new Font("Segoe UI", 10f, FontStyle.Regular)
                };
                _retryButton = new Button
                {
                    Dock = DockStyle.Top,
                    Height = 36,
                    Text = "Muat Ulang / Restart Engine",
                    ForeColor = Color.Gainsboro,
                    BackColor = Color.FromArgb(42, 42, 42),
                    FlatStyle = FlatStyle.Flat,
                    Visible = false
                };
                _retryButton.FlatAppearance.BorderColor = Color.FromArgb(90, 90, 90);
                _retryButton.Click += async (_, _) => await InitializeAndNavigateAsync(true);

                _statusPanel.Controls.Add(_retryButton);
                _statusPanel.Controls.Add(_statusLabel);
                Controls.Add(_webView);
                Controls.Add(_statusPanel);
                _statusPanel.BringToFront();

                Load += async (_, _) => await InitializeAndNavigateAsync(false);
                SigerAddin.LogStage("Task Pane control constructor completed.");
            }
            catch (Exception ex)
            {
                SigerAddin.LogStage("Task Pane control constructor failed; showing fallback UI: " + ex);
                try
                {
                    Controls.Clear();
                    BackColor = Color.FromArgb(18, 18, 18);
                    Controls.Add(new Label
                    {
                        Dock = DockStyle.Fill,
                        Text = "Task Pane gagal diinisialisasi.\r\n" + ex.Message,
                        TextAlign = ContentAlignment.MiddleCenter,
                        ForeColor = Color.Gainsboro,
                        BackColor = Color.FromArgb(18, 18, 18),
                        Padding = new Padding(18)
                    });
                }
                catch (Exception fallbackException)
                {
                    SigerAddin.LogStage("Task Pane fallback UI could not be created: " + fallbackException);
                }
            }
        }

        private async Task InitializeAndNavigateAsync(bool restartBackend)
        {
            WebView2? webView = _webView;
            Panel? statusPanel = _statusPanel;
            Label? statusLabel = _statusLabel;
            Button? retryButton = _retryButton;
            if (webView == null || statusPanel == null || statusLabel == null || retryButton == null)
            {
                SigerAddin.LogStage("WebView2 initialization skipped because the Task Pane controls are incomplete.");
                return;
            }

            int initializationId = Interlocked.Increment(ref _initializationId);
            retryButton.Enabled = true;
            retryButton.Visible = true;
            statusLabel.Text = "Memulai S.I.G.E.R. CAD Engine...";
            statusPanel.Visible = true;
            statusPanel.BringToFront();

            try
            {
                SigerAddin.LogStage(restartBackend
                    ? "WebView2 initialization requested with backend restart."
                    : "WebView2 initialization started.");
                if (restartBackend)
                {
                    await BackendProcessManager.RestartOwnedBackendAsync();
                }
                else
                {
                    await BackendProcessManager.EnsureStartedAsync();
                }

                if (initializationId != _initializationId)
                {
                    return;
                }

                statusLabel.Text = "Menunggu S.I.G.E.R. CAD Engine...";
                if (!await BackendProcessManager.WaitUntilReadyAsync(TimeSpan.FromSeconds(90)))
                {
                    throw new InvalidOperationException(BackendProcessManager.LastStartupError ?? "Backend belum merespons /api/state.");
                }

                if (initializationId != _initializationId)
                {
                    return;
                }

                retryButton.Enabled = false;
                if (!_webViewInitialized)
                {
                    SigerAddin.LogStage("Creating WebView2 environment with an explicit user data folder.");
                    string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                    if (string.IsNullOrWhiteSpace(localAppData))
                    {
                        localAppData = Path.GetTempPath();
                    }
                    string userDataFolder = Path.Combine(localAppData, "SIGERCAD", "WebView2");
                    Directory.CreateDirectory(userDataFolder);
                    CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(null, userDataFolder);
                    SigerAddin.LogStage("WebView2 environment created; initializing CoreWebView2.");
                    await webView.EnsureCoreWebView2Async(environment);
                    webView.CoreWebView2.Settings.IsStatusBarEnabled = false;
                    webView.CoreWebView2.Settings.IsZoomControlEnabled = false;
                    webView.CoreWebView2.Settings.AreBrowserAcceleratorKeysEnabled = false;
                    _webViewInitialized = true;
                    SigerAddin.LogStage("CoreWebView2 initialization completed.");
                }

                SigerAddin.LogStage("Navigating WebView2 to " + BackendProcessManager.BaseUrl + ".");
                webView.CoreWebView2.Navigate(BackendProcessManager.BaseUrl);
                webView.Visible = true;
                webView.BringToFront();
                statusPanel.Visible = false;
                SigerAddin.LogStage("WebView2 navigation started.");
            }
            catch (Exception ex)
            {
                if (initializationId != _initializationId)
                {
                    return;
                }

                SigerAddin.LogStage("WebView2 initialization failed: " + ex);
                BackendProcessManager.Log("Task Pane initialization failed: " + ex);
                statusLabel.Text = "Engine belum siap atau WebView2 gagal dimulai.\r\n" + ex.Message;
                retryButton.Text = "Muat Ulang / Restart Engine";
                retryButton.Enabled = true;
                retryButton.Visible = true;
                statusPanel.Visible = true;
                statusPanel.BringToFront();
            }
        }

        private static void AddAddinDirectoryToNativeSearchPath()
        {
            string addinDirectory = Path.GetDirectoryName(typeof(SigerTaskPaneControl).Assembly.Location)
                ?? AppDomain.CurrentDomain.BaseDirectory;
            string currentPath = Environment.GetEnvironmentVariable("PATH", EnvironmentVariableTarget.Process) ?? string.Empty;
            bool alreadyIncluded = currentPath
                .Split(Path.PathSeparator)
                .Any(path => string.Equals(path.Trim(), addinDirectory, StringComparison.OrdinalIgnoreCase));

            if (!alreadyIncluded)
            {
                Environment.SetEnvironmentVariable(
                    "PATH",
                    addinDirectory + Path.PathSeparator + currentPath,
                    EnvironmentVariableTarget.Process);
            }
        }
    }
}
