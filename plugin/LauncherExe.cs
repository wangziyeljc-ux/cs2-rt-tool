using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

internal static class LauncherExe
{
    [DllImport("kernel32.dll")]
    private static extern bool SetConsoleOutputCP(uint wCodePageID);

    [DllImport("kernel32.dll")]
    private static extern bool SetConsoleCP(uint wCodePageID);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetStdHandle(int nStdHandle);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetConsoleMode(IntPtr hConsoleHandle, out uint lpMode);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetConsoleMode(IntPtr hConsoleHandle, uint dwMode);

    private const int STD_INPUT_HANDLE = -10;
    private const uint ENABLE_QUICK_EDIT_MODE = 0x0040;
    private const uint ENABLE_EXTENDED_FLAGS = 0x0080;

    private static void InitConsole()
    {
        try
        {
            SetConsoleOutputCP(65001);
            SetConsoleCP(65001);
            Console.OutputEncoding = new UTF8Encoding(false);
            Console.InputEncoding = new UTF8Encoding(false);
            Console.Title = "CS2 磁轴键盘真实急停参数测算工具（全品牌 HallJoy 协议 · 150 次自动出参数）";
        }
        catch
        {
        }

        try
        {
            IntPtr hIn = GetStdHandle(STD_INPUT_HANDLE);
            uint mode;
            if (hIn != IntPtr.Zero && GetConsoleMode(hIn, out mode))
            {
                uint next = (mode & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS;
                SetConsoleMode(hIn, next);
            }
        }
        catch
        {
        }
    }

    private static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg))
            return "\"\"";
        bool needQuotes = false;
        foreach (char c in arg)
        {
            if (char.IsWhiteSpace(c) || c == '"')
            {
                needQuotes = true;
                break;
            }
        }
        if (!needQuotes)
            return arg;

        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\')
            {
                backslashes++;
            }
            else if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                if (backslashes > 0)
                {
                    sb.Append('\\', backslashes);
                    backslashes = 0;
                }
                sb.Append(c);
            }
        }
        if (backslashes > 0)
            sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    private static void PauseOnError()
    {
        Console.WriteLine();
        Console.Write("按任意键关闭窗口...");
        try
        {
            Console.ReadKey(true);
        }
        catch
        {
        }
    }

    private static int Main(string[] args)
    {
        InitConsole();

        // 屏蔽父进程 Ctrl+C 退出，彻底告别批处理“终止批处理操作吗(Y/N)?”闪退问题
        Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e)
        {
            e.Cancel = true;
        };

        string baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
        string scriptPath = Path.Combine(baseDir, "tool", "launcher.py");
        if (!File.Exists(scriptPath))
        {
            Console.WriteLine("======================================================================");
            Console.WriteLine("  【请先完整解压整个压缩包再运行！】");
            Console.WriteLine("======================================================================");
            Console.WriteLine("  未找到核心目录: " + scriptPath);
            Console.WriteLine("  你可能是直接在压缩软件/系统文件夹预览里双击了 CS2磁轴急停测算.exe。");
            Console.WriteLine("  解决方法：右键压缩包 ->【全部解压缩】到桌面或任意文件夹，再双击运行！");
            PauseOnError();
            return 2;
        }

        string bundledPy = Path.Combine(baseDir, "runtime", "python", "python.exe");
        string pyExe = File.Exists(bundledPy) ? bundledPy : "python.exe";

        var argParts = new List<string>();
        argParts.Add(QuoteArg(scriptPath));
        if (args != null)
        {
            foreach (string a in args)
                argParts.Add(QuoteArg(a));
        }

        var psi = new ProcessStartInfo
        {
            FileName = pyExe,
            Arguments = string.Join(" ", argParts.ToArray()),
            WorkingDirectory = baseDir,
            UseShellExecute = false,
        };
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

        try
        {
            using (Process p = Process.Start(psi))
            {
                if (p == null)
                {
                    Console.WriteLine("启动内置运行环境失败：" + pyExe);
                    PauseOnError();
                    return 1;
                }
                p.WaitForExit();
                if (p.ExitCode != 0 && (args == null || args.Length == 0))
                {
                    Console.WriteLine("\n程序异常退出（返回码 " + p.ExitCode + "）。");
                    PauseOnError();
                }
                return p.ExitCode;
            }
        }
        catch (Exception ex)
        {
            Console.WriteLine("======================================================================");
            Console.WriteLine("  启动失败：" + ex.Message);
            Console.WriteLine("======================================================================");
            Console.WriteLine("  请确认压缩包内的 runtime\\python 目录已完整解压且未被杀毒软件误删。");
            PauseOnError();
            return 1;
        }
    }
}
