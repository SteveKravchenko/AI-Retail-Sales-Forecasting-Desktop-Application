using System.Net;
using System.Text;
using System.Text.Json;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.Tests;

/// <summary>JSON responses captured from a real backend run (MySQL + GPT-2 + Prophet).</summary>
public static class Fixtures
{
    public static string Json(string name) => File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Fixtures", name + ".json"));

    public static T Load<T>(string name) =>
        JsonSerializer.Deserialize<T>(Json(name), ForecastApiClient.JsonOptions) ?? throw new InvalidOperationException(name);

    public static ForecastDetail Forecast12 => Load<ForecastDetail>("forecast_12");

    public static ForecastDetail Forecast3 => Load<ForecastDetail>("forecast_3");

    /// <summary>The service's answer for sales that stop on 10 January 2025, forecast from January.</summary>
    public static ForecastDetail ForecastAfterUnfinishedMonth => Load<ForecastDetail>("forecast_unfinished_month");

    public static DatasetDetail Dataset => Load<DatasetDetail>("dataset_detail");

    public static ModelSummary Model => Load<IReadOnlyList<ModelSummary>>("models")[0];
}

public sealed record RecordedRequest(HttpMethod Method, string PathAndQuery, string? Body, string? ContentType);

/// <summary>An HttpMessageHandler that serves canned responses keyed by "METHOD path".</summary>
public sealed class FakeHttpHandler : HttpMessageHandler
{
    private readonly List<(HttpMethod Method, string Path, Func<HttpRequestMessage, HttpResponseMessage> Respond)> _routes = [];

    public List<RecordedRequest> Requests { get; } = [];

    public bool Offline { get; set; }

    public FakeHttpHandler On(HttpMethod method, string path, Func<HttpRequestMessage, HttpResponseMessage> respond)
    {
        _routes.Insert(0, (method, path, respond));
        return this;
    }

    public FakeHttpHandler OnJson(HttpMethod method, string path, string json, HttpStatusCode status = HttpStatusCode.OK) =>
        On(method, path, _ => Response(json, status));

    public FakeHttpHandler OnFixture(HttpMethod method, string path, string fixture, HttpStatusCode status = HttpStatusCode.OK) =>
        OnJson(method, path, Fixtures.Json(fixture), status);

    public static HttpResponseMessage Response(string json, HttpStatusCode status = HttpStatusCode.OK) =>
        new(status) { Content = new StringContent(json, Encoding.UTF8, "application/json") };

    public int Count(HttpMethod method, string pathPrefix) =>
        Requests.Count(r => r.Method == method && r.PathAndQuery.StartsWith(pathPrefix, StringComparison.Ordinal));

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var body = request.Content is null ? null : await request.Content.ReadAsStringAsync(cancellationToken);
        var path = request.RequestUri!.PathAndQuery.TrimStart('/');
        Requests.Add(new RecordedRequest(request.Method, path, body, request.Content?.Headers.ContentType?.MediaType));
        if (Offline)
        {
            throw new HttpRequestException("Connection refused");
        }

        foreach (var (method, routePath, respond) in _routes)
        {
            var matches = routePath.EndsWith('*')
                ? path.StartsWith(routePath[..^1], StringComparison.Ordinal)
                : string.Equals(path, routePath, StringComparison.Ordinal);
            if (method == request.Method && matches)
            {
                return respond(request);
            }
        }

