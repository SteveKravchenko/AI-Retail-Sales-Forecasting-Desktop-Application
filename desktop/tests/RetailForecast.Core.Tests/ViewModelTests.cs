using System.Net;
using System.Text.Json;
using System.Text.Json.Nodes;
using RetailForecast.Core.Charts;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;
using RetailForecast.Core.ViewModels;

namespace RetailForecast.Core.Tests;

public class ForecastOptionsTests
{
    [Fact]
    public void Defaults_to_month_after_history()
    {
        var options = new ForecastOptions();
        options.SetDefaultsFrom(new DateOnly(2024, 12, 31));

        Assert.Equal(2025, options.StartYear);
        Assert.Equal(1, options.StartMonth);
        Assert.Equal("Jan 2025", options.StartLabel);
        Assert.Contains(2025, options.Years);
        Assert.Contains(2023, options.Years);
    }

    [Fact]
    public void Defaults_to_the_month_it_is_given()
    {
        var options = new ForecastOptions();
        options.SetDefaultStart(new DateOnly(2025, 1, 10));

        Assert.Equal(new DateOnly(2025, 1, 1), options.StartMonthDate);
        Assert.Equal("Jan 2025", options.StartLabel);
        Assert.Contains(2023, options.Years);
        Assert.Contains(2028, options.Years);
    }

    [Fact]
    public void Setting_a_date_outside_the_year_list_adds_it_in_order()
    {
        var options = new ForecastOptions();
        options.StartMonthDate = new DateOnly(2040, 5, 1);

        Assert.Equal(2040, options.Years[^1]);
        Assert.Equal(5, options.StartMonth);

        options.StartMonthDate = new DateOnly(1999, 2, 1);
        Assert.Equal(1999, options.Years[0]);
        Assert.Equal(options.Years.OrderBy(y => y), options.Years);
    }

    [Fact]
    public void Exposes_the_three_horizons_and_twelve_months()
    {
        var options = new ForecastOptions();
        Assert.Equal([3, 6, 12], options.Horizons.Select(h => h.Value));
        Assert.Equal(12, options.Months.Count);
        Assert.Equal("January", options.Months[0].Label);
    }
}

public class WorkspaceTests
{
    [Fact]
    public async Task Refresh_activates_the_remembered_dataset_and_latest_model()
    {
        using var host = new TestHost(settings: new AppSettings { ActiveDatasetId = 1 });

        await host.Workspace.RefreshDatasetsAsync();

        Assert.Single(host.Workspace.Datasets);
        Assert.Equal(1, host.Workspace.ActiveDataset!.Id);
        Assert.Equal(1, host.Workspace.ActiveModel!.Id);
        Assert.Equal(2025, host.Workspace.Options.StartYear);
        Assert.Equal(1, host.Workspace.Options.StartMonth);
        Assert.Equal(1, host.Store.Stored.ActiveDatasetId);
    }

    [Theory]
    [InlineData(true, 1)] // the service says January still needs a forecast: its sales stop on 10 January
    [InlineData(false, 2)] // an older service does not say, so the month after the last sale is used
    public async Task Default_start_is_the_first_month_that_still_needs_a_forecast(bool serviceNamesIt, int month)
    {
        var detail = JsonNode.Parse(Fixtures.Json("dataset_detail"))!.AsObject();
        detail["date_max"] = "2025-01-10";
        if (!serviceNamesIt)
        {
            detail.Remove("next_forecast_month");
        }

        var handler = FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "api/v1/datasets/1", detail.ToJsonString());
        using var host = new TestHost(handler, new AppSettings { ActiveDatasetId = 1 });

        await host.Workspace.RefreshDatasetsAsync();

        Assert.Equal(new DateOnly(2025, month, 1), host.Workspace.Options.StartMonthDate);
    }

    [Fact]
    public async Task Empty_backend_clears_the_workspace()
    {
        var handler = FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "api/v1/datasets", "[]");
        using var host = new TestHost(handler);

        await host.Workspace.RefreshDatasetsAsync();

        Assert.Empty(host.Workspace.Datasets);
        Assert.Null(host.Workspace.ActiveDataset);
        Assert.Null(host.Workspace.ActiveModel);
    }

    [Fact]
    public async Task Forecast_trains_a_model_first_when_none_exists()
    {
        var handler = FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "api/v1/models?dataset_id=1", "[]");
        using var host = new TestHost(handler);
        await host.Workspace.RefreshDatasetsAsync();
        var raised = 0;
        host.Workspace.ForecastsChanged += (_, _) => raised++;

        var (forecast, trained) = await host.Workspace.GenerateForecastAsync(2025, 1, 12);

        Assert.True(trained);
        Assert.Equal(12, forecast.Points.Count);
        Assert.Equal(1, handler.Count(HttpMethod.Post, "api/v1/models/train"));
        Assert.Equal(1, raised);
        var body = JsonDocument.Parse(handler.Requests.Last(r => r.Method == HttpMethod.Post).Body!).RootElement;
        Assert.Equal(1, body.GetProperty("model_id").GetInt64());
        Assert.Equal(12, body.GetProperty("horizon_months").GetInt32());
    }

    [Fact]
    public async Task Forecast_reuses_the_existing_model()
    {
        using var host = new TestHost();
        await host.Workspace.RefreshDatasetsAsync();

        var (_, trained) = await host.Workspace.GenerateForecastAsync(2025, 1, 3);

        Assert.False(trained);
        Assert.Equal(0, host.Handler.Count(HttpMethod.Post, "api/v1/models/train"));
    }

    [Fact]
    public async Task Forecast_without_dataset_is_refused()
    {
        using var host = new TestHost();
        await Assert.ThrowsAsync<InvalidOperationException>(() => host.Workspace.GenerateForecastAsync(2025, 1, 3));
    }

    [Fact]
    public async Task Deleting_the_active_dataset_resets_it()
    {
        using var host = new TestHost();
        await host.Workspace.RefreshDatasetsAsync();
        host.Handler.OnJson(HttpMethod.Get, "api/v1/datasets", "[]");

        await host.Workspace.DeleteDatasetAsync(1);

        Assert.Null(host.Workspace.ActiveDataset);
        Assert.Null(host.Settings.ActiveDatasetId);
    }
}

public class DashboardViewModelTests
{
    private static DashboardViewModel Create(TestHost host) =>
        new(host.Workspace, host.Navigation, host.Theme, host.Status, host.Dialogs);

