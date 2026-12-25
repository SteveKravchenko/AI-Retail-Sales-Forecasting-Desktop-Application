using System.Net;
using System.Text.Json;
using System.Text.Json.Nodes;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.Tests;

public class ForecastApiClientTests
{
    private static (ForecastApiClient Api, FakeHttpHandler Handler) Create(FakeHttpHandler? handler = null)
    {
        handler ??= FakeHttpHandler.WithSampleData();
        return (new ForecastApiClient(new HttpClient(handler), new Uri("http://127.0.0.1:8000")), handler);
    }

    [Fact]
    public async Task Health_is_parsed_and_uses_root_path()
    {
        var (api, handler) = Create();

        var health = await api.GetHealthAsync();

        Assert.True(health.IsHealthy);
        Assert.Equal("1.0.0", health.Version);
        Assert.Equal("MySQL", health.Database.Engine);
        Assert.StartsWith("8.0", health.Database.Version);
        Assert.Equal("gpt2", health.Llm.Engine);
        Assert.True(health.Llm.Loaded);
        Assert.Equal("prophet", health.ForecastingEngine);
        Assert.Equal("health", handler.Requests.Single().PathAndQuery);
    }

    [Fact]
    public void Base_address_always_ends_with_slash()
    {
        var (api, _) = Create();
        api.BaseAddress = new Uri("http://localhost:9000/rsf");
        Assert.Equal("http://localhost:9000/rsf/", api.BaseAddress.AbsoluteUri);
    }

    [Fact]
    public async Task Dataset_detail_includes_mapping_and_gpt2_preprocessing()
    {
        var (api, _) = Create();

        var dataset = await api.GetDatasetAsync(1);

        Assert.Equal("historical_sales_data.csv", dataset.OriginalFilename);
        Assert.Equal(40907, dataset.RowCount);
        Assert.Equal(6, dataset.RejectedRows);
        Assert.Equal(48, dataset.MonthCount);
        Assert.Equal(new DateOnly(2021, 1, 1), dataset.DateMin);
        Assert.Equal(new DateOnly(2024, 12, 31), dataset.DateMax);
        Assert.Equal(new DateOnly(2025, 1, 1), dataset.NextForecastMonth);
        Assert.Equal("Units Sold", dataset.ColumnMapping["units"]);
        Assert.Equal(6, dataset.Categories.Count);
        Assert.True(dataset.Preprocessing.UsedGpt2);
        Assert.NotNull(dataset.Preprocessing.Categories);
        Assert.True(dataset.Preprocessing.Categories!.RawCount > dataset.Preprocessing.Categories.NormalizedCount);
        Assert.NotNull(dataset.Preprocessing.Notes);
        Assert.Contains("promotion", dataset.Preprocessing.Notes!.LabelCounts.Keys);
    }

    [Fact]
    public async Task Model_metrics_include_baseline_and_candidates()
    {
        var (api, _) = Create();

        var model = (await api.GetModelsAsync(1)).Single();

        Assert.Equal("prophet", model.Engine);
        Assert.True(model.UseLlmFeatures);
        Assert.Equal(6, model.Metrics.HoldoutMonths);
        Assert.NotNull(model.Metrics.Baseline);
        Assert.True(model.Metrics.Mape < model.Metrics.Baseline!.Mape);
        Assert.True(model.Metrics.LlmImprovementPct > 0);
        Assert.Equal(4, model.Metrics.Candidates!.Count);
        Assert.Equal("multiplicative", model.Params.SeasonalityMode);
        Assert.Contains("promo_intensity", model.Metrics.Regressors!);
    }

    [Fact]
    public async Task Forecast_detail_has_points_and_history()
    {
        var (api, _) = Create();

        var forecast = await api.GetForecastAsync(3);

        Assert.Equal(12, forecast.HorizonMonths);
        Assert.Equal(12, forecast.Points.Count);
        Assert.Equal(new DateOnly(2025, 1, 1), forecast.StartMonth);
        Assert.Equal(new DateOnly(2025, 12, 1), forecast.EndMonth);
        Assert.Equal(forecast.TotalPredicted, forecast.Points.Sum(p => p.Predicted), 0);
        Assert.All(forecast.Points, p => Assert.InRange(p.Predicted, p.Lower, p.Upper));
        Assert.NotEmpty(forecast.History);
        Assert.True(forecast.UsedLlmFeatures);
        Assert.Equal(0.8, forecast.IntervalWidth); // captured from a service that did not send interval_width
    }

