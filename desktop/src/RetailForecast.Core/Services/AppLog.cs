namespace RetailForecast.Core.Services;

/// <summary>Minimal thread-safe file logger (%LOCALAPPDATA%\RetailSalesForecasting\logs\desktop.log).</summary>
public static class AppLog
{
    private static readonly object Gate = new();
    private const long MaxBytes = 2_000_000;

    public static string LogDirectory { get; set; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "RetailSalesForecasting",
        "logs");

    public static string LogFile => Path.Combine(LogDirectory, "desktop.log");

    public static void Info(string message) => Write("INFO", message);

    public static void Warn(string message) => Write("WARN", message);

    public static void Error(string message, Exception? ex = null) =>
        Write("ERROR", ex is null ? message : $"{message}{Environment.NewLine}{ex}");

    private static void Write(string level, string message)
    {
        try
        {
            lock (Gate)
            {
                Directory.CreateDirectory(LogDirectory);
                var file = new FileInfo(LogFile);
                if (file.Exists && file.Length > MaxBytes)
                {
                    File.Move(LogFile, LogFile + ".1", overwrite: true);
                }

                File.AppendAllText(LogFile, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} {level,-5} {message}{Environment.NewLine}");
            }
        }
        catch (Exception)
        {
            // Logging must never crash the application.
        }
    }
}