    [Fact]
    public async Task Upload_shows_the_file_row()
    {
        using var host = new TestHost(FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "api/v1/datasets", "[]"));
        var vm = Create(host);
        Assert.False(vm.HasDataset);
        Assert.Contains("Upload a CSV", vm.ModelStatusText);

        using var dir = new TempDir();
        var csv = dir.File("historical_sales_data.csv");
        File.WriteAllText(csv, "Order Date,Units Sold\n01/01/2024,3\n");
        host.Handler.OnFixture(HttpMethod.Get, "api/v1/datasets", "datasets");

        await vm.UploadFileAsync(csv);

        Assert.True(vm.HasDataset);
        Assert.Equal("historical_sales_data.csv", vm.FileName);
        Assert.Equal("2.07 MB", vm.FileSizeText);
        Assert.Contains("40,907 rows", vm.FileDetailsText);
        Assert.Contains("hold-out accuracy 97.4%", vm.ModelStatusText);
        Assert.Equal(StatusKind.Success, host.Status.MessageKind);
        Assert.Contains("2 warning(s)", host.Status.Message);
        Assert.Equal(dir.Path, host.Settings.LastOpenFolder);
    }

    [Theory]
    [InlineData("sales.csv", true)]
    [InlineData("SALES.CSV", true)]
    [InlineData("sales.tsv", true)]
    [InlineData("sales.txt", true)]
    [InlineData("Sales 2024.xlsx", true)]
    [InlineData("SALES.XLSX", true)]
    [InlineData("sales.xls", false)]
    [InlineData("sales.pdf", false)]
    [InlineData("sales", false)]
    public void Sales_files_and_workbooks_are_accepted(string name, bool expected) => Assert.Equal(expected, DashboardViewModel.IsSupportedFile(name));

    [Fact]
    public async Task Unsupported_file_shows_an_error_without_uploading()
    {
        using var host = new TestHost();
        var vm = Create(host);

        await vm.UploadFileAsync("/tmp/report.xls");

        var message = Assert.Single(host.Dialogs.Errors);
        foreach (var extension in DashboardViewModel.SupportedExtensions)
        {
            Assert.Contains(extension, message);
        }

        Assert.Equal(0, host.Handler.Count(HttpMethod.Post, "api/v1/datasets"));
    }

    [Fact]
    public async Task Upload_errors_from_the_service_are_shown()
    {
        var handler = FakeHttpHandler.WithSampleData()
            .OnJson(HttpMethod.Post, "api/v1/datasets", "{\"detail\":\"No date column could be found.\"}", HttpStatusCode.UnprocessableEntity);
        using var host = new TestHost(handler);
        var vm = Create(host);
        using var dir = new TempDir();
        var csv = dir.File("bad.csv");
        File.WriteAllText(csv, "a,b\n1,2\n");

        await vm.UploadFileAsync(csv);

        Assert.Equal("No date column could be found.", host.Dialogs.Errors.Single());
        Assert.Equal(StatusKind.Error, host.Status.MessageKind);
        Assert.False(host.Status.IsBusy);
    }

    [Fact]
    public async Task Generate_forecast_navigates_to_results()
    {
        using var host = new TestHost();
        await host.Workspace.RefreshDatasetsAsync();
        var vm = Create(host);
        ForecastNavigation? shown = null;
        host.Navigation.ForecastRequested += (_, n) => shown = n;
        host.Workspace.Options.HorizonMonths = 12;

        await vm.GenerateForecastCommand.ExecuteAsync(null);

        Assert.NotNull(shown);
        Assert.Equal(12, shown!.Forecast.HorizonMonths);
        Assert.Equal(PageKey.GenerateForecast, shown.Highlight);
        Assert.Equal("Forecast generated successfully", host.Status.Message);
    }

    [Fact]
    public async Task Actions_without_dataset_explain_what_to_do()
    {
        using var host = new TestHost();
        var vm = Create(host);

        await vm.TrainModelCommand.ExecuteAsync(null);
        await vm.GenerateForecastCommand.ExecuteAsync(null);

        Assert.Equal(2, host.Dialogs.Infos.Count);
        Assert.Empty(host.Handler.Requests);
    }

    [Fact]
    public async Task Browse_uses_the_dialog_and_cancel_does_nothing()
    {
        using var host = new TestHost();
        var vm = Create(host);
        host.Dialogs.NextOpenFile = null;

        await vm.BrowseCommand.ExecuteAsync(null);

        Assert.Empty(host.Handler.Requests);
    }

    [Fact]
    public void Theme_toggle_is_saved()
    {
        using var host = new TestHost();
        var vm = Create(host);

        vm.ToggleThemeCommand.Execute(null);

        Assert.True(vm.IsDarkTheme);
        Assert.Equal(AppTheme.Dark, host.Store.Stored.Theme);
    }

    [Fact]
    public async Task Remove_dataset_asks_first()
    {
        using var host = new TestHost();
        await host.Workspace.RefreshDatasetsAsync();
        var vm = Create(host);
        host.Dialogs.ConfirmResult = false;

        await vm.RemoveDatasetCommand.ExecuteAsync(null);

        Assert.Equal(0, host.Handler.Count(HttpMethod.Delete, "api/v1/datasets"));
        Assert.Single(host.Dialogs.Confirmations);
    }
}

public class UploadViewModelTests
{
    [Fact]
    public async Task Shows_mapping_labels_and_category_merges()
    {
        using var host = new TestHost();
        var dashboard = new DashboardViewModel(host.Workspace, host.Navigation, host.Theme, host.Status, host.Dialogs);
        var vm = new UploadViewModel(host.Workspace, dashboard, host.Status, host.Dialogs);

        await vm.OnNavigatedToAsync();

        Assert.NotNull(vm.Detail);
        Assert.Equal("Date", vm.MappingRows[0].Field);
        Assert.Contains(vm.MappingRows, m => m.Field == "Units sold" && m.Column == "Units Sold" && m.Method == "Header name");
        Assert.Equal(["Promotion", "Disruption", "Holiday", "Other"], vm.NoteLabels.Select(l => l.Label));
        Assert.True(vm.NoteLabels[0].Count > 0);
        Assert.Contains(vm.CategoryMerges, m => m.Canonical == "Electronics" && m.Variants.Contains("ELEC.", StringComparison.Ordinal));
        Assert.Contains("40,907 valid rows", vm.SummaryText);
        Assert.Equal(2, vm.Warnings.Count);
        Assert.Contains("GPT-2", vm.PreprocessingText);
    }

