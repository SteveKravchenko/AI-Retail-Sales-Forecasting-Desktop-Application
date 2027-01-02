namespace RetailForecast.Core.Models;

// Data contracts of the forecasting REST API (snake_case JSON, see backend/app/schemas.py).

public sealed record DatabaseStatus(bool Connected, string Engine, string? Version, string? Error);

/// <summary>
/// Preprocessing engine. <see cref="Engine"/> is "gpt" (a current GPT model), "gpt2" or "lexicon"; with
/// <see cref="Provider"/> "openai" it names the fallback while the GPT server cannot be used.
/// </summary>
public sealed record LlmStatus(
    bool Enabled,
    string Engine,
    string? Model,
    bool Loaded,
    string? Error,
    string? Provider = null,
    string? Server = null,
    string? Fallback = null)
{
    public bool UsesGptServer => string.Equals(Provider, "openai", StringComparison.OrdinalIgnoreCase);
}

public sealed record HealthResponse(
    string Status,
    string Version,
    string AppName,
    DatabaseStatus Database,
    LlmStatus Llm,
    string ForecastingEngine,
    string? ProphetVersion,
    DateTime ServerTime)
{
    public bool IsHealthy => Status == "ok" && Database.Connected;
}

public sealed record CategoryMerge(string Canonical, IReadOnlyList<string> Variants);

public sealed record CategorySummary(int RawCount, int NormalizedCount, IReadOnlyList<CategoryMerge> Merges);

public sealed record NotesSummary(
    int RowsWithNotes,
    int DistinctNotes,
    IReadOnlyDictionary<string, int> LabelCounts,
    IReadOnlyDictionary<string, int>? Sources,
    IReadOnlyDictionary<string, IReadOnlyList<string>>? Examples);

public sealed record PreprocessingSummary(
    string Engine,
    CategorySummary? Categories,
    NotesSummary? Notes,
    IReadOnlyDictionary<string, string>? ColumnMappingMethods,
    string? DateFormat,
    string? Delimiter,
    string? Encoding,
    int? DurationMs,
    string? Model = null)
{
    public bool UsedGpt2 => string.Equals(Engine, "gpt2", StringComparison.OrdinalIgnoreCase);

    /// <summary>True when a current GPT model (named by <see cref="Model"/>) did the preprocessing.</summary>
    public bool UsedGpt => string.Equals(Engine, "gpt", StringComparison.OrdinalIgnoreCase);
}

public record DatasetSummary(
    long Id,
    string Name,
    string OriginalFilename,
    long SizeBytes,
    int RowCount,
    int RejectedRows,
    int ProductCount,
    int CategoryCount,
    DateOnly DateMin,
    DateOnly DateMax,
    double TotalUnits,
    int MonthCount,
    DateTime CreatedAt);

public sealed record DatasetDetail(
    long Id,
    string Name,
    string OriginalFilename,
    long SizeBytes,
    int RowCount,
    int RejectedRows,
    int ProductCount,
    int CategoryCount,
    DateOnly DateMin,
    DateOnly DateMax,
    double TotalUnits,
    int MonthCount,
    DateTime CreatedAt,
    IReadOnlyDictionary<string, string> ColumnMapping,
    PreprocessingSummary Preprocessing,
    IReadOnlyList<string> Warnings,
    IReadOnlyList<string> Categories,
    DateOnly? NextForecastMonth = null)
    : DatasetSummary(Id, Name, OriginalFilename, SizeBytes, RowCount, RejectedRows, ProductCount, CategoryCount,
        DateMin, DateMax, TotalUnits, MonthCount, CreatedAt);

public sealed record MonthlyPoint(
    DateOnly Month,
    double Units,
    double? Revenue,
    int RecordCount,
    double PromoIntensity,
    double DisruptionIntensity,
    double HolidayIntensity);

public sealed record MonthlySeries(long DatasetId, string Scope, IReadOnlyList<MonthlyPoint> Points);

// Error is the error the configurations were compared on (see CandidateMetrics).
public sealed record ErrorMetrics(double? Mape, double? Smape, double? Mae, double? Rmse, double? Accuracy, double? Error = null);

