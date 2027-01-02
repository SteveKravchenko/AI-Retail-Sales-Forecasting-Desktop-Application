using System.Collections.ObjectModel;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

public sealed record MetricTile(string Label, string Value, string Caption);

public sealed record CandidateRow(string Configuration, string Error, bool Selected);

public sealed record ModelRow(long Id, string Scope, string Engine, string Accuracy, string Mape, string Features, string Trained, string Period);

/// <summary>Train Model page: options, back-test metrics and what the store-note events add.</summary>
public sealed partial class TrainModelViewModel : PageViewModel
{
    public static readonly IReadOnlyList<Option<string>> SeasonalityOptions =
    [
        new("auto", "Automatic (best fit)"),
        new("additive", "Additive"),
        new("multiplicative", "Multiplicative"),
    ];

    public static readonly IReadOnlyList<Option<int?>> HoldoutOptions =
    [
        new(null, "Automatic"),
        new(3, "3 months"),
        new(6, "6 months"),
        new(12, "12 months"),
    ];

    public TrainModelViewModel(Workspace workspace, StatusService status, IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        Workspace.ModelsChanged += async (_, _) => await LoadModelsAsync();
        Workspace.PropertyChanged += (_, e) =>
        {
            if (e.PropertyName == nameof(Workspace.ActiveDataset))
            {
                SyncFromWorkspace();
            }
        };
        _selectedSeasonality = SeasonalityOptions[0];
        _selectedHoldout = HoldoutOptions[0];
    }

    public override PageKey Key => PageKey.TrainModel;

    public override string Title => "Train Model";

    public Workspace Workspace { get; }

    public ObservableCollection<DatasetSummary> Datasets => Workspace.Datasets;

    public ObservableCollection<Option<string>> Scopes { get; } = [new(string.Empty, "All products")];

    public IReadOnlyList<Option<string>> Seasonalities => SeasonalityOptions;

    public IReadOnlyList<Option<int?>> Holdouts => HoldoutOptions;

    public ObservableCollection<MetricTile> Metrics { get; } = [];

    public ObservableCollection<CandidateRow> Candidates { get; } = [];

    public ObservableCollection<ModelRow> Models { get; } = [];

    [ObservableProperty]
    [NotifyCanExecuteChangedFor(nameof(TrainCommand))]
    private DatasetSummary? _selectedDataset;

    [ObservableProperty]
    private Option<string>? _selectedScope;

    [ObservableProperty]
    private Option<string> _selectedSeasonality;

    [ObservableProperty]
    private Option<int?> _selectedHoldout;