    [Fact]
    public async Task Names_the_gpt_model_that_preprocessed_the_file()
    {
        var detail = Fixtures.Json("dataset_detail")
            .Replace("\"engine\":\"gpt2\"", "\"engine\":\"gpt\",\"model\":\"gpt-oss:20b\"", StringComparison.Ordinal)
            .Replace("\"units\":\"synonym\"", "\"units\":\"gpt\"", StringComparison.Ordinal);
        using var host = new TestHost(FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "api/v1/datasets/1", detail));
        var dashboard = new DashboardViewModel(host.Workspace, host.Navigation, host.Theme, host.Status, host.Dialogs);
        var vm = new UploadViewModel(host.Workspace, dashboard, host.Status, host.Dialogs);

        await vm.OnNavigatedToAsync();

        Assert.Equal("Preprocessed with the GPT model gpt-oss:20b and the retail lexicon.", vm.PreprocessingText);
        Assert.Contains(vm.MappingRows, m => m.Field == "Units sold" && m.Method == "GPT semantic match");
        Assert.Contains(vm.MappingRows, m => m.Field == "Date" && m.Method == "Header name");
    }

    [Fact]
    public void Preprocessing_label_names_the_engine()
    {
        var pre = Fixtures.Dataset.Preprocessing;

        Assert.Equal("Preprocessed with GPT-2 semantic analysis and the retail lexicon.", UploadViewModel.PreprocessingLabel(pre));
        Assert.Equal(
            "Preprocessed with the rule-based retail lexicon (GPT disabled or unavailable).",
            UploadViewModel.PreprocessingLabel(pre with { Engine = "lexicon" }));
        Assert.Equal(
            "Preprocessed with the GPT model chosen in Settings and the retail lexicon.",
            UploadViewModel.PreprocessingLabel(pre with { Engine = "gpt", Model = null }));
    }
}

public class TrainModelViewModelTests
{
    [Fact]
    public async Task Training_shows_metrics_and_the_gpt2_benefit()
    {
        using var host = new TestHost();
        await host.Workspace.RefreshDatasetsAsync();
        var vm = new TrainModelViewModel(host.Workspace, host.Status, host.Dialogs);
        await vm.OnNavigatedToAsync();
        vm.SelectedHoldout = TrainModelViewModel.HoldoutOptions.First(o => o.Value == 6);
        vm.SelectedSeasonality = TrainModelViewModel.SeasonalityOptions.First(o => o.Value == "multiplicative");

        await vm.TrainCommand.ExecuteAsync(null);

        Assert.True(vm.HasResult);
        Assert.Equal("97.4%", vm.Metrics.Single(m => m.Label == "Accuracy").Value);
        Assert.True(vm.LlmImproved);
        Assert.Contains("23.7%", vm.LlmBenefitText);
        Assert.Equal(4, vm.Candidates.Count);
        Assert.Single(vm.Candidates, c => c.Selected);
        Assert.Contains("Multiplicative", vm.Candidates.Single(c => c.Selected).Configuration);
        Assert.Single(vm.Models);
        Assert.Equal(7, vm.Scopes.Count);

        var request = JsonDocument.Parse(host.Handler.Requests.Single(r => r.PathAndQuery == "api/v1/models/train").Body!).RootElement;
        Assert.Equal(6, request.GetProperty("holdout_months").GetInt32());
        Assert.Equal("multiplicative", request.GetProperty("seasonality_mode").GetString());
        Assert.True(request.GetProperty("use_llm_features").GetBoolean());
    }

    [Fact]
    public void Shows_why_gpt2_features_were_not_used()
    {
        using var host = new TestHost();
        var vm = new TrainModelViewModel(host.Workspace, host.Status, host.Dialogs);
        var model = Fixtures.Model;
        var noGain = model with
        {
            UseLlmFeatures = false,
            Metrics = model.Metrics with { LlmImprovementPct = -4.2 },
            Params = model.Params with { SeasonalityMode = "additive" },
        };

        vm.ShowResult(noGain);

        Assert.False(vm.LlmImproved);
        Assert.Contains("did not improve", vm.LlmBenefitText);

        vm.ShowResult(model with { Metrics = model.Metrics with { Baseline = null, LlmImprovementPct = null }, Params = model.Params with { LlmFeaturesRequested = false } });
        Assert.Contains("switched off", vm.LlmBenefitText);
    }

    [Fact]
    public void Says_which_months_chose_the_model_and_which_measured_its_accuracy()
    {
        using var host = new TestHost();
        var vm = new TrainModelViewModel(host.Workspace, host.Status, host.Dialogs);
        var model = Fixtures.Model;

        // A model from an earlier version: everything was measured on the hold-out months.
        vm.ShowResult(model);
        Assert.Equal("Configurations compared on the hold-out months", vm.CandidatesTitle);
        Assert.Contains("reduced the hold-out error by 23.7%", vm.LlmBenefitText);
        Assert.Equal("on the last 6 months", vm.Metrics.Single(t => t.Label == "Accuracy").Caption);

        // Chosen on three earlier windows of 6 months, measured on the last 6 months.
        var metrics = JsonSerializer.Deserialize<ModelMetrics>(
            """
            {"holdout_months": 6, "mape": 3.1, "smape": 3.0, "mae": 800.0, "rmse": 900.0, "accuracy": 96.9,
             "baseline": {"mape": 3.465, "smape": 3.38, "mae": 964.44, "rmse": 1126.98, "accuracy": 96.53},
             "llm_improvement_pct": 23.67, "regressors": ["promo_intensity"],
             "candidates": [{"seasonality_mode": "multiplicative", "use_llm_features": true, "mape": 2.5, "smape": 2.4},
                            {"seasonality_mode": "multiplicative", "use_llm_features": false, "mape": 3.465, "smape": 3.38}],
             "selection_windows": 3, "accuracy_on_unseen_months": true}
            """,
            ForecastApiClient.JsonOptions)!;
        Assert.Equal(3, metrics.SelectionWindows);
        Assert.True(metrics.AccuracyOnUnseenMonths);

        vm.ShowResult(model with { Metrics = metrics });
        Assert.Equal("Configurations compared on 18 earlier months", vm.CandidatesTitle);
        Assert.Equal("96.9%", vm.Metrics.Single(t => t.Label == "Accuracy").Value);
        Assert.Equal("on the last 6 months", vm.Metrics.Single(t => t.Label == "Accuracy").Caption);
        Assert.True(vm.LlmImproved);
        Assert.Contains("reduced the error on 18 earlier months by 23.7% (MAPE 2.50% vs", vm.LlmBenefitText);

        vm.ShowResult(model with { UseLlmFeatures = false, Metrics = metrics with { LlmImprovementPct = -5.3 } });
        Assert.Contains("did not improve accuracy on 18 earlier months (best MAPE 2.50% with them", vm.LlmBenefitText);

        // Too little history to keep the last months out of the choice.
        vm.ShowResult(model with { Metrics = metrics with { SelectionWindows = 0, AccuracyOnUnseenMonths = false } });
        Assert.Equal("Configurations compared on the hold-out months", vm.CandidatesTitle);
        Assert.Equal("on the last 6 months, also used to choose", vm.Metrics.Single(t => t.Label == "Accuracy").Caption);
    }

