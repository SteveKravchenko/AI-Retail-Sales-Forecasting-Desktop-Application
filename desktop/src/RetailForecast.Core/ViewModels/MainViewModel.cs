using System.Collections.ObjectModel;
using System.ComponentModel;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.ViewModels;

public enum ConnectionState
{
    Connecting,
    Connected,
    DatabaseDown,
    Offline,
}

/// <summary>Sidebar entry. <see cref="Icon"/> is the resource key of a path geometry in the desktop theme.</summary>
public sealed partial class NavItem(PageKey key, string title, string icon) : ObservableObject
{
    public PageKey Key { get; } = key;

    public string Title { get; } = title;

    public string Icon { get; } = icon;

    [ObservableProperty]
    private bool _isSelected;
}

/// <summary>Decouples page view models from the shell (avoids a construction cycle).</summary>
public sealed class NavigationService : INavigator
{
    public event EventHandler<PageKey>? NavigationRequested;

    public event EventHandler<ForecastNavigation>? ForecastRequested;

    public void NavigateTo(PageKey key) => NavigationRequested?.Invoke(this, key);

    public void ShowForecast(ForecastDetail forecast, PageKey highlight = PageKey.GenerateForecast) =>
        ForecastRequested?.Invoke(this, new ForecastNavigation(forecast, highlight));
}

public sealed record ForecastNavigation(ForecastDetail Forecast, PageKey Highlight);

/// <summary>Main window: sidebar navigation, current page, status bar and connection monitoring.</summary>
public sealed partial class MainViewModel : ObservableObject, IDisposable
{
    private static readonly char[] NameSeparators = [' ', '.', '_', '-'];
    private readonly Dictionary<PageKey, IPageViewModel> _pages;
    private readonly ForecastViewModel _forecastPage;
    private readonly IBackendManager _backend;
    private readonly IThemeService _theme;
    private readonly IDialogService _dialogs;
    private readonly CancellationTokenSource _cts = new();
    private bool _initialized;

    public MainViewModel(
        Workspace workspace,
        NavigationService navigation,
        IEnumerable<IPageViewModel> pages,
        StatusService status,
        IBackendManager backend,
        IThemeService theme,
        IDialogService dialogs)
    {
        Workspace = workspace;
        Status = status;
        _backend = backend;
        _theme = theme;
        _dialogs = dialogs;
        _pages = pages.ToDictionary(p => p.Key);
        _forecastPage = (ForecastViewModel)_pages[PageKey.GenerateForecast];
        navigation.NavigationRequested += async (_, key) => await GoToAsync(key, loadPage: true);
        navigation.ForecastRequested += (_, request) => ShowForecast(request.Forecast, request.Highlight);
        Workspace.PropertyChanged += OnWorkspaceChanged;
        Status.PropertyChanged += OnStatusChanged;
        _theme.ThemeChanged += (_, _) => OnPropertyChanged(nameof(IsDarkTheme));

        NavItems =
        [
            new(PageKey.Dashboard, "Dashboard", "Icon.Dashboard"),
            new(PageKey.UploadCsv, "Upload CSV", "Icon.Upload"),
            new(PageKey.TrainModel, "Train Model", "Icon.Brain"),
            new(PageKey.GenerateForecast, "Generate Forecast", "Icon.Chart"),
            new(PageKey.ForecastHistory, "Forecast History", "Icon.History"),
            new(PageKey.Settings, "Settings", "Icon.Settings"),
            new(PageKey.About, "About", "Icon.Info"),
        ];

        var user = Environment.UserName;
        UserName = string.IsNullOrWhiteSpace(user) ? "Retail Buyer" : user;
        UserInitials = Initials(UserName);
    }

    public Workspace Workspace { get; }

    public StatusService Status { get; }

    public ObservableCollection<NavItem> NavItems { get; }

    public string AppTitle => "Retail Sales Forecasting";

    public string FooterText => $"Retail Sales Forecasting v{AboutViewModel.AppVersion}";

    public string UserName { get; }

    public string UserInitials { get; }

    public TimeSpan HealthInterval { get; set; } = TimeSpan.FromSeconds(15);

    public bool IsDarkTheme => _theme.Current == AppTheme.Dark;

