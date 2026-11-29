using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
[assembly: AssemblyTitle("MPV LSFG")]
[assembly: AssemblyProduct("PlayKit MPV with GPU LSFG")]
[assembly: AssemblyCompany("Kristijan1001")]
[assembly: AssemblyVersion("1.0.0.0")]
internal static class NativeLsfgLauncher {
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string value);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    private static extern int MessageBox(IntPtr owner, string text, string title, uint flags);
    private static string Quote(string value) {
        var result=new StringBuilder("\""); int slashes=0;
        foreach(char c in value) {
            if(c=='\\') {slashes++; continue;}
            if(c=='"') result.Append('\\', slashes*2+1); else result.Append('\\', slashes);
            result.Append(c); slashes=0;
        }
        return result.Append('\\',slashes*2).Append('"').ToString();
    }
    [STAThread]
    private static int Main(string[] args) {
        try {
            SetCurrentProcessExplicitAppUserModelID("Kristijan1001.MPV.LSFG");
            string root=AppDomain.CurrentDomain.BaseDirectory;
            string runtime=Path.Combine(root,"lsfg-native");
            string player=Path.Combine(runtime,"mpv.exe");
            string config=Path.Combine(root,"portable_config");
            if(!File.Exists(player)||!File.Exists(Path.Combine(root,"VSScript.dll"))||!Directory.Exists(config))
                throw new FileNotFoundException("Keep MPV LSFG.exe in your PlayKit folder with lsfg-native, portable_config and VSScript.dll.");
            var arguments=new StringBuilder(Quote("--config-dir="+config));
            foreach(string arg in args) arguments.Append(' ').Append(Quote(arg));
            var info=new ProcessStartInfo(player,arguments.ToString());
            info.WorkingDirectory=root;
            info.UseShellExecute=false;
            info.CreateNoWindow=true;
            info.EnvironmentVariables["PATH"]=runtime+";"+root+";"+(Environment.GetEnvironmentVariable("PATH")??"");
            using(Process child=Process.Start(info)) {
                if(child==null) throw new InvalidOperationException("MPV could not start.");
            }
            return 0;
        } catch(Exception error) {
            MessageBox(IntPtr.Zero,error.Message,"MPV LSFG could not start",0x10);
            return 1;
        }
    }
}