    [Fact]
    public void Names_the_engine_of_each_configuration_compared()
    {
        using var host = new TestHost();
        var vm = new TrainModelViewModel(host.Workspace, host.Status, host.Dialogs);
        var model = Fixtures.Model;
        // A category sold only in November and December: the seasonal-trend engine missed far fewer units than Prophet.
        var metrics = JsonSerializer.Deserialize<ModelMetrics>(
            """
            {"holdout_months": 6, "mape": 0.454, "smape": 0.151, "mae": 3.0, "rmse": 5.1, "accuracy": 99.55,
             "baseline": {"mape": 2.62, "smape": 0.43, "mae": 17.4, "rmse": 40.2, "accuracy": 97.38, "error": 2.159},
             "llm_improvement_pct": 12.5, "regressors": ["promo_intensity"],
             "candidates": [
               {"engine": "prophet", "seasonality_mode": "additive", "use_llm_features": true, "mape": 13.1, "smape": 102.3, "error": 26.814},
               {"engine": "prophet", "seasonality_mode": "multiplicative", "use_llm_features": true, "mape": 12.8, "smape": 85.8, "error": 23.495},
               {"engine": "seasonal_trend", "seasonality_mode": "additive", "use_llm_features": true, "mape": 2.3, "smape": 0.4, "error": 1.889},
               {"engine": "prophet", "seasonality_mode": "additive", "use_llm_features": false, "mape": 13.0, "smape": 102.2, "error": 26.9},
               {"engine": "prophet", "seasonality_mode": "multiplicative", "use_llm_features": false, "mape": 12.9, "smape": 85.7, "error": 23.6},
               {"engine": "seasonal_trend", "seasonality_mode": "additive", "use_llm_features": false, "mape": 2.62, "smape": 0.43, "error": 2.159}],
             "selection_windows": 2, "accuracy_on_unseen_months": true}
            """,
            ForecastApiClient.JsonOptions)!;
        Assert.Equal("seasonal_trend", metrics.Candidates![2].Engine);
        Assert.Equal(1.889, metrics.Candidates[2].Error);
        Assert.Equal(2.159, metrics.Baseline!.Error);

        vm.ShowResult(model with
        {
            Engine = "seasonal_trend",
            UseLlmFeatures = true,
            Metrics = metrics,
            Params = model.Params with { SeasonalityMode = "additive" },
        });

        Assert.Equal(6, vm.Candidates.Count);
        var selected = Assert.Single(vm.Candidates, c => c.Selected);
        Assert.Equal("Seasonal trend · with store-note events", selected.Configuration);
        Assert.Equal("1.89%", selected.Error);
        Assert.Equal("Prophet · Additive · with store-note events", vm.Candidates[0].Configuration);
        Assert.Equal("26.81%", vm.Candidates[0].Error);
        Assert.Equal("Prophet · Multiplicative · sales history only", vm.Candidates[4].Configuration);
        Assert.Equal("Seasonal trend · sales history only", vm.Candidates[5].Configuration);
        Assert.StartsWith("Seasonal trend · additive seasonality", vm.ResultHeadline);
        Assert.Contains("reduced the error on 12 earlier months by 12.5% (error 1.89% vs 2.16% without them)", vm.LlmBenefitText);

        vm.ShowResult(model with { Engine = "seasonal_trend", UseLlmFeatures = false, Metrics = metrics with { LlmImprovementPct = -3.0 }, Params = model.Params with { SeasonalityMode = "additive" } });
        Assert.Equal("Seasonal trend · sales history only", Assert.Single(vm.Candidates, c => c.Selected).Configuration);
        Assert.Contains("(best error 1.89% with them vs 2.16% without)", vm.LlmBenefitText);

        // Prophet chosen, so the seasonal-trend row with the same settings is not marked.
        vm.ShowResult(model with { Engine = "prophet", UseLlmFeatures = false, Metrics = metrics, Params = model.Params with { SeasonalityMode = "additive" } });
        Assert.Equal("Prophet · Additive · sales history only", Assert.Single(vm.Candidates, c => c.Selected).Configuration);
    }

    [Fact]
    public void Configurations_of_earlier_models_keep_their_labels()
    {
        using var host = new TestHost();
        var vm = new TrainModelViewModel(host.Workspace, host.Status, host.Dialogs);

        vm.ShowResult(Fixtures.Model);

        Assert.Equal(
            new[] { "Additive · with store-note events", "Multiplicative · with store-note events", "Additive · sales history only", "Multiplicative · sales history only" },
            vm.Candidates.Select(c => c.Configuration));
        // They were compared on MAPE, so that is the error shown.
        var selected = Assert.Single(vm.Candidates, c => c.Selected);
        Assert.Equal("Multiplicative · with store-note events", selected.Configuration);
        Assert.Equal(Format.Percent(2.645, 2), selected.Error);
    }
}

public class ForecastViewModelTests
{
    private static ForecastViewModel Create(TestHost host) =>
        new(host.Workspace, host.Theme, new ForecastExporter(), host.Shell, host.Status, host.Dialogs);

