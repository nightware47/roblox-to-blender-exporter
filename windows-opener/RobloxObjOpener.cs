using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;

[assembly: AssemblyTitle("Blender (Roblox Smart OBJ Opener)")]
[assembly: AssemblyDescription("Opens the matching .blend file in Blender once created, or imports .obj cleanly without error.")]
[assembly: AssemblyProduct("Roblox Studio to Blender Hierarchy Exporter")]
[assembly: AssemblyVersion("2.4.0.0")]

internal static class Program
{
    private static string FindOnPath(string exeName)
    {
        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string rawDir in pathEnv.Split(Path.PathSeparator))
        {
            string dir = (rawDir ?? "").Trim().Trim('"');
            if (dir.Length == 0) continue;
            try
            {
                string cand = Path.Combine(dir, exeName);
                if (File.Exists(cand)) return cand;
            }
            catch { }
        }
        return null;
    }

    private static string FindBlenderPython()
    {
        string[] roots = new string[]
        {
            @"C:\Program Files (x86)\Steam\steamapps\common\Blender",
            @"C:\Program Files\Blender Foundation",
            @"C:\Program Files (x86)\Blender Foundation"
        };
        foreach (string root in roots)
        {
            if (!Directory.Exists(root)) continue;
            try
            {
                foreach (string sub in Directory.GetDirectories(root))
                {
                    string c1 = Path.Combine(sub, @"python\bin\python.exe");
                    if (File.Exists(c1)) return c1;
                    foreach (string inner in Directory.GetDirectories(sub))
                    {
                        string c2 = Path.Combine(inner, @"python\bin\python.exe");
                        if (File.Exists(c2)) return c2;
                    }
                }
            }
            catch { }
        }
        return null;
    }

    private static string FindPython()
    {
        return FindOnPath("pythonw.exe")
            ?? FindOnPath("python.exe")
            ?? FindBlenderPython()
            ?? "python.exe";
    }

    private static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg)) return "\"\"";
        return "\"" + arg.Replace("\"", "\\\"") + "\"";
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args == null || args.Length == 0 || string.IsNullOrWhiteSpace(args[0]))
        {
            return 0;
        }

        string exeDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location) ?? AppDomain.CurrentDomain.BaseDirectory;
        string pyScript = Path.Combine(exeDir, "open_obj_in_blender.py");
        if (!File.Exists(pyScript))
        {
            return 1;
        }

        string pythonExe = FindPython();
        var psi = new ProcessStartInfo
        {
            FileName = pythonExe,
            Arguments = QuoteArg(pyScript) + " " + QuoteArg(args[0]),
            WorkingDirectory = exeDir,
            UseShellExecute = false,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden
        };

        try
        {
            Process.Start(psi);
        }
        catch
        {
            return 1;
        }
        return 0;
    }
}
