using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// Built as MGA.exe; the original .NET apphost remains beside it as MGA.gui.exe.
internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        bool prepareOnly = args.Length == 1 && args[0] == "--prepare-only";
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string logPath = Path.Combine(root, "logs", "startup-" + DateTime.Now.ToString("yyyyMMdd") + ".log");
        try
        {
            string script = Path.Combine(root, "start_mga.ps1");
            if (!File.Exists(script)) throw new FileNotFoundException("MGA startup script is missing.", script);
            var info = new ProcessStartInfo
            {
                FileName = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"WindowsPowerShell\v1.0\powershell.exe"),
                Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"" + script + "\" " + (prepareOnly ? "-CheckOnly" : "-WaitForExit"),
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            info.EnvironmentVariables["MGA_LAUNCH_ARGUMENTS_JSON"] = new JavaScriptSerializer().Serialize(prepareOnly ? new string[0] : args);
            using (var process = Process.Start(info))
            {
                if (process == null) throw new InvalidOperationException("Could not start the MGA launcher.");
                var output = process.StandardOutput.ReadToEndAsync();
                var error = process.StandardError.ReadToEndAsync();
                process.WaitForExit();
                Directory.CreateDirectory(Path.GetDirectoryName(logPath));
                File.AppendAllText(logPath, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "\r\n" + output.Result + error.Result, Encoding.UTF8);
                if (process.ExitCode != 0 && !prepareOnly)
                    MessageBox.Show("MuMu instance 0 could not be prepared. MGA was not started.\r\n\r\n" + output.Result + error.Result,
                        "MGA startup blocked", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(logPath));
            File.AppendAllText(logPath, "MGA_TASK_FAILED " + error + "\r\n", Encoding.UTF8);
            if (!prepareOnly) MessageBox.Show(error.Message, "MGA startup blocked", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