    [Fact]
    public void Table_is_split_into_two_halves()
    {
        using var host = new TestHost();
        var vm = Create(host);

        vm.Show(Fixtures.Forecast12);

        Assert.Equal(6, vm.LeftRows.Count);
        Assert.Equal(6, vm.RightRows.Count);
        Assert.Equal("Jan 2025", vm.LeftRows[0].Month);
        Assert.Equal("19,224", vm.LeftRows[0].Predicted);
        Assert.Equal("Jul 2025", vm.RightRows[0].Month);
        Assert.NotNull(vm.Chart);
        Assert.Contains("334,659", vm.SummaryText);
        Assert.Contains("+ store-note events", vm.ModelText);
        Assert.Equal(12, host.Workspace.Options.HorizonMonths);

        vm.Show(Fixtures.Forecast3);
        Assert.Equal(2, vm.LeftRows.Count);
        Assert.Single(vm.RightRows);
    }

    [Fact]
    public void Tooltips_and_hint_name_the_interval_the_model_was_trained_with()
    {
        using var host = new TestHost();
        var vm = Create(host);
        var changed = new List<string>();
        vm.PropertyChanged += (_, e) => changed.Add(e.PropertyName ?? string.Empty);

        vm.Show(Fixtures.Forecast12 with { IntervalWidth = 0.95 });

        Assert.Equal($"95% prediction interval: {vm.LeftRows[0].Range} units", vm.LeftRows[0].RangeText);
        Assert.StartsWith("95% prediction interval: ", vm.RightRows.Last().RangeText);
        Assert.Equal(
            "Hover a month to see the 95% prediction interval. Use Export for the full table with lower and upper bounds.",
            vm.IntervalHint);
        Assert.Contains(nameof(ForecastViewModel.IntervalHint), changed);

        // A service that does not say which interval it used trained with 80%.
        vm.Show(Fixtures.Forecast3);
        Assert.StartsWith("80% prediction interval: ", vm.LeftRows[0].RangeText);
        Assert.Contains("the 80% prediction interval.", vm.IntervalHint);
    }

    [Fact]
    public void Chart_is_rebuilt_when_the_theme_changes()
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.Show(Fixtures.Forecast12);
        var before = vm.Chart;

        host.Theme.Apply(AppTheme.Dark);

        Assert.NotSame(before, vm.Chart);
        Assert.Equal(ChartPalette.Dark.Text, vm.Chart!.TextColor);
    }

    [Fact]
    public async Task Generate_uses_the_selected_start_month_duration_and_category()
    {
        using var host = new TestHost();
        await host.Workspace.RefreshDatasetsAsync();
        host.Handler.OnJson(HttpMethod.Get, "api/v1/models?dataset_id=1", "[" + FakeHttpHandler.ModelJson().Replace("\"scope\":\"\"", "\"scope\":\"Grocery\"", StringComparison.Ordinal) + "]");
        var vm = Create(host);
        vm.StartMonthValue = new DateTime(2025, 3, 1);
        host.Workspace.Options.HorizonMonths = 6;
        vm.SelectedScope = vm.Scopes.Single(s => s.Value == "Grocery");

        await vm.GenerateCommand.ExecuteAsync(null);

        var body = JsonDocument.Parse(host.Handler.Requests.Last(r => r.PathAndQuery == "api/v1/forecasts").Body!).RootElement;
        Assert.Equal(2025, body.GetProperty("start_year").GetInt32());
        Assert.Equal(3, body.GetProperty("start_month").GetInt32());
        Assert.Equal(6, body.GetProperty("horizon_months").GetInt32());
        Assert.Equal("Grocery", body.GetProperty("scope").GetString());
        Assert.True(vm.HasForecast);
        Assert.Equal("Forecast generated successfully", host.Status.Message);
    }

    [Fact]
    public async Task Export_writes_the_file_and_offers_to_open_it()
    {
        using var host = new TestHost();
        using var dir = new TempDir();
        var vm = Create(host);
        Assert.False(vm.ExportCommand.CanExecute(ExportFormat.Pdf));
        vm.Show(Fixtures.Forecast12);
        host.Dialogs.NextSaveFile = dir.File("report.pdf");

        await vm.ExportCommand.ExecuteAsync(ExportFormat.Pdf);

        Assert.True(File.Exists(dir.File("report.pdf")));
        Assert.Equal(dir.File("report.pdf"), host.Shell.Opened.Single());
        Assert.Equal(dir.Path, host.Settings.LastExportFolder);
    }

    [Fact]
    public async Task Cancelled_export_writes_nothing()
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.Show(Fixtures.Forecast3);
        host.Dialogs.NextSaveFile = null;

        await vm.ExportCommand.ExecuteAsync(ExportFormat.Csv);

        Assert.Empty(host.Shell.Opened);
        Assert.Empty(host.Dialogs.Confirmations);
    }
}

public class HistoryViewModelTests
{
    [Fact]
    public async Task Lists_filters_opens_and_deletes()
    {
        using var host = new TestHost();
        var vm = new HistoryViewModel(host.Workspace, host.Navigation, host.Status, host.Dialogs);
        ForecastNavigation? shown = null;
        host.Navigation.ForecastRequested += (_, n) => shown = n;

        await vm.OnNavigatedToAsync();
        Assert.Equal(3, vm.Rows.Count);
        Assert.Equal("3 forecast(s)", vm.CountText);

        vm.SearchText = "12 Months";
        Assert.Single(vm.Rows);
        Assert.Equal("1 of 3 forecast(s)", vm.CountText);
        vm.SearchText = "";

        await vm.OpenCommand.ExecuteAsync(vm.Rows.Single(r => r.Id == 3));
        Assert.Equal(3, shown!.Forecast.Id);
        Assert.Equal(PageKey.ForecastHistory, shown.Highlight);

        await vm.DeleteCommand.ExecuteAsync(vm.Rows.Single(r => r.Id == 1));
        Assert.Equal(2, vm.Rows.Count);
        Assert.Equal(2, vm.Total);
        Assert.Equal(1, host.Handler.Count(HttpMethod.Delete, "api/v1/forecasts/1"));
    }

    [Fact]
    public void Commands_need_a_selection()
    {
        using var host = new TestHost();
        var vm = new HistoryViewModel(host.Workspace, host.Navigation, host.Status, host.Dialogs);
        Assert.False(vm.OpenCommand.CanExecute(null));
        Assert.True(vm.IsEmpty);
    }
}

public class SettingsViewModelTests
{
    private static SettingsViewModel Create(TestHost host, FakeGptCatalog? catalog = null) =>
        new(host.Workspace, host.Theme, host.Backend, new PassthroughSecretProtector(), catalog ?? new FakeGptCatalog(), host.Shell, host.Status, host.Dialogs);

