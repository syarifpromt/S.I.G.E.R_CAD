using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace SigerCadAddin
{
    internal static class BackendProcessManager
    {
        public const string BaseUrl = "http://127.0.0.1:8765";
        private const int BackendPort = 8765;
        private const string StateUrl = BaseUrl + "/api/state";
        private const string ShutdownUrl = BaseUrl + "/api/shutdown";
        private static readonly object Gate = new object();
        private static readonly object LogGate = new object();
        private static readonly HttpClient HttpClient = new HttpClient { Timeout = TimeSpan.FromSeconds(8) };
        private static Process? _ownedProcess;
        private static IntPtr _jobHandle = IntPtr.Zero;
        private static Task? _startupTask;
        private static CancellationTokenSource? _startupCancellation;
        private static bool _reusedBackend;
        internal static string? LastStartupError { get; private set; }

        static BackendProcessManager()
        {
            AppDomain.CurrentDomain.ProcessExit += (_, _) => StopOwnedProcess();
            AppDomain.CurrentDomain.DomainUnload += (_, _) => StopOwnedProcess();
        }

        public static Task EnsureStartedAsync()
        {
            lock (Gate)
            {
                if (_startupTask != null && !_startupTask.IsCompleted)
                {
                    return _startupTask;
                }

                _startupCancellation = new CancellationTokenSource();
                CancellationToken token = _startupCancellation.Token;
                _startupTask = Task.Run(() => StartIfNeededAsync(token));
                return _startupTask;
            }
        }

        public static Task RestartOwnedBackendAsync()
        {
            StopOwnedProcess();
            return EnsureStartedAsync();
        }

        public static Task<bool> WaitUntilReadyAsync(TimeSpan timeout)
        {
            return WaitUntilReadyAsync(timeout, CancellationToken.None);
        }

        public static void StopOwnedProcess()
        {
            Process? process;
            IntPtr jobHandle;
            CancellationTokenSource? cancellation;
            lock (Gate)
            {
                cancellation = _startupCancellation;
                _startupCancellation = null;
                _startupTask = null;
                _reusedBackend = false;
                process = _ownedProcess;
                _ownedProcess = null;
                jobHandle = _jobHandle;
                _jobHandle = IntPtr.Zero;
            }

            if (cancellation != null)
            {
                cancellation.Cancel();
                cancellation.Dispose();
            }

            if (process == null && jobHandle == IntPtr.Zero)
            {
                return;
            }

            int pid = 0;
            try
            {
                if (process != null)
                {
                    try
                    {
                        pid = process.Id;
                    }
                    catch (InvalidOperationException)
                    {
                    }

                    bool stillRunning = false;
                    try
                    {
                        stillRunning = !process.HasExited;
                    }
                    catch (InvalidOperationException)
                    {
                    }

                    if (stillRunning)
                    {
                        TryGracefulHttpShutdownSync(TimeSpan.FromMilliseconds(900));
                        try
                        {
                            process.WaitForExit(1400);
                        }
                        catch (InvalidOperationException)
                        {
                        }
                    }
                }

                if (jobHandle != IntPtr.Zero)
                {
                    NativeMethods.TerminateJobObject(jobHandle, 0);
                }

                if (process != null)
                {
                    bool exitedAfterJob = false;
                    try
                    {
                        exitedAfterJob = process.HasExited;
                    }
                    catch (InvalidOperationException)
                    {
                        exitedAfterJob = true;
                    }

                    if (!exitedAfterJob)
                    {
                        if (pid > 0)
                        {
                            KillProcessTreeWithTaskkill(pid);
                        }

                        try
                        {
                            if (!process.HasExited)
                            {
                                process.Kill();
                            }
                            process.WaitForExit(1500);
                        }
                        catch (InvalidOperationException)
                        {
                        }
                        catch (Win32Exception ex)
                        {
                            Log("Could not force-stop the add-in-owned backend process: " + ex.Message);
                        }
                    }
                }

                Log("Add-in-owned backend process tree stopped.");
            }
            finally
            {
                if (jobHandle != IntPtr.Zero)
                {
                    NativeMethods.CloseHandle(jobHandle);
                }

                process?.Dispose();
            }
        }

        public static void Log(string message)
        {
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrWhiteSpace(localAppData))
            {
                localAppData = Path.GetTempPath();
            }

            string logPath = Path.Combine(localAppData, "SIGERCAD", "backend.log");
            try
            {
                lock (LogGate)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(logPath)!);
                    File.AppendAllText(
                        logPath,
                        DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + " " + message + Environment.NewLine);
                }
            }
            catch (IOException ex)
            {
                Trace.WriteLine("S.I.G.E.R. CAD log write failed: " + ex.Message);
            }
            catch (UnauthorizedAccessException ex)
            {
                Trace.WriteLine("S.I.G.E.R. CAD log write failed: " + ex.Message);
            }
        }

        private static async Task StartIfNeededAsync(CancellationToken cancellationToken)
        {
            try
            {
                LastStartupError = null;
                lock (Gate)
                {
                    if (_ownedProcess != null && !_ownedProcess.HasExited) return;
                }
                _reusedBackend = false;
                if (await TryReuseBackendAsync(cancellationToken).ConfigureAwait(false))
                {
                    _reusedBackend = true;
                    return;
                }
                await CleanupOrphanBackendOnStartupAsync(cancellationToken).ConfigureAwait(false);

                cancellationToken.ThrowIfCancellationRequested();
                SigerAddin.LogStage("Launching add-in-owned backend server process.");
                StartOwnedProcess(cancellationToken);
                Log("Add-in-owned backend started; waiting for /api/state.");
                SigerAddin.LogStage("Add-in-owned backend process started.");
            }
            catch (OperationCanceledException)
            {
                Log("Backend startup was canceled.");
                SigerAddin.LogStage("Backend startup was canceled.");
            }
            catch (Exception ex)
            {
                LastStartupError = ex.Message;
                Log("Backend startup failed: " + ex);
                SigerAddin.LogStage("Backend startup failed: " + ex);
            }
        }

        private static string RepositoryRoot()
        {
            string configured = Environment.GetEnvironmentVariable("SIGER_CAD_ROOT");
            if (!string.IsNullOrWhiteSpace(configured)) return Path.GetFullPath(configured);
            string directory = Path.GetDirectoryName(typeof(BackendProcessManager).Assembly.Location) ?? AppDomain.CurrentDomain.BaseDirectory;
            return Path.GetFullPath(Path.Combine(directory, "..", "..", "..", ".."));
        }

        private static string? ReadExpectedServerVersion()
        {
            try
            {
                string serverPath = Path.Combine(RepositoryRoot(), "ai-orchestrator", "server.py");
                if (!File.Exists(serverPath)) return null;
                string content = File.ReadAllText(serverPath);
                Match match = Regex.Match(content, @"APP_VERSION\s*=\s*""([^""]+)""");
                return match.Success ? match.Groups[1].Value.Trim() : null;
            }
            catch (Exception) { return null; }
        }

        private static async Task<bool> TryReuseBackendAsync(CancellationToken cancellationToken)
        {
            if (!IsLocalPortListening(BackendPort)) return false;
            try
            {
                using (var response = await HttpClient.GetAsync(StateUrl, cancellationToken).ConfigureAwait(false))
                {
                    if (!response.IsSuccessStatusCode) return false;
                    var data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(await response.Content.ReadAsStringAsync().ConfigureAwait(false));
                    bool sameRepo = data.TryGetValue("app_id", out var id) && string.Equals(id as string, "siger-cad", StringComparison.Ordinal)
                        && data.TryGetValue("repository_root", out var root)
                        && string.Equals(root as string, RepositoryRoot(), StringComparison.OrdinalIgnoreCase);
                    if (!sameRepo) return false;
                    string? expectedVersion = ReadExpectedServerVersion();
                    if (!string.IsNullOrWhiteSpace(expectedVersion)
                        && data.TryGetValue("app_version", out var actualVersion)
                        && !string.Equals(actualVersion as string, expectedVersion, StringComparison.Ordinal))
                    {
                        Log($"Existing backend version ({actualVersion}) differs from disk ({expectedVersion}); requesting graceful shutdown to reload.");
                        await RequestGracefulShutdownAsync(TimeSpan.FromSeconds(2), cancellationToken).ConfigureAwait(false);
                        await WaitUntilPortFreeAsync(TimeSpan.FromSeconds(5), cancellationToken).ConfigureAwait(false);
                        return false;
                    }
                    return true;
                }
            }
            catch (Exception) { return false; }
        }

        private static async Task CleanupOrphanBackendOnStartupAsync(CancellationToken cancellationToken)
        {
            if (await IsBackendOrPortOccupiedAsync(cancellationToken).ConfigureAwait(false))
            {
                throw new InvalidOperationException("Port 8765 sedang digunakan. Tutup backend SIGER CAD sebelumnya atau ubah port aplikasi lain; proses yang tidak dimiliki add-in tidak akan dihentikan.");
            }
        }

        private static async Task<bool> IsBackendOrPortOccupiedAsync(CancellationToken cancellationToken)
        {
            if (IsLocalPortListening(BackendPort))
            {
                return true;
            }

            try
            {
                using (var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken))
                {
                    cts.CancelAfter(TimeSpan.FromMilliseconds(600));
                    using (HttpResponseMessage response = await HttpClient.GetAsync(StateUrl, cts.Token).ConfigureAwait(false))
                    {
                        return response.IsSuccessStatusCode;
                    }
                }
            }
            catch (Exception)
            {
                return false;
            }
        }

        private static bool IsLocalPortListening(int port)
        {
            try
            {
                using (var client = new TcpClient())
                {
                    IAsyncResult ar = client.BeginConnect("127.0.0.1", port, null, null);
                    bool connected = ar.AsyncWaitHandle.WaitOne(TimeSpan.FromMilliseconds(200));
                    if (connected)
                    {
                        client.EndConnect(ar);
                        return true;
                    }
                    return false;
                }
            }
            catch (SocketException)
            {
                return false;
            }
            catch (ObjectDisposedException)
            {
                return false;
            }
        }

        private static async Task<bool> WaitUntilPortFreeAsync(TimeSpan timeout, CancellationToken cancellationToken)
        {
            var stopwatch = Stopwatch.StartNew();
            while (stopwatch.Elapsed < timeout && !cancellationToken.IsCancellationRequested)
            {
                if (!IsLocalPortListening(BackendPort))
                {
                    return true;
                }

                try
                {
                    await Task.Delay(150, cancellationToken).ConfigureAwait(false);
                }
                catch (OperationCanceledException)
                {
                    return false;
                }
            }

            return !IsLocalPortListening(BackendPort);
        }

        private static void TryGracefulHttpShutdownSync(TimeSpan timeout)
        {
            try
            {
                Task.Run(() => RequestGracefulShutdownAsync(timeout, CancellationToken.None))
                    .Wait(timeout + TimeSpan.FromMilliseconds(300));
            }
            catch (Exception)
            {
            }
        }

        private static async Task<bool> RequestGracefulShutdownAsync(TimeSpan timeout, CancellationToken cancellationToken)
        {
            try
            {
                using (var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken))
                {
                    cts.CancelAfter(timeout);
                    using (var content = new StringContent(string.Empty))
                    using (HttpResponseMessage response = await HttpClient.PostAsync(ShutdownUrl, content, cts.Token).ConfigureAwait(false))
                    {
                        return response.IsSuccessStatusCode;
                    }
                }
            }
            catch (Exception)
            {
                return false;
            }
        }

        private static void KillProcessTreeWithTaskkill(int pid)
        {
            if (pid <= 0)
            {
                return;
            }

            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = "taskkill",
                    Arguments = $"/PID {pid} /T /F",
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true
                };
                using (Process? killer = Process.Start(startInfo))
                {
                    killer?.WaitForExit(2500);
                }
            }
            catch (Exception ex)
            {
                Log($"taskkill /PID {pid} /T /F failed: {ex.Message}");
            }
        }

        private static void StartOwnedProcess(CancellationToken cancellationToken)
        {
            string outputDirectory = Path.GetDirectoryName(typeof(BackendProcessManager).Assembly.Location)
                ?? AppDomain.CurrentDomain.BaseDirectory;
            string repositoryRoot = RepositoryRoot();
            string backendDirectory = Path.Combine(repositoryRoot, "ai-orchestrator");
            string pythonPath = Path.Combine(backendDirectory, ".venv", "Scripts", "python.exe");
            string serverPath = Path.Combine(backendDirectory, "server.py");

            if (!File.Exists(pythonPath))
            {
                throw new FileNotFoundException("The ai-orchestrator virtual-environment Python was not found.", pythonPath);
            }
            if (!File.Exists(serverPath))
            {
                throw new FileNotFoundException("The FastAPI server script was not found.", serverPath);
            }

            cancellationToken.ThrowIfCancellationRequested();
            lock (Gate)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (_ownedProcess != null)
                {
                    if (!_ownedProcess.HasExited)
                    {
                        return;
                    }

                    _ownedProcess.Dispose();
                    _ownedProcess = null;
                }

                if (_jobHandle != IntPtr.Zero)
                {
                    NativeMethods.CloseHandle(_jobHandle);
                    _jobHandle = IntPtr.Zero;
                }

                IntPtr jobHandle = NativeMethods.CreateKillOnJobCloseJob();

                var startInfo = new ProcessStartInfo
                {
                    FileName = pythonPath,
                    Arguments = "-u server.py",
                    WorkingDirectory = backendDirectory,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true
                };
                var process = new Process { StartInfo = startInfo, EnableRaisingEvents = true };
                process.OutputDataReceived += (_, args) =>
                {
                    if (args.Data != null)
                    {
                        Log("[stdout] " + args.Data);
                    }
                };
                process.ErrorDataReceived += (_, args) =>
                {
                    if (args.Data != null)
                    {
                        Log("[stderr] " + args.Data);
                    }
                };
                process.Exited += (_, _) => Log("Add-in-owned backend process exited.");

                if (!process.Start())
                {
                    if (jobHandle != IntPtr.Zero)
                    {
                        NativeMethods.CloseHandle(jobHandle);
                    }
                    process.Dispose();
                    throw new InvalidOperationException("Python server process did not start.");
                }

                if (jobHandle != IntPtr.Zero)
                {
                    if (NativeMethods.AssignProcessToJobObject(jobHandle, process.Handle))
                    {
                        _jobHandle = jobHandle;
                        Log("Bound backend process to Windows Job Object (KILL_ON_JOB_CLOSE).");
                    }
                    else
                    {
                        int win32Err = Marshal.GetLastWin32Error();
                        Log("AssignProcessToJobObject failed with Win32 error " + win32Err + "; relying on explicit tree termination.");
                        NativeMethods.CloseHandle(jobHandle);
                    }
                }

                _ownedProcess = process;
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                Log("Started backend: " + pythonPath + " -u server.py (PID " + process.Id + ")");
            }
        }

        private static async Task<bool> WaitUntilReadyAsync(TimeSpan timeout, CancellationToken cancellationToken)
        {
            var stopwatch = Stopwatch.StartNew();
            while (stopwatch.Elapsed < timeout && !cancellationToken.IsCancellationRequested)
            {
                if (LastStartupError != null) return false;
                if (_reusedBackend) return await TryReuseBackendAsync(cancellationToken).ConfigureAwait(false);
                lock (Gate)
                {
                    if (_ownedProcess != null && _ownedProcess.HasExited)
                    {
                        LastStartupError = "Backend berhenti saat startup. Periksa log SIGER CAD; riwayat yang rusak tidak akan ditimpa otomatis.";
                        return false;
                    }
                }
                try
                {
                    using (HttpResponseMessage response = await HttpClient.GetAsync(StateUrl, cancellationToken).ConfigureAwait(false))
                    {
                        if (response.IsSuccessStatusCode)
                        {
                            return true;
                        }
                    }
                }
                catch (HttpRequestException)
                {
                }
                catch (TaskCanceledException)
                {
                    if (cancellationToken.IsCancellationRequested)
                    {
                        return false;
                    }
                }

                TimeSpan remaining = timeout - stopwatch.Elapsed;
                if (remaining > TimeSpan.Zero)
                {
                    TimeSpan pause = remaining < TimeSpan.FromMilliseconds(500)
                        ? remaining
                        : TimeSpan.FromMilliseconds(500);
                    try
                    {
                        await Task.Delay(pause, cancellationToken).ConfigureAwait(false);
                    }
                    catch (OperationCanceledException)
                    {
                        return false;
                    }
                }
            }

            return false;
        }

        private static class NativeMethods
        {
            private const int JobObjectExtendedLimitInformation = 9;
            private const uint JobObjectLimitKillOnJobClose = 0x00002000;

            [StructLayout(LayoutKind.Sequential)]
            private struct IO_COUNTERS
            {
                public ulong ReadOperationCount;
                public ulong WriteOperationCount;
                public ulong OtherOperationCount;
                public ulong ReadTransferCount;
                public ulong WriteTransferCount;
                public ulong OtherTransferCount;
            }

            [StructLayout(LayoutKind.Sequential)]
            private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
            {
                public long PerProcessUserTimeLimit;
                public long PerJobUserTimeLimit;
                public uint LimitFlags;
                public UIntPtr MinimumWorkingSetSize;
                public UIntPtr MaximumWorkingSetSize;
                public uint ActiveProcessLimit;
                public UIntPtr Affinity;
                public uint PriorityClass;
                public uint SchedulingClass;
            }

            [StructLayout(LayoutKind.Sequential)]
            private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            {
                public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
                public IO_COUNTERS IoInfo;
                public UIntPtr ProcessMemoryLimit;
                public UIntPtr JobMemoryLimit;
                public UIntPtr PeakProcessMemoryUsed;
                public UIntPtr PeakJobMemoryUsed;
            }

            [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
            private static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string? lpName);

            [DllImport("kernel32.dll", SetLastError = true)]
            [return: MarshalAs(UnmanagedType.Bool)]
            private static extern bool SetInformationJobObject(
                IntPtr hJob,
                int jobObjectInfoClass,
                ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION lpJobObjectInfo,
                uint cbJobObjectInfoLength);

            [DllImport("kernel32.dll", SetLastError = true)]
            [return: MarshalAs(UnmanagedType.Bool)]
            public static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

            [DllImport("kernel32.dll", SetLastError = true)]
            [return: MarshalAs(UnmanagedType.Bool)]
            public static extern bool TerminateJobObject(IntPtr hJob, uint uExitCode);

            [DllImport("kernel32.dll", SetLastError = true)]
            [return: MarshalAs(UnmanagedType.Bool)]
            public static extern bool CloseHandle(IntPtr hObject);

            public static IntPtr CreateKillOnJobCloseJob()
            {
                IntPtr jobHandle = CreateJobObject(IntPtr.Zero, null);
                if (jobHandle == IntPtr.Zero)
                {
                    Log("CreateJobObject failed with Win32 error " + Marshal.GetLastWin32Error());
                    return IntPtr.Zero;
                }

                var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION
                {
                    BasicLimitInformation = new JOBOBJECT_BASIC_LIMIT_INFORMATION
                    {
                        LimitFlags = JobObjectLimitKillOnJobClose
                    }
                };

                uint length = (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
                if (!SetInformationJobObject(jobHandle, JobObjectExtendedLimitInformation, ref info, length))
                {
                    Log("SetInformationJobObject failed with Win32 error " + Marshal.GetLastWin32Error());
                    CloseHandle(jobHandle);
                    return IntPtr.Zero;
                }

                return jobHandle;
            }
        }
    }
}
