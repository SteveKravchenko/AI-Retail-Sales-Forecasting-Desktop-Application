using System.Collections.ObjectModel;
using CommunityToolkit.Mvvm.ComponentModel;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.ViewModels;

/// <summary>
/// The user's working session: uploaded datasets, the active dataset and its latest model.
/// Shared by all pages so that an upload on the dashboard is immediately visible everywhere.
/// </summary>
public sealed partial class Workspace : ObservableObject
{
    private readonly IForecastApiClient _api;
    private readonly ISettingsStore _store;

    public Workspace(IForecastApiClient api, ISettingsStore store, AppSettings settings)
    {
        _api = api;
        _store = store;
        Settings = settings;
        Options.HorizonMonths = settings.DefaultHorizonMonths is 3 or 6 or 12 ? settings.DefaultHorizonMonths : 3;
    }

    public AppSettings Settings { get; }

    /// <summary>Why the settings were reset to the defaults when the app started, or <c>null</c>.</summary>
    public string? SettingsLoadProblem => _store.LoadProblem;

    public IForecastApiClient Api => _api;

    public ForecastOptions Options { get; } = new();

    public ObservableCollection<DatasetSummary> Datasets { get; } = [];

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasActiveDataset))]
    private DatasetDetail? _activeDataset;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasActiveModel))]
    private ModelSummary? _activeModel;

    [ObservableProperty]
    private HealthResponse? _health;

    [ObservableProperty]
    private ServerSettings _serverSettings = new();

    public bool HasActiveDataset => ActiveDataset is not null;

    public bool HasActiveModel => ActiveModel is not null;

    /// <summary>Raised after a forecast was generated or deleted.</summary>
    public event EventHandler? ForecastsChanged;

    /// <summary>Raised after a model was trained or deleted.</summary>
    public event EventHandler? ModelsChanged;

    public async Task RefreshDatasetsAsync(CancellationToken ct = default)
    {
        var datasets = await _api.GetDatasetsAsync(ct);
        Datasets.Clear();
        foreach (var dataset in datasets)
        {
            Datasets.Add(dataset);
        }

        var preferred = ActiveDataset?.Id ?? Settings.ActiveDatasetId;
        var target = datasets.FirstOrDefault(d => d.Id == preferred) ?? datasets.FirstOrDefault();
        if (target is null)
        {
            ActiveDataset = null;
            ActiveModel = null;
        }
        else if (ActiveDataset?.Id != target.Id)
        {
            await ActivateDatasetAsync(target.Id, ct);
        }
    }

    public async Task ActivateDatasetAsync(long datasetId, CancellationToken ct = default)
    {
        var detail = await _api.GetDatasetAsync(datasetId, ct);
        ActiveDataset = detail;

        // The service names the first month that still needs a forecast: the last month itself when its sales stop
        // partway through, because training leaves such a month out. An older service does not say.
        if (detail.NextForecastMonth is { } next)
        {
            Options.SetDefaultStart(next);
        }
        else
        {
            Options.SetDefaultsFrom(detail.DateMax);
        }

        Settings.ActiveDatasetId = detail.Id;
        SaveSettings();
        await RefreshActiveModelAsync(ct);
    }

    public async Task RefreshActiveModelAsync(CancellationToken ct = default)
    {
        if (ActiveDataset is null)
        {
            ActiveModel = null;
            return;
        }

        var models = await _api.GetModelsAsync(ActiveDataset.Id, ct);
        ActiveModel = models.Where(m => m.Scope.Length == 0).OrderByDescending(m => m.CreatedAt).ThenByDescending(m => m.Id).FirstOrDefault();
    }

    public async Task<DatasetDetail> UploadAsync(string path, CancellationToken ct = default)
    {
        var detail = await _api.UploadDatasetAsync(path, null, ct);
        Settings.LastOpenFolder = Path.GetDirectoryName(path);
        ActiveDataset = null; // force activation of the new dataset
        Settings.ActiveDatasetId = detail.Id;
        await RefreshDatasetsAsync(ct);
        return detail;
    }

    public async Task DeleteDatasetAsync(long datasetId, CancellationToken ct = default)
    {
        await _api.DeleteDatasetAsync(datasetId, ct);
        if (ActiveDataset?.Id == datasetId)
        {
            ActiveDataset = null;
            ActiveModel = null;
            Settings.ActiveDatasetId = null;
        }

        await RefreshDatasetsAsync(ct);
        ForecastsChanged?.Invoke(this, EventArgs.Empty);
        ModelsChanged?.Invoke(this, EventArgs.Empty);
    }

    public async Task<ModelSummary> TrainAsync(TrainRequest request, CancellationToken ct = default)
    {
        var model = await _api.TrainModelAsync(request, ct);
        if (ActiveDataset?.Id == request.DatasetId && request.Scope.Length == 0)
        {
            ActiveModel = model;
        }

        ModelsChanged?.Invoke(this, EventArgs.Empty);
        return model;
    }

    /// <summary>Generates a forecast, training a model first when none exists for the dataset/category.</summary>
    public async Task<(ForecastDetail Forecast, bool TrainedModel)> GenerateForecastAsync(
        int startYear, int startMonth, int horizon, string scope = "", CancellationToken ct = default)
    {
        if (ActiveDataset is null)
        {
            throw new InvalidOperationException("Upload a sales CSV file first.");
        }

        var datasetId = ActiveDataset.Id;
        var models = await _api.GetModelsAsync(datasetId, ct);
        var model = models.Where(m => m.Scope == scope).OrderByDescending(m => m.CreatedAt).ThenByDescending(m => m.Id).FirstOrDefault();
        var trained = false;
        if (model is null)
        {
            model = await TrainAsync(new TrainRequest(datasetId, scope), ct);
            trained = true;
        }

        var forecast = await _api.CreateForecastAsync(
            new ForecastRequest(datasetId, model.Id, startYear, startMonth, horizon, scope), ct);
        ForecastsChanged?.Invoke(this, EventArgs.Empty);
        return (forecast, trained);
    }

    public async Task DeleteForecastAsync(long forecastId, CancellationToken ct = default)
    {
        await _api.DeleteForecastAsync(forecastId, ct);
        ForecastsChanged?.Invoke(this, EventArgs.Empty);
    }

    public async Task DeleteModelAsync(long modelId, CancellationToken ct = default)
    {
        await _api.DeleteModelAsync(modelId, ct);
        if (ActiveModel?.Id == modelId)
        {
            await RefreshActiveModelAsync(ct);
        }

        ModelsChanged?.Invoke(this, EventArgs.Empty);
        ForecastsChanged?.Invoke(this, EventArgs.Empty);
    }

    public void SaveSettings()
    {
        try
        {
            _store.Save(Settings);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            AppLog.Warn($"Settings could not be saved: {ex.Message}");
        }
    }
}