    [Theory]
    [InlineData("ftp://x", "3306", "http://")]
    [InlineData("not a url", "3306", "http://")]
    [InlineData("http://127.0.0.1:8000/", "70000", "port")]
    [InlineData("http://127.0.0.1:8000/", "abc", "port")]
    public void Validation_rejects_bad_input(string url, string port, string expected)
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.ApiBaseUrl = url;
        vm.DatabasePort = port;

        Assert.Contains(expected, vm.Validate());
    }

    [Fact]
    public void Valid_defaults_pass()
    {
        using var host = new TestHost();
        Assert.Null(Create(host).Validate());
    }

    [Fact]
    public void Connection_changes_require_a_restart_but_appearance_does_not()
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.SelectedTheme = SettingsViewModel.ThemeOptions[1];
        Assert.False(vm.ApplyLocal(host.Settings));
        Assert.Equal(AppTheme.Dark, host.Settings.Theme);
        Assert.Equal(AppTheme.Dark, host.Theme.Current);

        vm.OverrideDatabase = true;
        vm.DatabasePassword = "s3cret";
        Assert.True(vm.ApplyLocal(host.Settings));
        Assert.Equal("s3cret", host.Settings.DatabasePasswordProtected);

        vm.ApiBaseUrl = "http://127.0.0.1:9000";
        Assert.True(vm.ApplyLocal(host.Settings));
        Assert.Equal("http://127.0.0.1:9000/", host.Settings.ApiBaseUrl);
        Assert.Equal("http://127.0.0.1:9000/", host.Api.BaseAddress.AbsoluteUri);
    }

    [Fact]
    public void Saving_other_settings_keeps_the_port_the_service_moved_to()
    {
        using var host = new TestHost();
        var vm = Create(host);
        host.Api.BaseAddress = new Uri("http://127.0.0.1:50123/");
        vm.SelectedTheme = SettingsViewModel.ThemeOptions[1];

        Assert.False(vm.ApplyLocal(host.Settings));

        Assert.Equal(AppSettings.DefaultApiUrl, host.Settings.ApiBaseUrl);
        Assert.Equal("http://127.0.0.1:50123/", host.Api.BaseAddress.AbsoluteUri);
    }

    [Fact]
    public async Task Test_connection_checks_the_saved_address_where_the_service_runs()
    {
        using var host = new TestHost();
        host.Handler.On(HttpMethod.Get, "health", request => request.RequestUri!.Port == 50123
            ? FakeHttpHandler.Response(Fixtures.Json("health"))
            : throw new HttpRequestException("Connection refused"));
        host.Api.BaseAddress = new Uri("http://127.0.0.1:50123/");
        var vm = Create(host);

        await vm.TestConnectionCommand.ExecuteAsync(null);

        Assert.True(vm.ConnectionOk, vm.ConnectionResult);

        vm.ApiBaseUrl = "http://127.0.0.1:9000";
        await vm.TestConnectionCommand.ExecuteAsync(null);

        Assert.False(vm.ConnectionOk);
        Assert.Contains("127.0.0.1:9000", vm.ConnectionResult);
        Assert.Equal("http://127.0.0.1:50123/", host.Api.BaseAddress.AbsoluteUri);
    }

    [Fact]
    public async Task Save_stores_local_and_server_settings()
    {
        using var host = new TestHost();
        var vm = Create(host);
        await vm.OnNavigatedToAsync();
        vm.SelectedHorizon = vm.Horizons.Single(h => h.Value == 12);
        vm.LlmEnabled = false;

        await vm.SaveCommand.ExecuteAsync(null);

        Assert.Equal(12, host.Store.Stored.DefaultHorizonMonths);
        Assert.Equal(12, host.Workspace.Options.HorizonMonths);
        var put = JsonDocument.Parse(host.Handler.Requests.Single(r => r.Method == HttpMethod.Put).Body!).RootElement;
        Assert.False(put.GetProperty("llm_enabled").GetBoolean());
        Assert.Equal(12, put.GetProperty("default_horizon_months").GetInt32());
        Assert.Equal(0, host.Backend.RestartCalls);
    }

    [Fact]
    public async Task Test_connection_reports_mysql_and_gpt2()
    {
        using var host = new TestHost();
        var vm = Create(host);

        await vm.TestConnectionCommand.ExecuteAsync(null);

        Assert.True(vm.ConnectionOk);
        Assert.Contains("MySQL 8.0", vm.ConnectionResult);
        Assert.Contains("GPT-2", vm.ConnectionResult);
    }

    [Fact]
    public async Task Test_connection_reports_offline_service()
    {
        using var host = new TestHost();
        host.Handler.Offline = true;
        var vm = Create(host);

        await vm.TestConnectionCommand.ExecuteAsync(null);

        Assert.False(vm.ConnectionOk);
        Assert.Contains("Cannot reach", vm.ConnectionResult);
    }

    [Fact]
    public async Task Restart_failure_is_reported()
    {
        using var host = new TestHost();
        host.Backend.Result = new BackendStartResult(BackendState.NotConfigured, "Service not found");
        var vm = Create(host);

        await vm.RestartBackendCommand.ExecuteAsync(null);

        Assert.Equal(1, host.Backend.RestartCalls);
        Assert.Equal("Service not found", host.Dialogs.Errors.Single());
    }

    [Fact]
    public void Gpt_settings_are_validated()
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.OpenAi);
        Assert.True(vm.IsOpenAi && vm.UsesGptServer && !vm.IsLocalGpt);
        Assert.Contains("API key", vm.Validate());
        vm.OpenAiApiKey = "sk-test";
        Assert.Contains("Load models", vm.Validate());
        vm.OpenAiModel = "gpt-test";
        Assert.Null(vm.Validate());

        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.LocalServer);
        Assert.Null(vm.Validate()); // Ollama defaults
        vm.LocalGptServerUrl = "localhost:11434";
        Assert.Contains("http://", vm.Validate());
        vm.LocalGptServerUrl = "http://localhost:1234/v1";
        vm.LocalGptModel = " ";
        Assert.Contains("gpt-oss", vm.Validate());
    }

    [Fact]
    public void Gpt_changes_are_saved_encrypted_and_need_a_restart()
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.OpenAi);
        vm.OpenAiApiKey = " sk-test ";
        vm.OpenAiModel = "gpt-test";

        Assert.True(vm.ApplyLocal(host.Settings));
        Assert.Equal(GptProvider.OpenAi, host.Settings.GptProvider);
        Assert.Equal("sk-test", host.Settings.OpenAiApiKeyProtected); // passthrough protector in tests
        Assert.Equal("gpt-test", host.Settings.OpenAiModel);
        Assert.False(vm.ApplyLocal(host.Settings)); // nothing changed since

        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.LocalServer);
        vm.LocalGptServerUrl = "http://localhost:1234/v1/";
        Assert.True(vm.ApplyLocal(host.Settings));
        Assert.Equal("http://localhost:1234/v1", host.Settings.LocalGptServerUrl);

        var reloaded = Create(host);
        Assert.Equal(GptProvider.LocalServer, reloaded.SelectedGptProvider.Value);
        Assert.Equal("sk-test", reloaded.OpenAiApiKey);
    }

    [Fact]
    public async Task Load_models_lists_the_server_models_and_picks_the_newest()
    {
        using var host = new TestHost();
        var catalog = new FakeGptCatalog { Models = ["gpt-new", "gpt-old"] };
        var vm = Create(host, catalog);
        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.OpenAi);
        vm.OpenAiApiKey = "sk-test";

        await vm.LoadGptModelsCommand.ExecuteAsync(null);

        Assert.Equal(("https://api.openai.com/v1", "sk-test"), catalog.Calls.Single());
        Assert.Equal(["gpt-new", "gpt-old"], vm.GptModels);
        Assert.Equal("gpt-new", vm.OpenAiModel);
        Assert.True(vm.GptModelsOk);
        Assert.Contains("api.openai.com offers 2 models (newest first)", vm.GptModelsResult);

        vm.SelectedGptModel = "gpt-old";
        Assert.Equal("gpt-old", vm.OpenAiModel);
    }

    [Fact]
    public async Task Load_models_flags_a_model_the_server_does_not_offer()
    {
        using var host = new TestHost();
        var catalog = new FakeGptCatalog { Models = ["gpt-oss:20b"] };
        var vm = Create(host, catalog);
        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.LocalServer);
        vm.LocalGptModel = "gpt-oss:120b";

        await vm.LoadGptModelsCommand.ExecuteAsync(null);

        Assert.Equal(("http://localhost:11434/v1", (string?)null), catalog.Calls.Single());
        Assert.False(vm.GptModelsOk);
        Assert.Contains("'gpt-oss:120b' is not one of them", vm.GptModelsResult);
        Assert.Equal("gpt-oss:120b", vm.LocalGptModel);
    }

    [Fact]
    public async Task Load_models_reports_server_problems()
    {
        using var host = new TestHost();
        var catalog = new FakeGptCatalog { Error = "Nothing answers at http://localhost:11434/v1." };
        var vm = Create(host, catalog);
        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.LocalServer);

        await vm.LoadGptModelsCommand.ExecuteAsync(null);

        Assert.False(vm.GptModelsOk);
        Assert.Equal("Nothing answers at http://localhost:11434/v1.", vm.GptModelsResult);
        Assert.Empty(vm.GptModels);

        vm.SelectedGptProvider = SettingsViewModel.GptProviderOptions.Single(o => o.Value == GptProvider.OpenAi);
        await vm.LoadGptModelsCommand.ExecuteAsync(null); // no key yet: not sent
        Assert.Single(catalog.Calls);
        Assert.Contains("API key", vm.GptModelsResult);
    }

    [Fact]
    public void Gpt_labels()
    {
        Assert.Equal(
            "GPT model gpt-oss:20b at localhost:11434 ready",
            SettingsViewModel.LlmLabel(new LlmStatus(true, "gpt", "gpt-oss:20b", true, null, "openai", "localhost:11434", "gpt2")));
        Assert.Contains(
            "checked on first use",
            SettingsViewModel.LlmLabel(new LlmStatus(true, "gpt", "gpt-test", false, null, "openai", "api.openai.com", "gpt2")));
        Assert.Equal(
            "GPT-2 until the GPT model gpt-test at api.openai.com answers: The API key was refused.",
            SettingsViewModel.LlmLabel(new LlmStatus(true, "gpt2", "gpt-test", false, "The API key was refused.", "openai", "api.openai.com", "gpt2")));
    }

    [Theory]
    [InlineData(false, "gpt2", true, null, "switched off")]
    [InlineData(true, "gpt2", true, null, "loaded")]
    [InlineData(true, "gpt2", false, null, "loads on first use")]
    [InlineData(true, "lexicon", false, "transformers missing", "transformers missing")]
    public void Llm_labels(bool enabled, string engine, bool loaded, string? error, string expected) =>
        Assert.Contains(expected, SettingsViewModel.LlmLabel(new LlmStatus(enabled, engine, "gpt2", loaded, error)));
}

