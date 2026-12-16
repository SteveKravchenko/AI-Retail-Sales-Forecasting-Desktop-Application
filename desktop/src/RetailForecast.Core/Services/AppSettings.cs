using System.Text.Json;
using System.Text.Json.Serialization;

namespace RetailForecast.Core.Services;

public enum AppTheme
{
    Light,
    Dark,
}

/// <summary>Per-user desktop settings stored as JSON in %APPDATA%\RetailSalesForecasting.</summary>
public sealed class AppSettings
{
    public const string DefaultApiUrl = "http://127.0.0.1:8000/";

    public string ApiBaseUrl { get; set; } = DefaultApiUrl;

    public AppTheme Theme { get; set; } = AppTheme.Light;

    /// <summary>Start the bundled backend automatically when it is not already running.</summary>
    public bool AutoStartBackend { get; set; } = true;

    /// <summary>Optional explicit path to RetailForecastApi.exe or run_server.py.</summary>
    public string? BackendPath { get; set; }

    /// <summary>Python interpreter used when <see cref="BackendPath"/> points to a .py file.</summary>
    public string PythonPath { get; set; } = "python";

    /// <summary>
    /// When true the desktop passes the connection below to the backend (RSF_DATABASE_URL);
    /// otherwise the backend uses its own configuration (backend .env or defaults).
    /// </summary>
    public bool OverrideDatabase { get; set; }

    public string DatabaseHost { get; set; } = "127.0.0.1";

    public int DatabasePort { get; set; } = 3306;

    public string DatabaseName { get; set; } = "retail_forecast";

    public string DatabaseUser { get; set; } = "rsf";

    /// <summary>Password protected with DPAPI on Windows (see <see cref="ISecretProtector"/>).</summary>
    public string? DatabasePasswordProtected { get; set; }

    public int DefaultHorizonMonths { get; set; } = 3;

    public string? LastOpenFolder { get; set; }

    public string? LastExportFolder { get; set; }

    public long? ActiveDatasetId { get; set; }

    public string BuildDatabaseUrl(string? password)
    {
        var user = Uri.EscapeDataString(DatabaseUser ?? string.Empty);
        var pass = Uri.EscapeDataString(password ?? string.Empty);
        var credentials = string.IsNullOrEmpty(pass) ? user : $"{user}:{pass}";
        return $"mysql+pymysql://{credentials}@{DatabaseHost}:{DatabasePort}/{DatabaseName}?charset=utf8mb4";
    }

    public AppSettings Clone() => (AppSettings)MemberwiseClone();
}

/// <summary>Protects secrets at rest (DPAPI on Windows, identity in tests).</summary>
public interface ISecretProtector
{
    string Protect(string plainText);

    string Unprotect(string protectedText);
}

public sealed class PassthroughSecretProtector : ISecretProtector
{
    public string Protect(string plainText) => plainText;

    public string Unprotect(string protectedText) => protectedText;
}

public interface ISettingsStore
{
    AppSettings Load();

    void Save(AppSettings settings);
}

public sealed class JsonSettingsStore : ISettingsStore
{
    private static readonly JsonSerializerOptions Options = new()
    {
        WriteIndented = true,
        Converters = { new JsonStringEnumConverter() },
    };

    public JsonSettingsStore(string? path = null)
    {
        FilePath = path ?? Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
            "RetailSalesForecasting",
            "settings.json");
    }

    public string FilePath { get; }

    public AppSettings Load()
    {
        try
        {
            if (File.Exists(FilePath))
            {
                var json = File.ReadAllText(FilePath);
                return JsonSerializer.Deserialize<AppSettings>(json, Options) ?? new AppSettings();
            }
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException)
        {
            // A corrupt settings file must never prevent the application from starting.
            AppLog.Warn($"Settings could not be read ({ex.Message}); using defaults.");
        }

        return new AppSettings();
    }

    public void Save(AppSettings settings)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(FilePath)!);
        var tmp = FilePath + ".tmp";
        File.WriteAllText(tmp, JsonSerializer.Serialize(settings, Options));
        File.Move(tmp, FilePath, overwrite: true);
    }
}