    [ObservableProperty]
    private IPageViewModel? _currentPage;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(ConnectionText), nameof(IsConnected))]
    private ConnectionState _connection = ConnectionState.Connecting;

    [ObservableProperty]
    private string _connectionDetail = "Connecting to the forecasting service…";

    /// <summary>Database engine reported by the service ("MySQL" in a normal installation).</summary>
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(ConnectionText))]
    private string _databaseEngine = "MySQL";

    public bool IsConnected => Connection == ConnectionState.Connected;

    public string ConnectionText => Connection switch
    {
        ConnectionState.Connected => $"{DatabaseEngine} Connected",
        ConnectionState.DatabaseDown => $"{DatabaseEngine} Disconnected",
        ConnectionState.Offline => "Service Offline",
        _ => "Connecting…",
    };

    /// <summary>Sidebar status ("Ready" or the current operation).</summary>
    public string ReadyText => Status.IsBusy ? (string.IsNullOrEmpty(Status.BusyText) ? "Working…" : Status.BusyText) : "Ready";

    public event EventHandler? ExitRequested;

    /// <summary>Starts (or connects to) the backend, loads the workspace and opens the dashboard.</summary>
    public async Task InitializeAsync()
    {
        if (_initialized)
        {
            return;
        }

        _initialized = true;
        _theme.Apply(Workspace.Settings.Theme);
        await GoToAsync(PageKey.Dashboard, loadPage: false);
        if (Workspace.SettingsLoadProblem is { } problem)
        {
            // Before the service starts: with the defaults it may not reach the user's database, and this says why.
            _dialogs.ShowError("Settings were reset", problem);
        }

        BackendStartResult start;
        using (Status.BeginBusy("Starting forecasting service…"))
        {
            try
            {
                start = await _backend.EnsureRunningAsync(Workspace.Settings, _cts.Token);
            }
            catch (OperationCanceledException)
            {
                return;
            }
        }

        if (!start.IsRunning)
        {
            Connection = ConnectionState.Offline;
            ConnectionDetail = start.Message;
            Status.Error(start.Message);
        }
        else
        {
            using (Status.BeginBusy("Loading workspace…"))
            {
                await RefreshHealthAsync();
                if (Connection == ConnectionState.Connected)
                {
                    try
                    {
                        Workspace.ServerSettings = await Workspace.Api.GetServerSettingsAsync(_cts.Token);
                        await Workspace.RefreshDatasetsAsync(_cts.Token);
                        Status.Info(start.State == BackendState.Started ? start.Message : "Connected to the forecasting service");
                    }
                    catch (ApiException ex)
                    {
                        Status.Error(ex.Message);
                    }
                }
            }
        }

        if (CurrentPage is not null)
        {
            await CurrentPage.OnNavigatedToAsync();
        }

        _ = MonitorHealthAsync(_cts.Token);
    }

    private async Task MonitorHealthAsync(CancellationToken ct)
    {
        try
        {
            using var timer = new PeriodicTimer(HealthInterval);
            while (await timer.WaitForNextTickAsync(ct))
            {
                var wasConnected = IsConnected;
                await RefreshHealthAsync();
                if (!wasConnected && IsConnected && Workspace.Datasets.Count == 0)
                {
                    try
                    {
                        await Workspace.RefreshDatasetsAsync(ct);
                    }
                    catch (ApiException)
                    {
                        // Reported on the next tick.
                    }
                }
            }
        }
        catch (OperationCanceledException)
        {
            // Shutting down.
        }
    }

    [RelayCommand]
    public async Task RefreshHealthAsync()
    {
        try
        {
            var health = await Workspace.Api.GetHealthAsync(_cts.Token);
            Workspace.Health = health;
            ApplyDatabaseStatus(health.Database);
            ConnectionDetail = health.Database.Connected
                ? $"{DatabaseEngine} {health.Database.Version} · {SettingsViewModel.LlmLabel(health.Llm)}"
                : $"Database not reachable: {health.Database.Error}";
        }
        catch (ApiException ex)
        {
            Connection = ConnectionState.Offline;
            ConnectionDetail = ex.Message;
        }
        catch (OperationCanceledException)
        {
            // Shutting down.
        }
    }

    [RelayCommand]
    private Task NavigateAsync(PageKey key) => GoToAsync(key, loadPage: true);

    private async Task GoToAsync(PageKey key, bool loadPage)
    {
        if (!_pages.TryGetValue(key, out var page))
        {
            return;
        }

        Highlight(key);
        CurrentPage = page;
        if (loadPage)
        {
            try
            {
                await page.OnNavigatedToAsync();
            }
            catch (ApiException ex)
            {
                Status.Error(ex.Message);
            }
        }
    }

    public void ShowForecast(ForecastDetail forecast, PageKey highlight = PageKey.GenerateForecast)
    {
        _forecastPage.Show(forecast);
        Highlight(highlight);
        CurrentPage = _forecastPage;
    }

    private void Highlight(PageKey key)
    {
        foreach (var item in NavItems)
        {
            item.IsSelected = item.Key == key;
        }
    }

    [RelayCommand]
    private void ToggleTheme()
    {
        _theme.Apply(_theme.Current == AppTheme.Dark ? AppTheme.Light : AppTheme.Dark);
        Workspace.Settings.Theme = _theme.Current;
        Workspace.SaveSettings();
    }

    [RelayCommand]
    private void Exit() => ExitRequested?.Invoke(this, EventArgs.Empty);

    /// <summary>Asks before closing while an operation is running; returns false to cancel the close.</summary>
    public bool ConfirmClose() =>
        !Status.IsBusy || _dialogs.Confirm("Exit", $"\"{Status.BusyText}\" is still running. Exit anyway?");

    public void Dispose()
    {
        _cts.Cancel();
        _backend.Stop();
        _cts.Dispose();
    }

    internal static string Initials(string name)
    {
        var parts = name.Split(NameSeparators, StringSplitOptions.RemoveEmptyEntries);
        return parts.Length switch
        {
            0 => "RB",
            1 => parts[0][..Math.Min(2, parts[0].Length)].ToUpperInvariant(),
            _ => $"{char.ToUpperInvariant(parts[0][0])}{char.ToUpperInvariant(parts[^1][0])}",
        };
    }

    private void OnStatusChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(StatusService.IsBusy) or nameof(StatusService.BusyText))
        {
            OnPropertyChanged(nameof(ReadyText));
        }
    }

    private void OnWorkspaceChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName == nameof(Workspace.Health) && Workspace.Health is { } health)
        {
            ApplyDatabaseStatus(health.Database);
        }
    }

    private void ApplyDatabaseStatus(DatabaseStatus database)
    {
        if (!string.IsNullOrWhiteSpace(database.Engine))
        {
            DatabaseEngine = database.Engine;
        }

        Connection = database.Connected ? ConnectionState.Connected : ConnectionState.DatabaseDown;
    }
}
