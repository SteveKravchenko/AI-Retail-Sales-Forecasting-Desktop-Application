using System.Globalization;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

/// <summary>Settings page: appearance, forecasting defaults, GPT-2 preprocessing, backend and MySQL connection.</summary>
public sealed partial class SettingsViewModel : PageViewModel
{
    public static readonly IReadOnlyList<Option<AppTheme>> ThemeOptions =
    [
        new(AppTheme.Light, "Light"),
        new(AppTheme.Dark, "Dark"),
    ];

    public static readonly IReadOnlyList<Option<double>> IntervalOptions =
    [
        new(0.8, "80 %"),
        new(0.9, "90 %"),
        new(0.95, "95 %"),
    ];

    public static readonly IReadOnlyList<Option<int>> HistoryOptions =
    [
        new(6, "6 months"),
        new(12, "12 months"),
        new(24, "24 months"),
        new(36, "36 months"),
    ];

    private readonly IThemeService _theme;
    private readonly IBackendManager _backend;
    private readonly ISecretProtector _protector;
    private readonly IShellService _shell;

    public SettingsViewModel(
        Workspace workspace,
        IThemeService theme,
        IBackendManager backend,
        ISecretProtector protector,
        IShellService shell,
        StatusService status,
        IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _theme = theme;
        _backend = backend;
        _protector = protector;
        _shell = shell;
        _selectedTheme = ThemeOptions[0];
        _selectedHorizon = ForecastOptions.HorizonOptions[0];
        _selectedInterval = IntervalOptions[0];
        _selectedHistory = HistoryOptions[1];
        Load();
    }

    public override PageKey Key => PageKey.Settings;

    public override string Title => "Settings";

    public Workspace Workspace { get; }

    public IReadOnlyList<Option<AppTheme>> Themes => ThemeOptions;

    public IReadOnlyList<Option<int>> Horizons => ForecastOptions.HorizonOptions;

    public IReadOnlyList<Option<double>> Intervals => IntervalOptions;

    public IReadOnlyList<Option<int>> HistoryLengths => HistoryOptions;

    // Appearance & forecasting defaults
    [ObservableProperty]
    private Option<AppTheme> _selectedTheme;

    [ObservableProperty]
    private Option<int> _selectedHorizon;

    [ObservableProperty]
    private Option<double> _selectedInterval;

    [ObservableProperty]
    private Option<int> _selectedHistory;

    [ObservableProperty]
    private bool _llmEnabled = true;

    // Forecasting service
    [ObservableProperty]
    private string _apiBaseUrl = AppSettings.DefaultApiUrl;

    [ObservableProperty]
    private bool _autoStartBackend = true;

    [ObservableProperty]
    private string _backendPath = string.Empty;

    [ObservableProperty]
    private string _pythonPath = "python";

    // MySQL
    [ObservableProperty]
    private bool _overrideDatabase;

    [ObservableProperty]
    private string _databaseHost = "127.0.0.1";

    [ObservableProperty]
    private string _databasePort = "3306";

    [ObservableProperty]
    private string _databaseName = "retail_forecast";

    [ObservableProperty]
    private string _databaseUser = "rsf";

    [ObservableProperty]
    private string _databasePassword = string.Empty;

    [ObservableProperty]
    private string _connectionResult = string.Empty;

    [ObservableProperty]
    private bool? _connectionOk;

    public string LogFolder => AppLog.LogDirectory;

    public override async Task OnNavigatedToAsync()
    {
        Load();
        try
        {
            var server = await Workspace.Api.GetServerSettingsAsync();
            Workspace.ServerSettings = server;
            ApplyServer(server);
        }
        catch (ApiException ex)
        {
            ConnectionOk = false;
            ConnectionResult = ex.Message;
        }
    }

    /// <summary>Copies the stored settings into the editable fields.</summary>
    public void Load()
    {
        var s = Workspace.Settings;
        SelectedTheme = ThemeOptions.First(o => o.Value == _theme.Current);
        SelectedHorizon = Horizons.FirstOrDefault(o => o.Value == s.DefaultHorizonMonths) ?? Horizons[0];
        ApiBaseUrl = s.ApiBaseUrl;
        AutoStartBackend = s.AutoStartBackend;
        BackendPath = s.BackendPath ?? string.Empty;
        PythonPath = s.PythonPath;
        OverrideDatabase = s.OverrideDatabase;
        DatabaseHost = s.DatabaseHost;
        DatabasePort = s.DatabasePort.ToString(CultureInfo.InvariantCulture);
        DatabaseName = s.DatabaseName;
        DatabaseUser = s.DatabaseUser;
        DatabasePassword = DecryptPassword(s.DatabasePasswordProtected);
        ApplyServer(Workspace.ServerSettings);
    }

