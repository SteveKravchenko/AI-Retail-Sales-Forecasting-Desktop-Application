using System.Reflection;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.ViewModels;

public sealed record AboutItem(string Label, string Value);

/// <summary>About page: versions of the desktop app, the service and its components.</summary>
public sealed partial class AboutViewModel : PageViewModel
{
    private readonly IShellService _shell;
    private readonly IBackendManager _backend;

    public AboutViewModel(Workspace workspace, IShellService shell, IBackendManager backend, StatusService status, IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _shell = shell;
        _backend = backend;
        Refresh();
    }

    public override PageKey Key => PageKey.About;

    public override string Title => "About";

    public Workspace Workspace { get; }

    public static string AppVersion { get; } = ReadVersion();

    public string VersionText => $"Version {AppVersion}";

    public string Description =>
        "A desktop forecasting tool for retail buyers. Upload historical sales as a CSV file, let a GPT model clean the data "
        + "(category normalization and promotion/disruption/holiday detection from free-text notes), train a Prophet model "
        + "and generate 3-, 6- or 12-month sales forecasts that can be exported to CSV, Excel, PNG or PDF. "
        + "GPT-2 is built in and works offline; a newer GPT model can be used through the OpenAI API or run on this "
        + "computer as gpt-oss (Settings, GPT preprocessing).";

    [ObservableProperty]
    private IReadOnlyList<AboutItem> _components = [];

    public override async Task OnNavigatedToAsync()
    {
        try
        {
            Workspace.Health = await Workspace.Api.GetHealthAsync();
        }
        catch (ApiException)
        {
            // Shown as "not reachable" below.
        }

        Refresh();
    }

    private void Refresh()
    {
        var h = Workspace.Health;
        Components =
        [
            new("Desktop application", $"{AppVersion} (.NET {Environment.Version})"),
            new("Forecasting service", h is null ? "not reachable" : $"{h.Version} at {Workspace.Settings.ApiBaseUrl}"),
            new("Forecasting engine", h is null ? "–" : h.ProphetVersion is null ? h.ForecastingEngine : $"Prophet {h.ProphetVersion}"),
            new("Preprocessing", h is null ? "–" : SettingsViewModel.LlmLabel(h.Llm)),
            new("Database", h is null ? "–" : h.Database.Connected ? $"MySQL {h.Database.Version}" : $"not connected ({h.Database.Error})"),
            new("Desktop log", AppLog.LogFile),
            new("Service log", _backend.BackendLogFile),
        ];
    }

    [RelayCommand]
    private void OpenLogFolder()
    {
        Directory.CreateDirectory(AppLog.LogDirectory);
        _shell.Open(AppLog.LogDirectory);
    }

    private static string ReadVersion()
    {
        var assembly = typeof(AboutViewModel).Assembly;
        var info = assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion;
        if (!string.IsNullOrEmpty(info))
        {
            var plus = info.IndexOf('+', StringComparison.Ordinal);
            return plus > 0 ? info[..plus] : info;
        }

        return assembly.GetName().Version?.ToString(3) ?? "1.1.0";
    }
}