public class MainViewModelTests
{
    private static MainViewModel Create(TestHost host)
    {
        var dashboard = new DashboardViewModel(host.Workspace, host.Navigation, host.Theme, host.Status, host.Dialogs);
        IPageViewModel[] pages =
        [
            dashboard,
            new UploadViewModel(host.Workspace, dashboard, host.Status, host.Dialogs),
            new TrainModelViewModel(host.Workspace, host.Status, host.Dialogs),
            new ForecastViewModel(host.Workspace, host.Theme, new ForecastExporter(), host.Shell, host.Status, host.Dialogs),
            new HistoryViewModel(host.Workspace, host.Navigation, host.Status, host.Dialogs),
            new SettingsViewModel(host.Workspace, host.Theme, host.Backend, new PassthroughSecretProtector(), new FakeGptCatalog(), host.Shell, host.Status, host.Dialogs),
            new AboutViewModel(host.Workspace, host.Shell, host.Backend, host.Status, host.Dialogs),
        ];
        return new MainViewModel(host.Workspace, host.Navigation, pages, host.Status, host.Backend, host.Theme, host.Dialogs)
        {
            HealthInterval = TimeSpan.FromHours(1),
        };
    }

    [Fact]
    public async Task Initialize_connects_loads_data_and_opens_the_dashboard()
    {
        using var host = new TestHost(settings: new AppSettings { Theme = AppTheme.Dark });
        using var vm = Create(host);

        await vm.InitializeAsync();

        Assert.Equal(1, host.Backend.StartCalls);
        Assert.Equal(AppTheme.Dark, host.Theme.Current);
        Assert.Equal(PageKey.Dashboard, vm.CurrentPage!.Key);
        Assert.True(vm.NavItems.Single(n => n.Key == PageKey.Dashboard).IsSelected);
        Assert.Equal(ConnectionState.Connected, vm.Connection);
        Assert.Equal("MySQL Connected", vm.ConnectionText);
        Assert.Equal("Ready", vm.ReadyText);
        Assert.NotNull(host.Workspace.ActiveDataset);
        Assert.StartsWith("Retail Sales Forecasting v", vm.FooterText);
    }

