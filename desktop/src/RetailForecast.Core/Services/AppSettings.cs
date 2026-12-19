using System.Text.Json;
using System.Text.Json.Serialization;

namespace RetailForecast.Core.Services;

public enum AppTheme
{
    Light,
    Dark,
}

/// <summary>The language model the forecasting service uses for preprocessing.</summary>
public enum GptProvider
{
    /// <summary>The GPT-2 model bundled with the service; works offline.</summary>
    Gpt2,

    /// <summary>A current GPT model from OpenAI, through the OpenAI API (API key and internet).</summary>
    OpenAi,

    /// <summary>OpenAI's open-weight gpt-oss (or another model) served on this computer by Ollama or LM Studio.</summary>
    LocalServer,
}

/// <summary>Per-user desktop settings stored as JSON in %APPDATA%\RetailSalesForecasting.</summary>
public sealed class AppSettings
{
    public const string DefaultApiUrl = "http://127.0.0.1:8000/";

    public const string OpenAiBaseUrl = "https://api.openai.com/v1";

    /// <summary>Ollama's OpenAI-compatible API; LM Studio uses http://localhost:1234/v1.</summary>
    public const string DefaultLocalGptServer = "http://localhost:11434/v1";

    /// <summary>OpenAI's open-weight model as Ollama names it.</summary>
    public const string DefaultLocalGptModel = "gpt-oss:20b";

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

    /// <summary>Language model for preprocessing, passed to the service when the desktop starts it.</summary>
    public GptProvider GptProvider { get; set; } = GptProvider.Gpt2;

    /// <summary>OpenAI model id, chosen from the models the API key offers.</summary>
    public string OpenAiModel { get; set; } = string.Empty;

    /// <summary>OpenAI API key protected with DPAPI on Windows (see <see cref="ISecretProtector"/>).</summary>
    public string? OpenAiApiKeyProtected { get; set; }

    public string LocalGptServerUrl { get; set; } = DefaultLocalGptServer;

    public string LocalGptModel { get; set; } = DefaultLocalGptModel;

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
