using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Serialization;
using RetailForecast.Core.Models;

namespace RetailForecast.Core.Services;

/// <summary>Error returned by (or while reaching) the forecasting service.</summary>
public sealed class ApiException : Exception
{
    public ApiException(string message, HttpStatusCode? statusCode = null, Exception? inner = null)
        : base(message, inner)
    {
        StatusCode = statusCode;
    }

    public HttpStatusCode? StatusCode { get; }

    /// <summary>True when the service could not be reached at all.</summary>
    public bool IsConnectionError => StatusCode is null;
}

public interface IForecastApiClient
{
    Uri BaseAddress { get; set; }

    Task<HealthResponse> GetHealthAsync(CancellationToken ct = default);

    Task<DatasetDetail> UploadDatasetAsync(string filePath, string? name = null, CancellationToken ct = default);

    Task<IReadOnlyList<DatasetSummary>> GetDatasetsAsync(CancellationToken ct = default);

    Task<DatasetDetail> GetDatasetAsync(long id, CancellationToken ct = default);

    Task<MonthlySeries> GetMonthlySeriesAsync(long datasetId, string scope = "", CancellationToken ct = default);

    Task DeleteDatasetAsync(long id, CancellationToken ct = default);

    Task<ModelSummary> TrainModelAsync(TrainRequest request, CancellationToken ct = default);

    Task<IReadOnlyList<ModelSummary>> GetModelsAsync(long? datasetId = null, CancellationToken ct = default);

    Task DeleteModelAsync(long id, CancellationToken ct = default);

    Task<ForecastDetail> CreateForecastAsync(ForecastRequest request, CancellationToken ct = default);

    Task<ForecastList> GetForecastsAsync(long? datasetId = null, int limit = 200, int offset = 0, CancellationToken ct = default);

    Task<ForecastDetail> GetForecastAsync(long id, CancellationToken ct = default);

    Task DeleteForecastAsync(long id, CancellationToken ct = default);

    Task<ServerSettings> GetServerSettingsAsync(CancellationToken ct = default);

    Task<ServerSettings> UpdateServerSettingsAsync(ServerSettings settings, CancellationToken ct = default);

    Task<DashboardSummary> GetDashboardSummaryAsync(CancellationToken ct = default);
}

public sealed class ForecastApiClient : IForecastApiClient
{
    public const string XlsxMediaType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