    [Fact]
    public async Task Initialize_says_when_the_settings_were_reset()
    {
        const string problem = "Your settings could not be read, so Retail Sales Forecasting started with the default settings.";
        using var host = new TestHost();
        host.Store.LoadProblem = problem;
        using var vm = Create(host);

        await vm.InitializeAsync();

        Assert.Equal(problem, Assert.Single(host.Dialogs.Errors));
        Assert.Equal(1, host.Backend.StartCalls);
        Assert.Equal(ConnectionState.Connected, vm.Connection);
    }

    [Fact]
    public async Task Initialize_shows_no_message_when_the_settings_were_read()
    {
        using var host = new TestHost();
        using var vm = Create(host);

        await vm.InitializeAsync();

        Assert.Empty(host.Dialogs.Errors);
    }

    [Fact]
    public async Task Missing_backend_leaves_the_app_usable_offline()
    {
        using var host = new TestHost();
        host.Backend.Result = new BackendStartResult(BackendState.NotConfigured, "The forecasting service could not be found.");
        using var vm = Create(host);

        await vm.InitializeAsync();

        Assert.Equal(ConnectionState.Offline, vm.Connection);
        Assert.Equal("Service Offline", vm.ConnectionText);
        Assert.Equal(StatusKind.Error, host.Status.MessageKind);
        Assert.Equal(PageKey.Dashboard, vm.CurrentPage!.Key);
    }

    [Fact]
    public async Task Database_down_is_shown()
    {
        var health = Fixtures.Json("health").Replace("\"connected\":true", "\"connected\":false", StringComparison.Ordinal);
        using var host = new TestHost(FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "health", health));
        using var vm = Create(host);

        await vm.RefreshHealthAsync();

        Assert.Equal(ConnectionState.DatabaseDown, vm.Connection);
        Assert.Equal("MySQL Disconnected", vm.ConnectionText);
    }

    [Fact]
    public async Task Connection_text_names_the_engine_the_service_reports()
    {
        var health = Fixtures.Json("health").Replace("\"engine\":\"MySQL\"", "\"engine\":\"SQLite\"", StringComparison.Ordinal);
        Assert.Contains("SQLite", health, StringComparison.Ordinal);
        using var host = new TestHost(FakeHttpHandler.WithSampleData().OnJson(HttpMethod.Get, "health", health));
        using var vm = Create(host);

        await vm.RefreshHealthAsync();

        Assert.Equal("SQLite Connected", vm.ConnectionText);
        Assert.StartsWith("SQLite ", vm.ConnectionDetail, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Sidebar_navigation_and_forecast_highlighting()
    {
        using var host = new TestHost();
        using var vm = Create(host);
        await vm.InitializeAsync();

        await vm.NavigateCommand.ExecuteAsync(PageKey.ForecastHistory);
        Assert.Equal(PageKey.ForecastHistory, vm.CurrentPage!.Key);

        host.Navigation.ShowForecast(Fixtures.Forecast12, PageKey.ForecastHistory);
        Assert.Equal(PageKey.GenerateForecast, vm.CurrentPage!.Key);
        Assert.Equal("Forecast Results", vm.CurrentPage.Title);
        Assert.True(vm.NavItems.Single(n => n.Key == PageKey.ForecastHistory).IsSelected);
        Assert.Single(vm.NavItems, n => n.IsSelected);

        host.Navigation.NavigateTo(PageKey.Settings);
        await StatusServiceTests.WaitUntil(() => vm.CurrentPage!.Key == PageKey.Settings);
    }

    [Fact]
    public void Exit_and_close_confirmation()
    {
        using var host = new TestHost();
        using var vm = Create(host);
        var exited = false;
        vm.ExitRequested += (_, _) => exited = true;

        vm.ExitCommand.Execute(null);
        Assert.True(exited);
        Assert.True(vm.ConfirmClose());

        using (host.Status.BeginBusy("Training"))
        {
            host.Dialogs.ConfirmResult = false;
            Assert.False(vm.ConfirmClose());
            Assert.Equal("Training", vm.ReadyText);
        }
    }

    [Fact]
    public void Dispose_stops_the_backend()
    {
        using var host = new TestHost();
        var vm = Create(host);
        vm.Dispose();
        Assert.True(host.Backend.Stopped);
    }

    [Theory]
    [InlineData("steve", "ST")]
    [InlineData("Steve Kravchenko", "SK")]
    [InlineData("a.b.c", "AC")]
    [InlineData("x", "X")]
    public void Initials(string name, string expected) => Assert.Equal(expected, MainViewModel.Initials(name));
}

public class AboutViewModelTests
{
    [Fact]
    public async Task Lists_component_versions()
    {
        using var host = new TestHost();
        var vm = new AboutViewModel(host.Workspace, host.Shell, host.Backend, host.Status, host.Dialogs);
        Assert.Contains(vm.Components, c => c.Label == "Forecasting service" && c.Value == "not reachable");

        await vm.OnNavigatedToAsync();

        Assert.Equal("1.1.0", AboutViewModel.AppVersion);
        Assert.Contains(vm.Components, c => c.Label == "Forecasting engine" && c.Value == "Prophet 1.6.0");
        Assert.Contains(vm.Components, c => c.Label == "Database" && c.Value.StartsWith("MySQL 8.0", StringComparison.Ordinal));
        vm.OpenLogFolderCommand.Execute(null);
        Assert.Single(host.Shell.Opened);
    }

    [Fact]
    public async Task Shows_the_address_the_service_runs_at()
    {
        using var host = new TestHost();
        host.Api.BaseAddress = new Uri("http://127.0.0.1:50123/");
        var vm = new AboutViewModel(host.Workspace, host.Shell, host.Backend, host.Status, host.Dialogs);

        await vm.OnNavigatedToAsync();

        Assert.Contains(vm.Components, c => c.Label == "Forecasting service" && c.Value == "1.0.0 at http://127.0.0.1:50123/");
    }
}