    [Fact]
    public async Task Forecast_says_which_prediction_interval_its_model_used()
    {
        var json = JsonNode.Parse(Fixtures.Json("forecast_12"))!;
        json["interval_width"] = 0.95;
        var (api, _) = Create(FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "api/v1/forecasts/3", json.ToJsonString()));

        var forecast = await api.GetForecastAsync(3);

        Assert.Equal(0.95, forecast.IntervalWidth);
    }

    [Fact]
    public async Task Forecast_list_settings_and_dashboard_are_parsed()
    {
        var (api, _) = Create(FakeHttpHandler.WithSampleData().OnFixture(HttpMethod.Get, "api/v1/dashboard/summary", "dashboard"));

        var list = await api.GetForecastsAsync(limit: 5);
        var settings = await api.GetServerSettingsAsync();
        var dashboard = await api.GetDashboardSummaryAsync();

        Assert.Equal(3, list.Total);
        Assert.Equal(3, list.Items.Count);
        Assert.True(settings.LlmEnabled);
        Assert.Equal(1, dashboard.DatasetCount);
        Assert.NotNull(dashboard.LatestForecast);
    }

    [Fact]
    public async Task Requests_are_sent_as_snake_case_json()
    {
        var (api, handler) = Create();

        await api.TrainModelAsync(new TrainRequest(1, "Beverages", UseLlmFeatures: false, HoldoutMonths: 6));
        await api.CreateForecastAsync(new ForecastRequest(1, 7, 2025, 1, 6));

        var train = JsonDocument.Parse(handler.Requests[0].Body!).RootElement;
        Assert.Equal(1, train.GetProperty("dataset_id").GetInt64());
        Assert.Equal("Beverages", train.GetProperty("scope").GetString());
        Assert.False(train.GetProperty("use_llm_features").GetBoolean());
        Assert.Equal(6, train.GetProperty("holdout_months").GetInt32());
        Assert.Equal("auto", train.GetProperty("seasonality_mode").GetString());

        var forecast = JsonDocument.Parse(handler.Requests[1].Body!).RootElement;
        Assert.Equal(7, forecast.GetProperty("model_id").GetInt64());
        Assert.Equal(2025, forecast.GetProperty("start_year").GetInt32());
        Assert.Equal(1, forecast.GetProperty("start_month").GetInt32());
        Assert.Equal(6, forecast.GetProperty("horizon_months").GetInt32());
    }

    [Fact]
    public async Task Query_parameters_are_built_correctly()
    {
        var handler = FakeHttpHandler.WithSampleData()
            .OnJson(HttpMethod.Get, "api/v1/datasets/1/monthly?*", Fixtures.Json("monthly"))
            .OnFixture(HttpMethod.Get, "api/v1/models", "models");
        var (api, _) = Create(handler);

        await api.GetModelsAsync();
        await api.GetForecastsAsync(datasetId: 1, limit: 10, offset: 20);
        await api.GetMonthlySeriesAsync(1, "Snacks & Sweets");

        Assert.Contains(handler.Requests, r => r.PathAndQuery == "api/v1/models");
        Assert.Contains(handler.Requests, r => r.PathAndQuery == "api/v1/forecasts?limit=10&offset=20&dataset_id=1");
        Assert.Contains(handler.Requests, r => r.PathAndQuery == "api/v1/datasets/1/monthly?scope=Snacks%20%26%20Sweets");
    }

    [Fact]
    public async Task Upload_sends_multipart_with_file_name()
    {
        using var dir = new TempDir();
        var path = dir.File("my_sales.csv");
        await File.WriteAllTextAsync(path, "date,units\n2024-01-01,5\n");
        var (api, handler) = Create();

        var detail = await api.UploadDatasetAsync(path, "Spring data");

        Assert.Equal(1, detail.Id);
        var request = handler.Requests.Single();
        Assert.Equal(HttpMethod.Post, request.Method);
        Assert.Equal("multipart/form-data", request.ContentType);
        Assert.Contains("filename=my_sales.csv", request.Body);
        Assert.Contains("Content-Type: text/csv", request.Body);
        Assert.Contains("2024-01-01,5", request.Body);
        Assert.Contains("Spring data", request.Body);
    }

    [Fact]
    public async Task Workbooks_are_sent_as_excel_files()
    {
        using var dir = new TempDir();
        var path = dir.File("Sales 2024.xlsx");
        await File.WriteAllBytesAsync(path, new byte[] { 0x50, 0x4B, 0x03, 0x04 });
        var (api, handler) = Create();

        await api.UploadDatasetAsync(path);

        var body = handler.Requests.Single().Body!;
        Assert.Contains("Sales 2024.xlsx", body);
        Assert.Contains("Content-Type: " + ForecastApiClient.XlsxMediaType, body);
    }

    [Fact]
    public async Task Upload_of_missing_file_fails_without_request()
    {
        var (api, handler) = Create();

        var ex = await Assert.ThrowsAsync<ApiException>(() => api.UploadDatasetAsync("/no/such/file.csv"));

        Assert.Contains("File not found", ex.Message);
        Assert.Empty(handler.Requests);
    }

    [Fact]
    public async Task Not_found_error_uses_detail_text()
    {
        var handler = new FakeHttpHandler().OnFixture(HttpMethod.Get, "api/v1/forecasts/9999", "error_404", HttpStatusCode.NotFound);
        var (api, _) = Create(handler);

        var ex = await Assert.ThrowsAsync<ApiException>(() => api.GetForecastAsync(9999));

        Assert.Equal(HttpStatusCode.NotFound, ex.StatusCode);
        Assert.Equal("Forecast 9999 was not found.", ex.Message);
        Assert.False(ex.IsConnectionError);
    }

    [Fact]
    public async Task Validation_errors_are_readable()
    {
        var handler = new FakeHttpHandler().OnFixture(HttpMethod.Post, "api/v1/forecasts", "error_422", HttpStatusCode.UnprocessableEntity);
        var (api, _) = Create(handler);

        var ex = await Assert.ThrowsAsync<ApiException>(() => api.CreateForecastAsync(new ForecastRequest(1, null, 2025, 1, 5)));

        Assert.Equal("horizon_months: horizon_months must be 3 (quarter), 6 (half-year) or 12 (year)", ex.Message);
    }

    [Theory]
    [InlineData("", "The forecasting service returned 500 (Internal Server Error).")]
    [InlineData("<html>oops</html>", "The forecasting service returned 500 (Internal Server Error).")]
    [InlineData("{\"error\":\"x\"}", "The forecasting service returned 500 (Internal Server Error).")]
    [InlineData("{\"detail\":\"Database is not reachable\"}", "Database is not reachable")]
    public async Task Error_body_variants_produce_a_message(string body, string expected)
    {
        var handler = new FakeHttpHandler().On(HttpMethod.Get, "api/v1/settings", _ =>
            new HttpResponseMessage(HttpStatusCode.InternalServerError) { Content = new StringContent(body), ReasonPhrase = "Internal Server Error" });
        var (api, _) = Create(handler);

        var ex = await Assert.ThrowsAsync<ApiException>(() => api.GetServerSettingsAsync());

        Assert.Equal(expected, ex.Message);
    }

    [Fact]
    public async Task Unreachable_service_is_a_connection_error()
    {
        var (api, handler) = Create();
        handler.Offline = true;

        var ex = await Assert.ThrowsAsync<ApiException>(() => api.GetHealthAsync());

        Assert.True(ex.IsConnectionError);
        Assert.Contains("Cannot reach the forecasting service", ex.Message);
    }

    [Fact]
    public async Task Invalid_json_is_reported()
    {
        var handler = new FakeHttpHandler().OnJson(HttpMethod.Get, "api/v1/settings", "{not json");
        var (api, _) = Create(handler);

        var ex = await Assert.ThrowsAsync<ApiException>(() => api.GetServerSettingsAsync());

        Assert.StartsWith("Unexpected response", ex.Message);
    }

    [Fact]
    public async Task Delete_accepts_no_content()
    {
        var (api, handler) = Create();

        await api.DeleteForecastAsync(3);
        await api.DeleteModelAsync(1);
        await api.DeleteDatasetAsync(1);

        Assert.Equal(3, handler.Requests.Count(r => r.Method == HttpMethod.Delete));
    }
}
