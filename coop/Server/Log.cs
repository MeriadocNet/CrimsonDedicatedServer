using System.Runtime.InteropServices;

namespace CrimsonCoop.Server;

internal enum Severity { INFO, WARNING, ERROR, CRITICAL }

internal static class Log
{
    private static readonly Lock Gate = new();
    private const int StdOut=-11, StdErr=-12;
    private const uint ProcessedOutput=0x01, VirtualTerminal=0x04;

    [DllImport("kernel32.dll")] private static extern nint GetStdHandle(int id);
    [DllImport("kernel32.dll")] private static extern bool GetConsoleMode(nint handle,out uint mode);
    [DllImport("kernel32.dll")] private static extern bool SetConsoleMode(nint handle,uint mode);
    [DllImport("kernel32.dll")] private static extern bool GetConsoleScreenBufferInfo(nint handle,out BufferInfo info);
    [DllImport("kernel32.dll")] private static extern bool SetConsoleTextAttribute(nint handle,ushort attributes);

    [StructLayout(LayoutKind.Sequential)]
    private struct BufferInfo
    {
        public short Width,Height,CursorX,CursorY;
        public ushort Attributes;
        public short Left,Top,Right,Bottom,MaxWidth,MaxHeight;
    }

    private static (string Code, ConsoleColor Color) Palette(Severity level) => level switch {
        Severity.INFO => ("97", ConsoleColor.White),
        Severity.WARNING => ("93", ConsoleColor.Yellow),
        Severity.ERROR => ("91", ConsoleColor.Red),
        Severity.CRITICAL => ("31", ConsoleColor.DarkRed),
        _ => throw new ArgumentOutOfRangeException(nameof(level))
    };

    internal static string AnsiLine(Severity level, string line) => $"\x1b[{Palette(level).Code}m{line}\x1b[39m";
    internal static ushort Foreground(Severity level, ushort attributes) =>
        (ushort)((attributes & ~0x0f) | (int)Palette(level).Color);

    private static bool EnableVT(nint handle,uint mode)
    {
        const uint required=ProcessedOutput|VirtualTerminal;
        return (mode & required)==required ||
            SetConsoleMode(handle,mode|required) && GetConsoleMode(handle,out mode) && (mode & required)==required;
    }

    internal static string Format(Severity level, string message, DateTime time)
    {
        // Status text cannot start an escape sequence or split a log record.
        if (message.Any(char.IsControl))
            message=string.Concat(message.Select(c=>char.IsControl(c) ? ' ' : c));
        return FormattableString.Invariant($"[{time:yyyy-MM-dd HH:mm:ss}] [{level}] [COOP] {message}");
    }

    public static void Write(Severity level, string message)
    {
        lock (Gate)
        {
            bool error=level>=Severity.ERROR;
            var output=error ? Console.Error : Console.Out;
            string line=Format(level,message,DateTime.Now);
            if (OperatingSystem.IsWindows() && Environment.GetEnvironmentVariable("NO_COLOR")==null &&
                !(error ? Console.IsErrorRedirected : Console.IsOutputRedirected))
            {
                nint handle=GetStdHandle(error ? StdErr : StdOut);
                if (GetConsoleMode(handle,out uint mode))
                {
                    if (EnableVT(handle,mode))
                    {
                        output.WriteLine(AnsiLine(level,line));
                        return;
                    }
                    // Console.ForegroundColor targets stdout. Use this specific
                    // stream's screen buffer when only stderr is interactive.
                    if (GetConsoleScreenBufferInfo(handle,out var info) &&
                        SetConsoleTextAttribute(handle,Foreground(level,info.Attributes)))
                    {
                        try { output.WriteLine(line); }
                        finally { SetConsoleTextAttribute(handle,info.Attributes); }
                        return;
                    }
                }
            }
            output.WriteLine(line);
        }
    }
    public static void Info(string text) => Write(Severity.INFO,text);
    public static void Warning(string text) => Write(Severity.WARNING,text);
    public static void Error(string text) => Write(Severity.ERROR,text);
    public static void Critical(string text) => Write(Severity.CRITICAL,text);
}