    [ObservableProperty]
    private bool _useLlmFeatures = true;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasResult))]
    private ModelSummary? _result;

    [ObservableProperty]
    private string _resultHeadline = string.Empty;

    [ObservableProperty]
    private string _llmBenefitText = string.Empty;

    private const string HoldoutComparison = "Configurations compared on the hold-out months";

    [ObservableProperty]
    private string _candidatesTitle = HoldoutComparison;

    [ObservableProperty]
    private bool _llmImproved;

    [ObservableProperty]
    private ModelRow? _selectedModel;

    public bool HasResult => Result is not null;

    public override async Task OnNavigatedToAsync()
    {
        UseLlmFeatures = Workspace.ServerSettings.LlmEnabled;
        if (Workspace.Datasets.Count == 0)
        {
            await RunAsync("Loading datasets…", () => Workspace.RefreshDatasetsAsync(), showErrorDialog: false);
        }

        SyncFromWorkspace();
        if (Result is null && Workspace.ActiveModel is { } latest && latest.DatasetId == SelectedDataset?.Id)
        {
            ShowResult(latest);
        }

        await LoadModelsAsync();
    }

    private void SyncFromWorkspace()
    {
        SelectedDataset = Workspace.Datasets.FirstOrDefault(d => d.Id == Workspace.ActiveDataset?.Id) ?? Workspace.Datasets.FirstOrDefault();
    }

    partial void OnSelectedDatasetChanged(DatasetSummary? value)
    {
        Scopes.Clear();
        Scopes.Add(new Option<string>(string.Empty, "All products"));
        if (value is not null && Workspace.ActiveDataset?.Id == value.Id)
        {
            foreach (var category in Workspace.ActiveDataset.Categories)
            {
                Scopes.Add(new Option<string>(category, category));
            }
        }
        else if (value is not null)
        {
            _ = LoadCategoriesAsync(value.Id);
        }

        SelectedScope = Scopes[0];
        _ = LoadModelsAsync();
    }

    private async Task LoadCategoriesAsync(long datasetId)
    {
        try
        {
            var detail = await Workspace.Api.GetDatasetAsync(datasetId);
            if (SelectedDataset?.Id != datasetId)
            {
                return;
            }

            foreach (var category in detail.Categories)
            {
                Scopes.Add(new Option<string>(category, category));
            }
        }
        catch (ApiException ex)
        {
            Status.Error(ex.Message);
        }
    }

    private async Task LoadModelsAsync()
    {
        Models.Clear();
        if (SelectedDataset is not { } dataset)
        {
            return;
        }

        try
        {
            var models = await Workspace.Api.GetModelsAsync(dataset.Id);
            if (SelectedDataset?.Id != dataset.Id)
            {
                return;
            }

            Models.Clear();
            foreach (var m in models)
            {
                Models.Add(new ModelRow(
                    m.Id,
                    Format.ScopeLabel(m.Scope),
                    Format.EngineLabel(m.Engine),
                    Format.Percent(m.Metrics.Accuracy),
                    Format.Percent(m.Metrics.Mape),
                    m.UseLlmFeatures ? "Store-note events" : "Sales history only",
                    Format.Timestamp(m.CreatedAt),
                    Format.DateRange(m.TrainingStart, m.TrainingEnd)));
            }
        }
        catch (ApiException ex)
        {
            Status.Error(ex.Message);
        }
    }

    private bool CanTrain() => SelectedDataset is not null;

    [RelayCommand(CanExecute = nameof(CanTrain))]
    private async Task TrainAsync()
    {
        if (SelectedDataset is not { } dataset)
        {
            return;
        }

        var request = new TrainRequest(
            dataset.Id,
            SelectedScope?.Value ?? string.Empty,
            UseLlmFeatures,
            SelectedHoldout.Value,
            SelectedSeasonality.Value);
        ModelSummary? model = null;
        var ok = await RunAsync($"Training a forecasting model on {Format.ScopeLabel(request.Scope)}…", async () =>
        {
            model = await Workspace.TrainAsync(request);
        });
        if (ok && model is not null)
        {
            ShowResult(model);
            Status.Success($"Model trained in {model.DurationMs / 1000.0:0.0}s · hold-out accuracy {Format.Percent(model.Metrics.Accuracy)}");
        }
    }

    [RelayCommand]
    private async Task DeleteModelAsync(ModelRow? row)
    {
        row ??= SelectedModel;
        if (row is null || !Dialogs.Confirm("Delete model", $"Delete model #{row.Id} and the forecasts created with it?"))
        {
            return;
        }

        if (await RunAsync("Deleting model…", () => Workspace.DeleteModelAsync(row.Id), $"Deleted model #{row.Id}") && Result?.Id == row.Id)
        {
            Result = null;
            Metrics.Clear();
            Candidates.Clear();
        }
    }

    internal void ShowResult(ModelSummary model)
    {
        Result = model;
        var m = model.Metrics;
        // The configurations are compared on earlier months, and the accuracy comes from the last months, which
        // played no part in the choice. Short histories (and older models) compare on the last months themselves.
        var earlierMonths = m.SelectionWindows is > 0 ? m.SelectionWindows.Value * m.HoldoutMonths : 0;
        Metrics.Clear();
        Metrics.Add(new MetricTile(
            "Accuracy",
            Format.Percent(m.Accuracy),
            m.AccuracyOnUnseenMonths == false
                ? $"on the last {m.HoldoutMonths} months, also used to choose"
                : $"on the last {m.HoldoutMonths} months"));
        Metrics.Add(new MetricTile("MAPE", Format.Percent(m.Mape, 2), "mean absolute % error"));
        Metrics.Add(new MetricTile("MAE", m.Mae is null ? "–" : Format.Units(m.Mae.Value), "units per month"));
        Metrics.Add(new MetricTile("RMSE", m.Rmse is null ? "–" : Format.Units(m.Rmse.Value), "units per month"));

        var mode = model.Params.SeasonalityMode ?? "additive";
        ResultHeadline = $"{Format.EngineLabel(model.Engine)} · {mode} seasonality · {model.TrainingMonths} months "
            + $"({Format.DateRange(model.TrainingStart, model.TrainingEnd)}) · {Format.ScopeLabel(model.Scope)}";

        CandidatesTitle = earlierMonths > 0 ? $"Configurations compared on {earlierMonths} earlier months" : HoldoutComparison;
        var chosen = ChosenCandidate(m.Candidates, model);

        if (m.Baseline is { } baseline && m.LlmImprovementPct is { } improvement)
        {
            // The baseline was measured on the comparison months, so compare it with the chosen model there too, on
            // the error the configurations were compared on (MAPE for models trained by earlier versions).
            var comparedOnError = baseline.Error is not null;
            var measure = comparedOnError ? "error" : "MAPE";
            double? Compared(CandidateMetrics c) => comparedOnError ? c.Error : c.Mape;
            var baselineValue = comparedOnError ? baseline.Error : baseline.Mape;
            var chosenValue = (chosen is null ? null : Compared(chosen)) ?? (comparedOnError ? null : m.Mape);
            var bestWithEvents = m.Candidates?.Where(c => c.UseLlmFeatures).Select(Compared).Min();
            var error = earlierMonths > 0 ? $"error on {earlierMonths} earlier months" : "hold-out error";
            LlmImproved = model.UseLlmFeatures && improvement > 0;
            LlmBenefitText = LlmImproved
                ? $"Events from the store notes reduced the {error} by {improvement:0.#}% ({measure} {Format.Percent(chosenValue, 2)} vs {Format.Percent(baselineValue, 2)} without them)."
                : earlierMonths > 0
                    ? $"Events from the store notes did not improve accuracy on {earlierMonths} earlier months (best {measure} {Format.Percent(bestWithEvents, 2)} with them vs {Format.Percent(baselineValue, 2)} without), so the model uses sales history only."
                    : $"Events from the store notes did not improve accuracy for this series (best {measure} with them vs {Format.Percent(baselineValue, 2)} without), so the model uses sales history only.";
        }
        else
        {
            LlmImproved = false;
            LlmBenefitText = model.Params.LlmFeaturesRequested == false
                ? "Trained on sales history only (store-note events switched off)."
                : "No promotion or disruption notes were found, so the model uses sales history only.";
        }

        Candidates.Clear();
        foreach (var c in m.Candidates ?? [])
        {
            Candidates.Add(new CandidateRow(CandidateLabel(c), Format.Percent(c.Error ?? c.Mape, 2), ReferenceEquals(c, chosen)));
        }
    }

    // The configuration the model was trained with. Candidates of models trained by earlier versions name no engine
    // (they were all Prophet); if Prophet failed on the whole history, the model is the seasonal-trend engine instead.
    private static CandidateMetrics? ChosenCandidate(IReadOnlyList<CandidateMetrics>? candidates, ModelSummary model)
    {
        bool Matches(CandidateMetrics c) =>
            c.SeasonalityMode == model.Params.SeasonalityMode && c.UseLlmFeatures == model.UseLlmFeatures;
        return candidates?.FirstOrDefault(c => Matches(c) && (c.Engine is null || c.Engine == model.Engine))
            ?? candidates?.FirstOrDefault(c => Matches(c));
    }

    internal static string CandidateLabel(CandidateMetrics c)
    {
        var features = c.UseLlmFeatures ? "with store-note events" : "sales history only";
        var mode = $"{char.ToUpperInvariant(c.SeasonalityMode[0])}{c.SeasonalityMode[1..]}";
        return c.Engine switch
        {
            null => $"{mode} · {features}",
            // The seasonal-trend engine adds its month-of-year terms to the trend: it has no other seasonality mode.
            "seasonal_trend" => $"{Format.EngineLabel("seasonal_trend")} · {features}",
            { } engine => $"{Format.EngineLabel(engine)} · {mode} · {features}",
        };
    }
}