// A configuration that training compared. Engine is "prophet" or "seasonal_trend". Error is the average number of units
// it missed per month in the months the configurations were compared on, as a percentage of the average monthly sales;
// the lowest is chosen. Models trained by earlier versions have neither: they compared Prophet configurations by MAPE.
public sealed record CandidateMetrics(
    string SeasonalityMode,
    bool UseLlmFeatures,
    double? Mape,
    double? Smape,
    string? Engine = null,
    double? Error = null);

public sealed record ModelMetrics(
    int HoldoutMonths,
    double? Mape,
    double? Smape,
    double? Mae,
    double? Rmse,
    double? Accuracy,
    ErrorMetrics? Baseline,
    double? LlmImprovementPct,
    IReadOnlyList<string>? Regressors,
    IReadOnlyList<CandidateMetrics>? Candidates,
    // Models trained by earlier versions have neither: their candidates were compared on the hold-out months.
    int? SelectionWindows = null,
    bool? AccuracyOnUnseenMonths = null);

public sealed record ModelParams(
    string? SeasonalityMode,
    string? RequestedSeasonalityMode,
    double? ChangepointPriorScale,
    double? IntervalWidth,
    int? HoldoutMonths,
    string? RequestedEngine,
    bool? LlmFeaturesRequested);

public sealed record ModelSummary(
    long Id,
    long DatasetId,
    string? DatasetName,
    string Scope,
    string Engine,
    string Status,
    bool UseLlmFeatures,
    ModelMetrics Metrics,
    ModelParams Params,
    DateOnly TrainingStart,
    DateOnly TrainingEnd,
    int TrainingMonths,
    int DurationMs,
    DateTime CreatedAt,
    IReadOnlyList<string>? Warnings);

public sealed record TrainRequest(
    long DatasetId,
    string Scope = "",
    bool? UseLlmFeatures = null,
    int? HoldoutMonths = null,
    string SeasonalityMode = "auto",
    double ChangepointPriorScale = 0.05,
    string Engine = "auto");

public sealed record ForecastRequest(
    long? DatasetId,
    long? ModelId,
    int StartYear,
    int StartMonth,
    int HorizonMonths,
    string Scope = "");

public sealed record ForecastPoint(DateOnly Month, double Predicted, double Lower, double Upper, double? Actual);

public sealed record HistoryPoint(DateOnly Month, double Units);

public record ForecastSummary(
    long Id,
    long DatasetId,
    string? DatasetName,
    long ModelId,
    string Scope,
    DateOnly StartMonth,
    DateOnly EndMonth,
    int HorizonMonths,
    double TotalPredicted,
    string Engine,
    double? Accuracy,
    double? Mape,
    DateTime CreatedAt);

public sealed record ForecastDetail(
    long Id,
    long DatasetId,
    string? DatasetName,
    long ModelId,
    string Scope,
    DateOnly StartMonth,
    DateOnly EndMonth,
    int HorizonMonths,
    double TotalPredicted,
    string Engine,
    double? Accuracy,
    double? Mape,
    DateTime CreatedAt,
    IReadOnlyList<ForecastPoint> Points,
    IReadOnlyList<HistoryPoint> History,
    ModelMetrics? ModelMetrics,
    bool UsedLlmFeatures,
    // The prediction interval Lower and Upper cover, as the model was trained: 0.95 for 95%.
    // Older services do not send it; 80% is the width they train with unless Settings changed it.
    double IntervalWidth = 0.8)
    : ForecastSummary(Id, DatasetId, DatasetName, ModelId, Scope, StartMonth, EndMonth, HorizonMonths,
        TotalPredicted, Engine, Accuracy, Mape, CreatedAt);

public sealed record ForecastList(IReadOnlyList<ForecastSummary> Items, int Total);

public sealed record ServerSettings(
    bool LlmEnabled = true,
    int DefaultHorizonMonths = 3,
    double IntervalWidth = 0.8,
    int HistoryMonthsInChart = 12);

public sealed record DashboardSummary(
    int DatasetCount,
    int ModelCount,
    int ForecastCount,
    DatasetSummary? LatestDataset,
    ModelSummary? LatestModel,
    ForecastSummary? LatestForecast);
