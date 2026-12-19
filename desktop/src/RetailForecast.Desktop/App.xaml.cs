using System.IO;
using System.Net.Http;
using System.Threading;
using System.Windows;
using System.Windows.Threading;
using Microsoft.Extensions.DependencyInjection;
using RetailForecast.Core.Services;
using RetailForecast.Core.ViewModels;
using RetailForecast.Desktop.Services;

namespace RetailForecast.Desktop;

public partial class App : Application
{
    private const string MutexName = "Local\\RetailSalesForecasting.SingleInstance";
    private Mutex? _singleInstance;
    private ServiceProvider? _services;

    /// <summary>Command-line options (see <see cref="StartupOptions"/>).</summary>
    public static StartupOptions Options { get; private set; } = new();

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        Options = StartupOptions.Parse(e.Args);
        DispatcherUnhandledException += OnDispatcherUnhandledException;
        AppDomain.CurrentDomain.UnhandledException += (_, args) => AppLog.Error("Unhandled exception", args.ExceptionObject as Exception);
        TaskScheduler.UnobservedTaskException += (_, args) =>
        {
            AppLog.Error("Unobserved task exception", args.Exception);
            args.SetObserved();
        };

        if (!Options.AllowMultipleInstances)
        {
            _singleInstance = new Mutex(true, MutexName, out var createdNew);
            if (!createdNew)
            {
                MessageBox.Show("Retail Sales Forecasting is already running.", "Retail Sales Forecasting", MessageBoxButton.OK, MessageBoxImage.Information);
                Shutdown();
                return;
            }
        }

        AppLog.Info($"Starting Retail Sales Forecasting {AboutViewModel.AppVersion}");
        Controls.ScrollAssist.Register();
        _services = ConfigureServices(Options);
        var window = _services.GetRequiredService<MainWindow>();
        MainWindow = window;
        window.Show();
    }

    internal static ServiceProvider ConfigureServices(StartupOptions options)
    {
        var services = new ServiceCollection();
        var store = new JsonSettingsStore(options.SettingsFile);
        var settings = store.Load();
        if (options.ApiUrl is not null)
        {
            settings.ApiBaseUrl = options.ApiUrl;
        }

        if (options.Theme is { } theme)
        {
            settings.Theme = theme;
        }

        services.AddSingleton<ISettingsStore>(store);
        services.AddSingleton(settings);
        services.AddSingleton(_ => new HttpClient());
        services.AddSingleton<IForecastApiClient>(sp => new ForecastApiClient(sp.GetRequiredService<HttpClient>(), new Uri(settings.ApiBaseUrl)));
        services.AddSingleton<ISecretProtector, DpapiSecretProtector>();
        services.AddSingleton<IBackendManager>(sp => new BackendProcessManager(sp.GetRequiredService<IForecastApiClient>(), sp.GetRequiredService<ISecretProtector>()));
        services.AddSingleton<IDialogService, WpfDialogService>();
        services.AddSingleton<IShellService, ShellService>();
        services.AddSingleton<ThemeService>();
        services.AddSingleton<IThemeService>(sp => sp.GetRequiredService<ThemeService>());
        services.AddSingleton<IForecastExporter, ForecastExporter>();
        services.AddSingleton<StatusService>();
        services.AddSingleton<Workspace>();
        services.AddSingleton<NavigationService>();
        services.AddSingleton<INavigator>(sp => sp.GetRequiredService<NavigationService>());

        services.AddSingleton<DashboardViewModel>();
        services.AddSingleton<UploadViewModel>();
        services.AddSingleton<TrainModelViewModel>();
        services.AddSingleton<ForecastViewModel>();
        services.AddSingleton<HistoryViewModel>();
        services.AddSingleton<IGptModelCatalog>(_ => new GptModelCatalog());
        services.AddSingleton<SettingsViewModel>();
        services.AddSingleton<AboutViewModel>();
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<DashboardViewModel>());
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<UploadViewModel>());
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<TrainModelViewModel>());
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<ForecastViewModel>());
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<HistoryViewModel>());
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<SettingsViewModel>());
        services.AddSingleton<IPageViewModel>(sp => sp.GetRequiredService<AboutViewModel>());
        services.AddSingleton<MainViewModel>();
        services.AddSingleton<MainWindow>();
        return services.BuildServiceProvider();
    }

    protected override void OnExit(ExitEventArgs e)
    {
        try
        {
            _services?.Dispose(); // disposes MainViewModel, which stops a backend we started
        }
        catch (Exception ex)
        {
            AppLog.Error("Error during shutdown", ex);
        }

        _singleInstance?.Dispose();
        AppLog.Info($"Exited with code {e.ApplicationExitCode}");
        base.OnExit(e);
    }

    private void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        AppLog.Error("Unhandled UI exception", e.Exception);
        e.Handled = true;
        if (Options.CaptureFolder is not null)
        {
            Shutdown(2);
            return;
        }

        MessageBox.Show(
            $"An unexpected error occurred:\n\n{e.Exception.Message}\n\nDetails were written to {AppLog.LogFile}.",
            "Retail Sales Forecasting",
            MessageBoxButton.OK,
            MessageBoxImage.Error);
    }
}

/// <summary>
/// Command-line options: <c>--api-url URL</c>, <c>--theme Light|Dark</c>, <c>--settings FILE</c>, <c>--multi-instance</c>
/// and <c>--capture FOLDER</c> (render every page in both themes to PNG files and exit; used by CI).
/// </summary>
public sealed record StartupOptions
{
    public string? ApiUrl { get; init; }

    public AppTheme? Theme { get; init; }

    public string? SettingsFile { get; init; }

    public string? CaptureFolder { get; init; }

    public bool AllowMultipleInstances { get; init; }

    public static StartupOptions Parse(IReadOnlyList<string> args)
    {
        var options = new StartupOptions();
        for (var i = 0; i < args.Count; i++)
        {
            string? Next() => i + 1 < args.Count ? args[++i] : null;
            options = args[i].ToLowerInvariant() switch
            {
                "--api-url" => options with { ApiUrl = Next() },
                "--theme" => options with { Theme = Enum.TryParse<AppTheme>(Next(), true, out var t) ? t : null },
                "--settings" => options with { SettingsFile = Next() },
                "--capture" => options with { CaptureFolder = Next(), AllowMultipleInstances = true },
                "--multi-instance" => options with { AllowMultipleInstances = true },
                _ => options,
            };
        }

        if (options.CaptureFolder is not null)
        {
            Directory.CreateDirectory(options.CaptureFolder);
        }

        return options;
    }
}
