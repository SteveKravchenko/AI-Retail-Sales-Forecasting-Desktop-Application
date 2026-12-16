using RetailForecast.Core.Charts;
using RetailForecast.Core.Services;
using RetailForecast.Core.ViewModels;

namespace RetailForecast.Core.Tests;

/// <summary>
/// End-to-end tests against a running backend (set RSF_API_URL, e.g. http://127.0.0.1:8000/).
/// They exercise the same workspace/view-model code the desktop UI uses.
/// </summary>
public class LiveBackendTests
{
    private static string? ApiUrl => Environment.GetEnvironmentVariable("RSF_API_URL");

    private static string SampleCsv()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir is not null && !File.Exists(Path.Combine(dir.FullName, "sample-data", "historical_sales_data.csv")))
        {
            dir = dir.Parent;
        }

        return dir is null ? throw new InvalidOperationException("sample-data not found") : Path.Combine(dir.FullName, "sample-data", "historical_sales_data.csv");
    }

    [SkippableFact]
    public async Task Upload_train_forecast_and_export_against_the_real_service()
    {
        Skip.If(string.IsNullOrEmpty(ApiUrl), "RSF_API_URL is not set");
        using var http = new HttpClient();
        var api = new ForecastApiClient(http, new Uri(ApiUrl!));
        var settings = new AppSettings { ApiBaseUrl = ApiUrl! };
        var workspace = new Workspace(api, new InMemorySettingsStore(settings), settings);
        var status = new StatusService { AutoClearAfter = TimeSpan.Zero };
        var dialogs = new FakeDialogService();
        var navigation = new NavigationService();
        var theme = new InMemoryThemeService();
        var dashboard = new DashboardViewModel(workspace, navigation, theme, status, dialogs);
        var results = new ForecastViewModel(workspace, theme, new ForecastExporter(), new FakeShell(), status, dialogs);
        navigation.ForecastRequested += (_, n) => results.Show(n.Forecast);

        var health = await api.GetHealthAsync();
        Assert.True(health.IsHealthy, health.Database.Error);

        // Upload (CSV ingestion + GPT-2 preprocessing)
        await dashboard.UploadFileAsync(SampleCsv());
        Assert.Empty(dialogs.Errors);
        var dataset = workspace.ActiveDataset!;
        Assert.Equal("historical_sales_data.csv", dataset.OriginalFilename);
        Assert.Equal(48, dataset.MonthCount);
        Assert.Equal(6, dataset.CategoryCount);
        Assert.Equal("Jan 2025", workspace.Options.StartLabel);

        try
        {
            // Train
            await dashboard.TrainModelCommand.ExecuteAsync(null);
            Assert.Empty(dialogs.Errors);
            var model = workspace.ActiveModel!;
            Assert.Equal("prophet", model.Engine);
            Assert.InRange(model.Metrics.Mape!.Value, 0, 15);

            // 3-, 6- and 12-month forecasts
            foreach (var horizon in new[] { 3, 6, 12 })
            {
                workspace.Options.HorizonMonths = horizon;
                await dashboard.GenerateForecastCommand.ExecuteAsync(null);
                Assert.Empty(dialogs.Errors);
                Assert.Equal(horizon, results.Forecast!.Points.Count);
                Assert.Equal(new DateOnly(2025, 1, 1), results.Forecast.StartMonth);
                Assert.All(results.Forecast.Points, p => Assert.True(p.Predicted > 0));
                Assert.Equal(horizon, results.LeftRows.Count + results.RightRows.Count);
            }

            // Category forecast trains its own model automatically
            var (categoryForecast, trained) = await workspace.GenerateForecastAsync(2025, 1, 6, dataset.Categories[0]);
            Assert.True(trained);
            Assert.Equal(dataset.Categories[0], categoryForecast.Scope);

            // Export every format
            using var dir = new TempDir();
            var exporter = new ForecastExporter();
            foreach (var format in Enum.GetValues<ExportFormat>())
            {
                var path = dir.File("forecast" + ForecastExporter.Extension(format));
                exporter.Export(results.Forecast!, format, path, ChartPalette.Light);
                Assert.True(new FileInfo(path).Length > 100, format.ToString());
            }

            var history = await api.GetForecastsAsync(dataset.Id);
            Assert.True(history.Total >= 4);
        }
        finally
        {
            await workspace.DeleteDatasetAsync(dataset.Id);
        }

        await Assert.ThrowsAsync<ApiException>(() => api.GetDatasetAsync(dataset.Id));
    }
}
