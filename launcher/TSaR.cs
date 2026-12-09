using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Windows.Forms;

internal static class TSaR
{
    [STAThread]
    private static int Main(string[] args)
    {
        string roomId = "tsar";
        if (args.Length != 0)
        {
            if (args.Length != 2 || args[0] != "--room" ||
                !Regex.IsMatch(args[1], @"\A[a-z][a-z0-9_]{0,63}\z"))
                return Fail("Usage: TSaR.exe [--room registered-id]");
            roomId = args[1];
        }

        try
        {
            // The Setup EXE's install (P49 preview) is recognised by one file beside this exe and by nothing else. Without it, the repo
            // layout below runs exactly as before.
            string packaged = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "packaged.txt");
            if (File.Exists(packaged)) return LaunchPackaged(packaged, roomId);
            string repo = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory).Parent.FullName;
            // The frame's home is the Steward (P21-62), not the room: it opens even with the room closed and waits on its own
            // page while the Steward is down, so this launcher no longer starts or checks the room.
            string frame = Path.Combine(repo, "frame");
            string python = Path.Combine(Path.Combine(frame, ".venv"), @"Scripts\pythonw.exe");
            string setup = Path.Combine(frame, "run.cmd");
            string frameArgs = "--room " + roomId;
            if (File.Exists(python))
                Process.Start(new ProcessStartInfo(python, "-m frame " + frameArgs)
                {
                    WorkingDirectory = repo,
                    UseShellExecute = false
                });
            else
            {
                if (!File.Exists(setup))
                    return Fail("The Rust Room frame launcher is missing: " + setup);
                Process.Start(new ProcessStartInfo(setup, frameArgs)
                {
                    WorkingDirectory = repo,
                    UseShellExecute = true
                });
            }
            return 0;
        }
        catch (Exception error)
        {
            return Fail("Room " + roomId + " could not open: " + error.Message);
        }
    }

    // packaged.txt: one line, the absolute product folder Setup cloned. The frame runs from that folder's own frame\.venv, with the private
    // Git and Python folders from %LOCALAPPDATA%\TSaR\app\path.txt in front of PATH (the same file the room's tasks read). Anything missing or
    // invalid is refused by name: this never starts setup.cmd and never runs a different checkout.
    private static int LaunchPackaged(string packagedFile, string roomId)
    {
        string product = ReadLine(packagedFile);
        if (!Regex.IsMatch(product, "^[A-Za-z]:\\\\[^\"]+$") || !Directory.Exists(product))
            return Fail("The Rust Room install points at a folder that is not there: " + packagedFile);
        string python = Path.Combine(Path.Combine(Path.Combine(product, "frame"), ".venv"), @"Scripts\pythonw.exe");
        if (!File.Exists(python))
            return Fail("The Rust Room window is not installed (missing " + python + "). Run TSaR Setup again.");
        string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        string pathFile = string.IsNullOrEmpty(local) ? "" : Path.Combine(Path.Combine(Path.Combine(local, "TSaR"), "app"), "path.txt");
        if (pathFile.Length == 0 || !File.Exists(pathFile))
            return Fail("The Rust Room install is missing its tool folders list: " + pathFile + ". Run TSaR Setup again.");
        string dirs;
        try { dirs = File.ReadAllText(pathFile).Trim(); }
        catch (Exception) { return Fail("The Rust Room tool folders list will not read: " + pathFile); }
        if (dirs.Length == 0 || dirs.Length > 2048 || dirs.IndexOf('\n') >= 0)
            return Fail("The Rust Room tool folders list is not one line of folders: " + pathFile);
        foreach (string dir in dirs.Split(';'))
            if (!Regex.IsMatch(dir, "^[A-Za-z]:\\\\[^\"%<>{}|*?]+$") || !Directory.Exists(dir))
                return Fail("The Rust Room install names a tool folder that is not valid or not there: " + dir);
        ProcessStartInfo start = new ProcessStartInfo(python, "-m frame --room " + roomId)
        {
            WorkingDirectory = product,
            UseShellExecute = false
        };
        start.EnvironmentVariables["PATH"] = dirs + ";" + (Environment.GetEnvironmentVariable("PATH") ?? "");
        Process.Start(start);
        return 0;
    }

    private static string ReadLine(string path)
    {
        using (StreamReader reader = new StreamReader(path))
        {
            string line = reader.ReadLine();
            return line == null ? "" : line.Trim();
        }
    }

    private static int Fail(string message)
    {
        MessageBox.Show(message.Trim(), "TSaR", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
