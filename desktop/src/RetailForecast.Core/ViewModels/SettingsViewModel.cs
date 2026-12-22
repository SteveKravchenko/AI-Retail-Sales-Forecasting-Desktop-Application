using System.Collections.ObjectModel;
using System.Globalization;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

/// <summary>Settings page: appearance, forecasting defaults, GPT preprocessing, backend and MySQL connection.</summary>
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

    public static readonly IReadOnlyList<Option<GptProvider>> GptProviderOptions =
    [
        new(GptProvider.Gpt2, "GPT-2 · built in, works offline"),
        new(GptProvider.OpenAi, "Latest GPT · OpenAI API (API key and internet)"),
        new(GptProvider.LocalServer, "gpt-oss · on this computer (Ollama or LM Studio)"),
    ];

    private readonly IThemeService _theme;
    private readonly IBackendManager _backend;
    private readonly ISecretProtector _protector;
    private readonly IGptModelCatalog _gptCatalog;
    private readonly IShellService _shell;

    public SettingsViewModel(
        Workspace workspace,
        IThemeService theme,
        IBackendManager backend,
        ISecretProtector protector,
        IGptModelCatalog gptCatalog,
        IShellService shell,
        StatusService status,
        IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _theme = theme;
        _backend = backend;
        _protector = protector;
        _gptCatalog = gptCatalog;
        _shell = shell;
        _selectedTheme = ThemeOptions[0];
        _selectedGptProvider = GptProviderOptions[0];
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

    public IReadOnlyList<Option<GptProvider>> GptProviders => GptProviderOptions;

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

    // GPT model
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsOpenAi), nameof(IsLocalGpt), nameof(UsesGptServer))]
    private Option<GptProvider> _selectedGptProvider;

    [ObservableProperty]
    private string _openAiApiKey = string.Empty;

    [ObservableProperty]
    private string _openAiModel = string.Empty;

    [ObservableProperty]
    private string _localGptServerUrl = AppSettings.DefaultLocalGptServer;

    [ObservableProperty]
    private string _localGptModel = AppSettings.DefaultLocalGptModel;

    [ObservableProperty]
    private string? _selectedGptModel;

    [ObservableProperty]
    private string _gptModelsResult = string.Empty;

    [ObservableProperty]
    private bool? _gptModelsOk;

    /// <summary>Models the chosen server offers, filled by <see cref="LoadGptModelsCommand"/>.</summary>
    public ObservableCollection<string> GptModels { get; } = [];

    public bool IsOpenAi => SelectedGptProvider.Value == GptProvider.OpenAi;

    public bool IsLocalGpt => SelectedGptProvider.Value == GptProvider.LocalServer;

    public bool UsesGptServer => IsOpenAi || IsLocalGpt;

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
        DatabasePassword = Decrypt(s.DatabasePasswordProtected, "database password");
        SelectedGptProvider = GptProviderOptions.FirstOrDefault(o => o.Value == s.GptProvider) ?? GptProviderOptions[0];
        OpenAiApiKey = Decrypt(s.OpenAiApiKeyProtected, "OpenAI API key");
        OpenAiModel = s.OpenAiModel;
        LocalGptServerUrl = s.LocalGptServerUrl;
        LocalGptModel = s.LocalGptModel;
        ApplyServer(Workspace.ServerSettings);
    }

    partial void OnSelectedGptProviderChanged(Option<GptProvider> value)
    {
        GptModels.Clear();
        SelectedGptModel = null;
        GptModelsResult = string.Empty;
        GptModelsOk = null;
    }

    partial void OnSelectedGptModelChanged(string? value)
    {
        if (string.IsNullOrEmpty(value))
        {
            return;
        }

        if (IsOpenAi)
        {
            OpenAiModel = value;
        }
        else if (IsLocalGpt)
        {
            LocalGptModel = value;
        }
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

        return ValidateGpt(requireModel: true);
    }

    private string? ValidateGpt(bool requireModel)
    {
        if (IsOpenAi)
        {
            if (string.IsNullOrWhiteSpace(OpenAiApiKey))
            {
                return "Enter your OpenAI API key (platform.openai.com → API keys).";
            }

            if (requireModel && string.IsNullOrWhiteSpace(OpenAiModel))
            {
                return "Choose the GPT model: select Load models to see the ones your API key can use.";
            }
        }
        else if (IsLocalGpt)
        {
            try
            {
                GptModelCatalog.NormalizeBaseUrl(LocalGptServerUrl);
            }
            catch (GptCatalogException ex)
            {
                return ex.Message;
            }

            if (requireModel && string.IsNullOrWhiteSpace(LocalGptModel))
            {
                return "Enter the model name, for example gpt-oss:20b in Ollama or openai/gpt-oss-20b in LM Studio.";
            }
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

        if (restartNeeded && Dialogs.Confirm("Restart forecasting service", "The connection or GPT settings changed. Restart the forecasting service now to apply them?"))
        {
            await RestartBackendAsync();
        }
    }

    /// <summary>Writes the form into <paramref name="s"/>; returns true when the backend must restart.</summary>
    internal bool ApplyLocal(AppSettings s)
    {
        var before = (s.ApiBaseUrl, s.BackendPath, s.PythonPath, s.OverrideDatabase, s.DatabaseHost, s.DatabasePort, s.DatabaseName, s.DatabaseUser, s.DatabasePasswordProtected);
        var gptBefore = (s.GptProvider, s.OpenAiModel, s.OpenAiApiKeyProtected, s.LocalGptServerUrl, s.LocalGptModel);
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
        var oldPassword = Decrypt(before.DatabasePasswordProtected, "database password");
        if (DatabasePassword != oldPassword)
        {
            s.DatabasePasswordProtected = string.IsNullOrEmpty(DatabasePassword) ? null : _protector.Protect(DatabasePassword);
        }

        s.GptProvider = SelectedGptProvider.Value;
        s.OpenAiModel = OpenAiModel.Trim();
        var key = OpenAiApiKey.Trim();
        if (key != Decrypt(gptBefore.OpenAiApiKeyProtected, "OpenAI API key"))
        {
            s.OpenAiApiKeyProtected = string.IsNullOrEmpty(key) ? null : _protector.Protect(key);
        }

        var server = LocalGptServerUrl.Trim();
        s.LocalGptServerUrl = string.IsNullOrEmpty(server) ? AppSettings.DefaultLocalGptServer : server.TrimEnd('/');
        s.LocalGptModel = LocalGptModel.Trim();

        var after = (s.ApiBaseUrl, s.BackendPath, s.PythonPath, s.OverrideDatabase, s.DatabaseHost, s.DatabasePort, s.DatabaseName, s.DatabaseUser, s.DatabasePasswordProtected);
        var gptAfter = (s.GptProvider, s.OpenAiModel, s.OpenAiApiKeyProtected, s.LocalGptServerUrl, s.LocalGptModel);
        if (s.ApiBaseUrl != before.ApiBaseUrl)
        {
            // Otherwise the service keeps the address it runs at, which differs when its port was taken at start.
            Workspace.Api.BaseAddress = new Uri(s.ApiBaseUrl);
        }

        return before != after || gptBefore != gptAfter;
    }

    [RelayCommand]
    private async Task LoadGptModelsAsync()
    {
        if (!UsesGptServer)
        {
            return;
        }

        if (ValidateGpt(requireModel: false) is { } error)
        {
            GptModelsOk = false;
            GptModelsResult = error;
            return;
        }

        var openAi = IsOpenAi;
        var baseUrl = openAi ? AppSettings.OpenAiBaseUrl : LocalGptServerUrl;
        var current = openAi ? OpenAiModel.Trim() : LocalGptModel.Trim();
        GptModelsOk = null;
        GptModelsResult = "Asking the server for its models…";
        using (Status.BeginBusy("Loading GPT models…"))
        {
            try
            {
                var models = await _gptCatalog.ListModelsAsync(baseUrl, openAi ? OpenAiApiKey : null);
                GptModels.Clear();
                foreach (var model in models)
                {
                    GptModels.Add(model);
                }

                var server = new Uri(GptModelCatalog.NormalizeBaseUrl(baseUrl)).Authority;
                if (models.Count == 0)
                {
                    GptModelsOk = false;
                    GptModelsResult = openAi
                        ? $"{server} lists no GPT chat models for this key."
                        : $"{server} has no models yet. In Ollama run: ollama pull gpt-oss:20b";
                    return;
                }

                GptModelsOk = true;
                var order = openAi ? "newest first" : "gpt-oss first";
                GptModelsResult = $"{server} offers {models.Count} model{(models.Count == 1 ? string.Empty : "s")} ({order}).";
                if (string.IsNullOrEmpty(current))
                {
                    SelectedGptModel = models[0];
                }
                else if (models.Contains(current))
                {
                    SelectedGptModel = current;
                }
                else
                {
                    GptModelsOk = false;
                    GptModelsResult += $" '{current}' is not one of them: pick one from the list.";
                }
            }
            catch (GptCatalogException ex)
            {
                GptModels.Clear();
                GptModelsOk = false;
                GptModelsResult = ex.Message;
            }
        }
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
        var typed = new Uri(url.EndsWith('/') ? url : url + "/");

        // The saved address is tested where the service answers, which is another port when its own was taken at start.
        var saved = Uri.TryCreate(Workspace.Settings.ApiBaseUrl, UriKind.Absolute, out var stored) && stored == typed;
        Workspace.Api.BaseAddress = saved ? previous : typed;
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
        { Enabled: false } => "GPT switched off (keyword rules)",
        { Engine: "gpt", Loaded: true } => $"GPT model {llm.Model} at {llm.Server} ready",
        { Engine: "gpt" } => $"GPT model {llm.Model} at {llm.Server} (checked on first use)",
        { UsesGptServer: true } =>
            $"{(llm.Engine == "gpt2" ? "GPT-2" : "keyword rules")} until the GPT model {llm.Model ?? "(none chosen)"} at {llm.Server} answers: {llm.Error ?? "not reachable"}",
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
        SelectedGptProvider = GptProviderOptions[0];
        OpenAiApiKey = string.Empty;
        OpenAiModel = defaults.OpenAiModel;
        LocalGptServerUrl = defaults.LocalGptServerUrl;
        LocalGptModel = defaults.LocalGptModel;
        Status.Info("Defaults restored — select Save to apply them.");
    }

    private string Decrypt(string? protectedText, string what)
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
            AppLog.Warn($"Stored {what} could not be decrypted: {ex.Message}");
            return string.Empty;
        }
    }
}
