using RetailForecast.Core.Services;
using RetailForecast.Core.ViewModels;

namespace RetailForecast.Core.Tests;

/// <summary>Everything a view model needs, wired to a fake HTTP backend.</summary>
public sealed class TestHost : IDisposable
{
    static TestHost()
    {
        AppLog.LogDirectory = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "rsf-tests-logs");
    }

    public TestHost(FakeHttpHandler? handler = null, AppSettings? settings = null)
    {
        Handler = handler ?? FakeHttpHandler.WithSampleData();
        Http = new HttpClient(Handler);
        Api = new ForecastApiClient(Http, new Uri("http://127.0.0.1:8000/"));
        Settings = settings ?? new AppSettings();
        Store = new InMemorySettingsStore(Settings);
        Workspace = new Workspace(Api, Store, Settings);
        Status = new StatusService { AutoClearAfter = TimeSpan.Zero };
    }

    public FakeHttpHandler Handler { get; }

    public HttpClient Http { get; }

    public ForecastApiClient Api { get; }

    public AppSettings Settings { get; }

    public InMemorySettingsStore Store { get; }

    public Workspace Workspace { get; }

    public StatusService Status { get; }

    public FakeDialogService Dialogs { get; } = new();

    public FakeShell Shell { get; } = new();

    public FakeBackend Backend { get; } = new();

    public InMemoryThemeService Theme { get; } = new();

    public NavigationService Navigation { get; } = new();

    public void Dispose() => Http.Dispose();
}
