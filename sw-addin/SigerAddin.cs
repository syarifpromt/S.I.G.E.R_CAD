using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swpublished;

namespace SigerCadAddin
{
    [ComVisible(true)]
    [Guid("1A30A338-245A-4C6B-81A3-5EEAB68D5023")]
    [ProgId("SigerCad.Addin")]
    [ClassInterface(ClassInterfaceType.AutoDual)]
    public sealed class SigerAddin : ISwAddin, IDisposable
    {
        private const string AddinTitle = "S.I.G.E.R. CAD";
        private const string AddinDescription = "AI CAD Orchestrator Task Pane";
        private static readonly object AddinLogGate = new object();
        private ISldWorks? _swApp;
        private TaskpaneView? _taskPaneView;
        private SigerTaskPaneControl? _taskPaneControl;
        private int _disposed;

        static SigerAddin()
        {
            AppDomain.CurrentDomain.AssemblyResolve += ResolveWebView2Assembly;
            AppDomain.CurrentDomain.ProcessExit += (_, _) => BackendProcessManager.StopOwnedProcess();
            AppDomain.CurrentDomain.DomainUnload += (_, _) => BackendProcessManager.StopOwnedProcess();
        }

        public bool ConnectToSW(object ThisSW, int Cookie)
        {
            Interlocked.Exchange(ref _disposed, 0);
            try
            {
                LogStage("ConnectToSW started.");
                _swApp = (ISldWorks)ThisSW;
                try
                {
                    LogStage("SetAddinCallbackInfo2 started.");
                    _swApp.SetAddinCallbackInfo2(0, this, Cookie);
                    LogStage("SetAddinCallbackInfo2 succeeded.");
                }
                catch (Exception ex)
                {
                    LogStage("SetAddinCallbackInfo2 failed; continuing because this add-in uses a Task Pane only: " + ex);
                }

                string[] iconPaths = GetIconPaths();
                try
                {
                    LogStage("CreateTaskpaneView3 started with six PNG icons.");
                    _taskPaneView = _swApp.CreateTaskpaneView3(iconPaths, AddinTitle);
                    LogStage(_taskPaneView == null
                        ? "CreateTaskpaneView3 returned null."
                        : "CreateTaskpaneView3 succeeded.");
                }
                catch (Exception ex)
                {
                    LogStage("CreateTaskpaneView3 failed: " + ex);
                }

                if (_taskPaneView == null)
                {
                    string bitmapPath = GetBitmapIconPath();
                    try
                    {
                        LogStage("CreateTaskpaneView2 started with BMP icon: " + bitmapPath);
                        _taskPaneView = _swApp.CreateTaskpaneView2(bitmapPath, AddinTitle);
                        LogStage(_taskPaneView == null
                            ? "CreateTaskpaneView2 with BMP returned null."
                            : "CreateTaskpaneView2 with BMP succeeded.");
                    }
                    catch (Exception ex)
                    {
                        LogStage("CreateTaskpaneView2 with BMP failed: " + ex);
                    }
                }

                if (_taskPaneView == null)
                {
                    try
                    {
                        LogStage("CreateTaskpaneView2 started without an icon.");
                        _taskPaneView = _swApp.CreateTaskpaneView2(string.Empty, AddinTitle);
                        LogStage(_taskPaneView == null
                            ? "CreateTaskpaneView2 without an icon returned null."
                            : "CreateTaskpaneView2 without an icon succeeded.");
                    }
                    catch (Exception ex)
                    {
                        LogStage("CreateTaskpaneView2 without an icon failed: " + ex);
                    }
                }

                if (_taskPaneView == null)
                {
                    LogStage("SOLIDWORKS did not create a Task Pane view.");
                    return false;
                }

                _taskPaneControl = new SigerTaskPaneControl();
                try
                {
                    LogStage("CreateControl started for the Task Pane control.");
                    _taskPaneControl.CreateControl();
                    long handle = _taskPaneControl.Handle.ToInt64();
                    LogStage("DisplayWindowFromHandlex64 started for handle " + handle + ".");
                    if (!_taskPaneView.DisplayWindowFromHandlex64(handle))
                    {
                        throw new InvalidOperationException("DisplayWindowFromHandlex64 returned false.");
                    }
                    LogStage("DisplayWindowFromHandlex64 succeeded.");
                }
                catch (Exception ex)
                {
                    LogStage("Direct Task Pane hosting failed; trying AddControl fallback: " + ex);
                    try
                    {
                        _taskPaneControl.Dispose();
                    }
                    catch (Exception disposeException)
                    {
                        LogStage("Direct Task Pane control disposal failed: " + disposeException);
                    }
                    _taskPaneControl = null;
                    _taskPaneView.AddControl(SigerTaskPaneControl.ProgId, string.Empty);
                    LogStage("AddControl fallback succeeded.");
                }

                LogStage("Backend startup requested.");
                _ = BackendProcessManager.EnsureStartedAsync();
                LogStage("Backend startup task scheduled.");
                return true;
            }
            catch (Exception ex)
            {
                LogStage("Add-in connection failed: " + ex);
                try
                {
                    DeleteTaskPaneView();
                }
                catch (Exception cleanupException)
                {
                    LogStage("Task Pane cleanup after connection failure failed: " + cleanupException);
                }
                _swApp = null;
                return false;
            }
        }

        public bool DisconnectFromSW()
        {
            try
            {
                Dispose();
                LogStage("DisconnectFromSW completed.");
                return true;
            }
            catch (Exception ex)
            {
                LogStage("DisconnectFromSW error: " + ex);
                BackendProcessManager.StopOwnedProcess();
                return true;
            }
        }

