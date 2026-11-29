using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

[assembly: AssemblyTitle("Upscale Bridge")]
[assembly: AssemblyProduct("Upscale Bridge")]
[assembly: AssemblyCompany("Kristijan1001")]
[assembly: AssemblyDescription("Windows launcher for the Upscale Bridge PC engine")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class WindowsLauncher
{
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string value);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBox(IntPtr owner, string text, string title, uint flags);
    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(uint processId);

    private static string Quote(string value)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in value)
        {
            if (character == '\\') { slashes++; continue; }
            if (character == '"') result.Append('\\', slashes * 2 + 1);
            else result.Append('\\', slashes);
            result.Append(character);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            SetCurrentProcessExplicitAppUserModelID("Kristijan1001.UpscaleBridge");
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string entry = Path.Combine(root, "desktop.py");
            // Prefer the Python 3.13 bundled in the app's own "python" folder, then a user install.
            string python = Path.Combine(root, "python", "pythonw.exe");
            if (!File.Exists(python))
                python = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "Programs", "Python", "Python313", "pythonw.exe");
            if (!File.Exists(python))
            {
                foreach (string directory in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
                {
                    string candidate = Path.Combine(directory.Trim().Trim('"'), "pythonw.exe");
                    if (File.Exists(candidate)) { python = candidate; break; }
                }
            }
            if (!File.Exists(entry) || !File.Exists(python))
                throw new FileNotFoundException("Keep this launcher in the Upscale Bridge folder with desktop.py and its python folder (or install Python 3.13).");
            var arguments = new StringBuilder(Quote(entry));
            foreach (string argument in args) arguments.Append(' ').Append(Quote(argument));
            var info = new ProcessStartInfo(python, arguments.ToString());
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            using (Process child = Process.Start(info))
            {
                if (child == null) throw new InvalidOperationException("Windows could not start the PC engine.");
                AllowSetForegroundWindow((uint)child.Id);
            }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox(IntPtr.Zero, error.Message, "Upscale Bridge could not start", 0x10);
            return 1;
        }
    }
}