    public static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        DictionaryKeyPolicy = null,
        PropertyNameCaseInsensitive = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.Never,
        NumberHandling = JsonNumberHandling.AllowReadingFromString,
    };

    private const string ApiPrefix = "api/v1/";
    private readonly HttpClient _http;

    public ForecastApiClient(HttpClient httpClient, Uri baseAddress)
    {
        _http = httpClient;
        if (_http.Timeout == TimeSpan.FromSeconds(100))
        {
            _http.Timeout = TimeSpan.FromMinutes(10); // training large datasets can take a while
        }

        BaseAddress = baseAddress;
    }

    private Uri _baseAddress = new("http://127.0.0.1:8000/");

    public Uri BaseAddress
    {
        get => _baseAddress;
        set => _baseAddress = value.AbsoluteUri.EndsWith('/') ? value : new Uri(value.AbsoluteUri + "/");
    }

    public Task<HealthResponse> GetHealthAsync(CancellationToken ct = default) =>
        SendAsync<HealthResponse>(HttpMethod.Get, "health", null, ct, apiPrefix: false);

    public async Task<DatasetDetail> UploadDatasetAsync(string filePath, string? name = null, CancellationToken ct = default)
    {
        if (!File.Exists(filePath))
        {
            throw new ApiException($"File not found: {filePath}", HttpStatusCode.BadRequest);
        }

        await using var stream = File.OpenRead(filePath);
        using var content = new MultipartFormDataContent();
        var file = new StreamContent(stream);
        file.Headers.ContentType = new MediaTypeHeaderValue(
            filePath.EndsWith(".xlsx", StringComparison.OrdinalIgnoreCase) ? XlsxMediaType : "text/csv");
        content.Add(file, "file", Path.GetFileName(filePath));
        if (!string.IsNullOrWhiteSpace(name))
        {
            content.Add(new StringContent(name), "name");
        }

        return await SendAsync<DatasetDetail>(HttpMethod.Post, "datasets", content, ct);
    }

    public Task<IReadOnlyList<DatasetSummary>> GetDatasetsAsync(CancellationToken ct = default) =>
        SendAsync<IReadOnlyList<DatasetSummary>>(HttpMethod.Get, "datasets", null, ct);

    public Task<DatasetDetail> GetDatasetAsync(long id, CancellationToken ct = default) =>
        SendAsync<DatasetDetail>(HttpMethod.Get, $"datasets/{id}", null, ct);

    public Task<MonthlySeries> GetMonthlySeriesAsync(long datasetId, string scope = "", CancellationToken ct = default) =>
        SendAsync<MonthlySeries>(HttpMethod.Get, $"datasets/{datasetId}/monthly?scope={Uri.EscapeDataString(scope)}", null, ct);

    public Task DeleteDatasetAsync(long id, CancellationToken ct = default) =>
        SendAsync<object?>(HttpMethod.Delete, $"datasets/{id}", null, ct);

    public Task<ModelSummary> TrainModelAsync(TrainRequest request, CancellationToken ct = default) =>
        SendAsync<ModelSummary>(HttpMethod.Post, "models/train", JsonContent.Create(request, options: JsonOptions), ct);

    public Task<IReadOnlyList<ModelSummary>> GetModelsAsync(long? datasetId = null, CancellationToken ct = default) =>
        SendAsync<IReadOnlyList<ModelSummary>>(
            HttpMethod.Get, datasetId is null ? "models" : $"models?dataset_id={datasetId}", null, ct);

    public Task DeleteModelAsync(long id, CancellationToken ct = default) =>
        SendAsync<object?>(HttpMethod.Delete, $"models/{id}", null, ct);

    public Task<ForecastDetail> CreateForecastAsync(ForecastRequest request, CancellationToken ct = default) =>
        SendAsync<ForecastDetail>(HttpMethod.Post, "forecasts", JsonContent.Create(request, options: JsonOptions), ct);

    public Task<ForecastList> GetForecastsAsync(long? datasetId = null, int limit = 200, int offset = 0, CancellationToken ct = default)
    {
        var query = $"forecasts?limit={limit}&offset={offset}" + (datasetId is null ? string.Empty : $"&dataset_id={datasetId}");
        return SendAsync<ForecastList>(HttpMethod.Get, query, null, ct);
    }

    public Task<ForecastDetail> GetForecastAsync(long id, CancellationToken ct = default) =>
        SendAsync<ForecastDetail>(HttpMethod.Get, $"forecasts/{id}", null, ct);

    public Task DeleteForecastAsync(long id, CancellationToken ct = default) =>
        SendAsync<object?>(HttpMethod.Delete, $"forecasts/{id}", null, ct);

    public Task<ServerSettings> GetServerSettingsAsync(CancellationToken ct = default) =>
        SendAsync<ServerSettings>(HttpMethod.Get, "settings", null, ct);

    public Task<ServerSettings> UpdateServerSettingsAsync(ServerSettings settings, CancellationToken ct = default) =>
        SendAsync<ServerSettings>(HttpMethod.Put, "settings", JsonContent.Create(settings, options: JsonOptions), ct);

    public Task<DashboardSummary> GetDashboardSummaryAsync(CancellationToken ct = default) =>
        SendAsync<DashboardSummary>(HttpMethod.Get, "dashboard/summary", null, ct);

    private async Task<T> SendAsync<T>(HttpMethod method, string path, HttpContent? content, CancellationToken ct, bool apiPrefix = true)
    {
        var uri = new Uri(BaseAddress, (apiPrefix ? ApiPrefix : string.Empty) + path);
        using var request = new HttpRequestMessage(method, uri) { Content = content };
        HttpResponseMessage response;
        try
        {
            response = await _http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct).ConfigureAwait(false);
        }
        catch (HttpRequestException ex)
        {
            throw new ApiException(
                $"Cannot reach the forecasting service at {BaseAddress}. Make sure the backend is running (Settings → Backend).",
                null,
                ex);
        }
        catch (TaskCanceledException ex) when (!ct.IsCancellationRequested)
        {
            throw new ApiException($"The forecasting service at {BaseAddress} did not respond in time.", null, ex);
        }

        using (response)
        {
            if (!response.IsSuccessStatusCode)
            {
                var detail = await ReadErrorDetailAsync(response, ct).ConfigureAwait(false);
                throw new ApiException(detail, response.StatusCode);
            }

            if (response.StatusCode == HttpStatusCode.NoContent || typeof(T) == typeof(object))
            {
                return default!;
            }

            try
            {
                var result = await response.Content.ReadFromJsonAsync<T>(JsonOptions, ct).ConfigureAwait(false);
                return result ?? throw new ApiException("The forecasting service returned an empty response.", response.StatusCode);
            }
            catch (JsonException ex)
            {
                throw new ApiException($"Unexpected response from the forecasting service: {ex.Message}", response.StatusCode, ex);
            }
        }
    }

    internal static async Task<string> ReadErrorDetailAsync(HttpResponseMessage response, CancellationToken ct)
    {
        var fallback = $"The forecasting service returned {(int)response.StatusCode} ({response.ReasonPhrase}).";
        string body;
        try
        {
            body = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        }
        catch (Exception)
        {
            return fallback;
        }

        if (string.IsNullOrWhiteSpace(body))
        {
            return fallback;
        }

        try
        {
            using var doc = JsonDocument.Parse(body);
            if (!doc.RootElement.TryGetProperty("detail", out var detail))
            {
                return fallback;
            }

            if (detail.ValueKind == JsonValueKind.String)
            {
                return detail.GetString() ?? fallback;
            }

            if (detail.ValueKind == JsonValueKind.Array)
            {
                // FastAPI validation errors: [{"loc": [...], "msg": "...", "type": "..."}]
                var messages = detail.EnumerateArray()
                    .Select(e =>
                    {
                        var msg = e.TryGetProperty("msg", out var m) ? m.GetString() : null;
                        if (msg is not null && msg.StartsWith("Value error, ", StringComparison.Ordinal))
                        {
                            msg = msg["Value error, ".Length..];
                        }

                        var field = e.TryGetProperty("loc", out var loc) && loc.ValueKind == JsonValueKind.Array
                            ? loc.EnumerateArray().LastOrDefault().ToString()
                            : null;
                        return string.IsNullOrEmpty(field) ? msg : $"{field}: {msg}";
                    })
                    .Where(m => !string.IsNullOrWhiteSpace(m));
                var joined = string.Join("; ", messages);
                return string.IsNullOrWhiteSpace(joined) ? fallback : joined;
            }
        }
        catch (JsonException)
        {
            // not JSON - fall through
        }

        return fallback;
    }
}