    private void ApplyServer(ServerSettings server)
    {
        LlmEnabled = server.LlmEnabled;
        SelectedInterval = IntervalOptions.MinBy(o => Math.Abs(o.Value - server.IntervalWidth)) ?? IntervalOptions[0];
        SelectedHistory = HistoryOptions.FirstOrDefault(o => o.Value == server.HistoryMonthsInChart) ?? HistoryOptions[1];
    }

    partial void OnSelectedThemeChanged(Option<AppTheme> value) => _theme.Apply(value.Value);

    /// <summary>Validates the form; returns an error message or null.</summary>
    public string? Validate()
    {
        if (!Uri.TryCreate(ApiBaseUrl.Trim(), UriKind.Absolute, out var uri) || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
        {
            return "The service URL must be an http:// or https:// address, e.g. http://127.0.0.1:8000/.";
        }

        if (!int.TryParse(DatabasePort, NumberStyles.None, CultureInfo.InvariantCulture, out var port) || port is < 1 or > 65535)
        {
            return "The MySQL port must be a number between 1 and 65535.";
        }

        if (OverrideDatabase && (string.IsNullOrWhiteSpace(DatabaseHost) || string.IsNullOrWhiteSpace(DatabaseName) || string.IsNullOrWhiteSpace(DatabaseUser)))
        {
            return "Enter the MySQL host, database name and user.";
        }

        if (!string.IsNullOrWhiteSpace(BackendPath) && !File.Exists(BackendPath.Trim()))
        {
            return $"The backend file '{BackendPath}' does not exist.";
        }

        return null;
    }

    [RelayCommand]
    private async Task SaveAsync()
    {
        if (Validate() is { } error)
        {
            Dialogs.ShowError(Title, error);
            Status.Error(error);
            return;
        }

        var s = Workspace.Settings;
        var restartNeeded = ApplyLocal(s);
        Workspace.SaveSettings();
        Workspace.Options.HorizonMonths = s.DefaultHorizonMonths;

        var server = new ServerSettings(LlmEnabled, SelectedHorizon.Value, SelectedInterval.Value, SelectedHistory.Value);
        var savedServer = await RunAsync("Saving settings…", async () =>
        {
            Workspace.ServerSettings = await Workspace.Api.UpdateServerSettingsAsync(server);
        }, showErrorDialog: false);

        if (!savedServer)
        {
            Status.Info("Local settings saved. Forecasting settings will be saved when the service is reachable.");
        }
        else if (!restartNeeded)
        {
            Status.Success("Settings saved");
        }

        if (restartNeeded && Dialogs.Confirm("Restart forecasting service", "The connection settings changed. Restart the forecasting service now to apply them?"))
        {
            await RestartBackendAsync();
        }
    }

    /// <summary>Writes the form into <paramref name="s"/>; returns true when the backend must restart.</summary>
    internal bool ApplyLocal(AppSettings s)
    {
        var before = (s.ApiBaseUrl, s.BackendPath, s.PythonPath, s.OverrideDatabase, s.DatabaseHost, s.DatabasePort, s.DatabaseName, s.DatabaseUser, s.DatabasePasswordProtected);
        var url = ApiBaseUrl.Trim();
        s.ApiBaseUrl = url.EndsWith('/') ? url : url + "/";
        s.Theme = SelectedTheme.Value;
        s.DefaultHorizonMonths = SelectedHorizon.Value;
        s.AutoStartBackend = AutoStartBackend;
        s.BackendPath = string.IsNullOrWhiteSpace(BackendPath) ? null : BackendPath.Trim();
        s.PythonPath = string.IsNullOrWhiteSpace(PythonPath) ? "python" : PythonPath.Trim();
        s.OverrideDatabase = OverrideDatabase;
        s.DatabaseHost = DatabaseHost.Trim();
        s.DatabasePort = int.Parse(DatabasePort, CultureInfo.InvariantCulture);
        s.DatabaseName = DatabaseName.Trim();
        s.DatabaseUser = DatabaseUser.Trim();
        var oldPassword = DecryptPassword(before.DatabasePasswordProtected);
        if (DatabasePassword != oldPassword)
        {
            s.DatabasePasswordProtected = string.IsNullOrEmpty(DatabasePassword) ? null : _protector.Protect(DatabasePassword);
        }

        var after = (s.ApiBaseUrl, s.BackendPath, s.PythonPath, s.OverrideDatabase, s.DatabaseHost, s.DatabasePort, s.DatabaseName, s.DatabaseUser, s.DatabasePasswordProtected);
        Workspace.Api.BaseAddress = new Uri(s.ApiBaseUrl);
        return before != after;
    }

    [RelayCommand]
    private async Task TestConnectionAsync()
    {
        if (Validate() is { } error)
        {
            ConnectionOk = false;
            ConnectionResult = error;
            return;
        }

        var previous = Workspace.Api.BaseAddress;
        var url = ApiBaseUrl.Trim();
        Workspace.Api.BaseAddress = new Uri(url.EndsWith('/') ? url : url + "/");
        ConnectionResult = "Testing…";
        ConnectionOk = null;
        using (Status.BeginBusy("Testing connection…"))
        {
            try
            {
                var health = await Workspace.Api.GetHealthAsync();
                Workspace.Health = health;
                ConnectionOk = health.IsHealthy;
                ConnectionResult = health.Database.Connected
                    ? $"Service v{health.Version} reachable · MySQL {health.Database.Version} connected · preprocessing: {LlmLabel(health.Llm)}"
                    : $"Service reachable, but the database is not: {health.Database.Error}";
            }
            catch (ApiException ex)
            {
                ConnectionOk = false;
                ConnectionResult = ex.Message;
            }
            finally
            {
                Workspace.Api.BaseAddress = previous;
            }
        }
    }

    internal static string LlmLabel(LlmStatus llm) => llm switch
    {
        { Enabled: false } => "GPT-2 switched off (keyword rules)",
        { Engine: "gpt2", Loaded: true } => $"GPT-2 ({llm.Model}) loaded",
        { Engine: "gpt2" } => $"GPT-2 ({llm.Model}) loads on first use",
        _ => $"keyword rules ({llm.Error ?? "GPT-2 unavailable"})",
    };

    [RelayCommand]
    private async Task RestartBackendAsync()
    {
        BackendStartResult? result = null;
        await RunAsync("Restarting forecasting service…", async () =>
        {
            result = await _backend.RestartAsync(Workspace.Settings);
        }, showErrorDialog: false);

        if (result is null)
        {
            return;
        }

        if (result.IsRunning)
        {
            Status.Success(result.Message);
            await TestConnectionAsync();
            await RunAsync("Loading datasets…", () => Workspace.RefreshDatasetsAsync(), showErrorDialog: false);
        }
        else
        {
            Status.Error(result.Message);
            Dialogs.ShowError("Forecasting service", result.Message);
        }
    }

    [RelayCommand]
    private void BrowseBackend()
    {
        var path = Dialogs.OpenFile(
            "Locate the forecasting service",
            "Forecasting service (RetailForecastApi.exe;run_server.py)|RetailForecastApi.exe;run_server.py|All files (*.*)|*.*");
        if (path is not null)
        {
            BackendPath = path;
        }
    }

    [RelayCommand]
    private void OpenLogFolder()
    {
        Directory.CreateDirectory(AppLog.LogDirectory);
        _shell.Open(AppLog.LogDirectory);
    }

    [RelayCommand]
    private void ResetDefaults()
    {
        var defaults = new AppSettings();
        SelectedHorizon = Horizons[0];
        SelectedInterval = IntervalOptions[0];
        SelectedHistory = HistoryOptions[1];
        LlmEnabled = true;
        ApiBaseUrl = defaults.ApiBaseUrl;
        AutoStartBackend = defaults.AutoStartBackend;
        BackendPath = string.Empty;
        PythonPath = defaults.PythonPath;
        OverrideDatabase = defaults.OverrideDatabase;
        DatabaseHost = defaults.DatabaseHost;
        DatabasePort = defaults.DatabasePort.ToString(CultureInfo.InvariantCulture);
        DatabaseName = defaults.DatabaseName;
        DatabaseUser = defaults.DatabaseUser;
        DatabasePassword = string.Empty;
        Status.Info("Defaults restored — select Save to apply them.");
    }

    private string DecryptPassword(string? protectedText)
    {
        if (string.IsNullOrEmpty(protectedText))
        {
            return string.Empty;
        }

        try
        {
            return _protector.Unprotect(protectedText);
        }
        catch (Exception ex) when (ex is FormatException or System.Security.Cryptography.CryptographicException)
        {
            AppLog.Warn($"Stored database password could not be decrypted: {ex.Message}");
            return string.Empty;
        }
    }
}