        return Response($"{{\"detail\":\"No fake route for {request.Method} {path}\"}}", HttpStatusCode.NotFound);
    }

    /// <summary>Routes for a backend that holds the captured sample dataset, model and forecasts.</summary>
    public static FakeHttpHandler WithSampleData() => new FakeHttpHandler()
        .OnFixture(HttpMethod.Get, "health", "health")
        .OnFixture(HttpMethod.Get, "api/v1/settings", "settings")
        .OnFixture(HttpMethod.Put, "api/v1/settings", "settings")
        .OnFixture(HttpMethod.Get, "api/v1/datasets", "datasets")
        .OnFixture(HttpMethod.Get, "api/v1/datasets/1", "dataset_detail")
        .OnFixture(HttpMethod.Post, "api/v1/datasets", "dataset_detail")
        .OnFixture(HttpMethod.Get, "api/v1/models?dataset_id=1", "models")
        .OnJson(HttpMethod.Post, "api/v1/models/train", ModelJson())
        .OnFixture(HttpMethod.Post, "api/v1/forecasts", "forecast_12")
        .OnFixture(HttpMethod.Get, "api/v1/forecasts?*", "forecasts")
        .OnFixture(HttpMethod.Get, "api/v1/forecasts/3", "forecast_12")
        .OnFixture(HttpMethod.Get, "api/v1/forecasts/1", "forecast_3")
        .On(HttpMethod.Delete, "api/v1/forecasts/*", _ => new HttpResponseMessage(HttpStatusCode.NoContent))
        .On(HttpMethod.Delete, "api/v1/models/*", _ => new HttpResponseMessage(HttpStatusCode.NoContent))
        .On(HttpMethod.Delete, "api/v1/datasets/*", _ => new HttpResponseMessage(HttpStatusCode.NoContent));

    public static string ModelJson()
    {
        using var doc = JsonDocument.Parse(Fixtures.Json("models"));
        return doc.RootElement[0].GetRawText();
    }
}

public sealed class FakeDialogService : IDialogService
{
    public string? NextOpenFile { get; set; }

    public string? NextSaveFile { get; set; }

    public bool ConfirmResult { get; set; } = true;

    public List<string> Errors { get; } = [];

    public List<string> Infos { get; } = [];

    public List<string> Confirmations { get; } = [];

    public string? OpenCsvFile(string? initialFolder = null) => NextOpenFile;

    public string? OpenFile(string title, string filter, string? initialFolder = null) => NextOpenFile;

    public string? SaveFile(string defaultFileName, string filter, string? initialFolder = null) => NextSaveFile;

    public bool Confirm(string title, string message)
    {
        Confirmations.Add(message);
        return ConfirmResult;
    }

    public void ShowError(string title, string message) => Errors.Add(message);

    public void ShowInfo(string title, string message) => Infos.Add(message);
}

public sealed class FakeShell : IShellService
{
    public List<string> Opened { get; } = [];

    public void Open(string path) => Opened.Add(path);
}

public sealed class FakeBackend : IBackendManager
{
    public BackendStartResult Result { get; set; } = new(BackendState.AlreadyRunning, "Connected");

    public int StartCalls { get; private set; }

    public int RestartCalls { get; private set; }

    public bool Stopped { get; private set; }

    public bool IsManaged => false;

    public string BackendLogFile => "backend-console.log";

    public Task<BackendStartResult> EnsureRunningAsync(AppSettings settings, CancellationToken ct = default)
    {
        StartCalls++;
        return Task.FromResult(Result);
    }

    public Task<BackendStartResult> RestartAsync(AppSettings settings, CancellationToken ct = default)
    {
        RestartCalls++;
        return Task.FromResult(Result);
    }

    public void Stop() => Stopped = true;
}

public sealed class InMemorySettingsStore(AppSettings? initial = null) : ISettingsStore
{
    public AppSettings Stored { get; private set; } = initial ?? new AppSettings();

    public int Saves { get; private set; }

    public string? LoadProblem { get; set; }

    public AppSettings Load() => Stored;

    public void Save(AppSettings settings)
    {
        Saves++;
        Stored = settings;
    }
}

/// <summary>Creates and deletes a temporary directory.</summary>
public sealed class TempDir : IDisposable
{
    public TempDir()
    {
        Path = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "rsf-tests-" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(Path);
    }

    public string Path { get; }

    public string File(string name) => System.IO.Path.Combine(Path, name);

    public void Dispose()
    {
        try
        {
            Directory.Delete(Path, recursive: true);
        }
        catch (IOException)
        {
        }
    }
}

/// <summary>Model list without a server: returns <see cref="Models"/> or fails with <see cref="Error"/>.</summary>
public sealed class FakeGptCatalog : IGptModelCatalog
{
    public IReadOnlyList<string> Models { get; set; } = [];

    public string? Error { get; set; }

    public List<(string BaseUrl, string? ApiKey)> Calls { get; } = [];

    public Task<IReadOnlyList<string>> ListModelsAsync(string baseUrl, string? apiKey, CancellationToken ct = default)
    {
        Calls.Add((baseUrl, apiKey));
        return Error is null ? Task.FromResult(Models) : Task.FromException<IReadOnlyList<string>>(new GptCatalogException(Error));
    }
}