        public void Dispose()
        {
            if (Interlocked.Exchange(ref _disposed, 1) != 0)
            {
                BackendProcessManager.StopOwnedProcess();
                return;
            }

            try
            {
                DeleteTaskPaneView();
                _swApp = null;
            }
            finally
            {
                BackendProcessManager.StopOwnedProcess();
                GC.SuppressFinalize(this);
            }
        }

        ~SigerAddin()
        {
            BackendProcessManager.StopOwnedProcess();
        }

        [ComRegisterFunction]
        public static void RegisterFunction(Type type)
        {
            string guid = type.GUID.ToString("B");
            string addinsPath = @"SOFTWARE\SolidWorks\Addins\" + guid;
            string startupPath = @"Software\SolidWorks\AddInsStartup\" + guid;

            using (RegistryKey? key = Registry.LocalMachine.CreateSubKey(addinsPath))
            {
                if (key == null)
                {
                    throw new InvalidOperationException("Could not create the SOLIDWORKS add-in registry key.");
                }

                key.SetValue(string.Empty, 1, RegistryValueKind.DWord);
                key.SetValue("Title", AddinTitle, RegistryValueKind.String);
                key.SetValue("Description", AddinDescription, RegistryValueKind.String);
            }

            using (RegistryKey? key = Registry.CurrentUser.CreateSubKey(startupPath))
            {
                if (key == null)
                {
                    throw new InvalidOperationException("Could not create the SOLIDWORKS startup registry key.");
                }

                key.SetValue(string.Empty, 1, RegistryValueKind.DWord);
            }
        }

        [ComUnregisterFunction]
        public static void UnregisterFunction(Type type)
        {
            string guid = type.GUID.ToString("B");
            Registry.LocalMachine.DeleteSubKeyTree(@"SOFTWARE\SolidWorks\Addins\" + guid, false);
            Registry.CurrentUser.DeleteSubKeyTree(@"Software\SolidWorks\AddInsStartup\" + guid, false);
        }

        private static string[] GetIconPaths()
        {
            string assets = Path.Combine(
                Path.GetDirectoryName(typeof(SigerAddin).Assembly.Location) ?? AppDomain.CurrentDomain.BaseDirectory,
                "Assets");

            return new[]
            {
                Path.Combine(assets, "icon_20.png"),
                Path.Combine(assets, "icon_32.png"),
                Path.Combine(assets, "icon_40.png"),
                Path.Combine(assets, "icon_64.png"),
                Path.Combine(assets, "icon_96.png"),
                Path.Combine(assets, "icon_128.png")
            };
        }

        private static string GetBitmapIconPath()
        {
            string assets = Path.Combine(
                Path.GetDirectoryName(typeof(SigerAddin).Assembly.Location) ?? AppDomain.CurrentDomain.BaseDirectory,
                "Assets");
            return Path.Combine(assets, "icon_32.bmp");
        }

        internal static void LogStage(string message)
        {
            string localAppData = System.Environment.GetFolderPath(System.Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrWhiteSpace(localAppData))
            {
                localAppData = Path.GetTempPath();
            }

            string logPath = Path.Combine(localAppData, "SIGERCAD", "addin.log");
            try
            {
                lock (AddinLogGate)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(logPath)!);
                    File.AppendAllText(
                        logPath,
                        DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + " " + message + System.Environment.NewLine);
                }
            }
            catch (IOException ex)
            {
                Trace.WriteLine("S.I.G.E.R. CAD add-in log write failed: " + ex.Message);
            }
            catch (UnauthorizedAccessException ex)
            {
                Trace.WriteLine("S.I.G.E.R. CAD add-in log write failed: " + ex.Message);
            }
        }

        private static Assembly? ResolveWebView2Assembly(object? sender, ResolveEventArgs args)
        {
            string assemblyName;
            try
            {
                assemblyName = new AssemblyName(args.Name).Name ?? string.Empty;
            }
            catch (Exception ex)
            {
                LogStage("Could not parse an assembly resolution request: " + ex);
                return null;
            }

            if (!string.Equals(assemblyName, "Microsoft.Web.WebView2.WinForms", StringComparison.OrdinalIgnoreCase)
                && !string.Equals(assemblyName, "Microsoft.Web.WebView2.Core", StringComparison.OrdinalIgnoreCase))
            {
                return null;
            }

            string addinDirectory = Path.GetDirectoryName(typeof(SigerAddin).Assembly.Location)
                ?? AppDomain.CurrentDomain.BaseDirectory;
            string assemblyPath = Path.Combine(addinDirectory, assemblyName + ".dll");
            if (!File.Exists(assemblyPath))
            {
                LogStage("WebView2 assembly was not found beside the add-in: " + assemblyPath);
                return null;
            }

            try
            {
                LogStage("Resolving WebView2 assembly from: " + assemblyPath);
                return Assembly.LoadFrom(assemblyPath);
            }
            catch (Exception ex)
            {
                LogStage("Failed to load WebView2 assembly " + assemblyPath + ": " + ex);
                return null;
            }
        }

        private void DeleteTaskPaneView()
        {
            if (_taskPaneView != null)
            {
                try
                {
                    _taskPaneView.DeleteView();
                    LogStage("Task Pane view deleted.");
                }
                catch (Exception ex)
                {
                    LogStage("Task Pane view deletion failed: " + ex);
                }
                finally
                {
                    _taskPaneView = null;
                }
            }

            if (_taskPaneControl != null)
            {
                try
                {
                    _taskPaneControl.Dispose();
                    LogStage("Task Pane control disposed.");
                }
                catch (Exception ex)
                {
                    LogStage("Task Pane control disposal failed: " + ex);
                }
                finally
                {
                    _taskPaneControl = null;
                }
            }
        }
    }
}
