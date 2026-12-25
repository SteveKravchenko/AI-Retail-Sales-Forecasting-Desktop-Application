using System.Collections.ObjectModel;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using OxyPlot;
using RetailForecast.Core.Charts;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

/// <summary>A month of the forecast table. <c>RangeText</c> is its tooltip: "95% prediction interval: 18,916 – 19,513 units".</summary>
public sealed record ForecastRow(string Month, string Predicted, string Range, string? Actual, string RangeText);

/// <summary>Forecast Results page (chart + monthly table + export).</summary>
public sealed partial class ForecastViewModel : PageViewModel
{
    private readonly IThemeService _theme;
    private readonly IForecastExporter _exporter;
    private readonly IShellService _shell;

    public ForecastViewModel(
        Workspace workspace,
        IThemeService theme,
        IForecastExporter exporter,
        IShellService shell,
        StatusService status,
        IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _theme = theme;
        _exporter = exporter;
        _shell = shell;
        _theme.ThemeChanged += (_, _) => RebuildChart();
        Workspace.PropertyChanged += (_, e) =>
        {
            if (e.PropertyName == nameof(Workspace.ActiveDataset))
            {
                RefreshScopes();
            }
        };
        RefreshScopes();
    }

    public override PageKey Key => PageKey.GenerateForecast;

    public override string Title => "Forecast Results";

    public Workspace Workspace { get; }

    public ForecastOptions Options => Workspace.Options;

    public ObservableCollection<Option<string>> Scopes { get; } = [];

    public ObservableCollection<ForecastRow> LeftRows { get; } = [];

    public ObservableCollection<ForecastRow> RightRows { get; } = [];

    public IReadOnlyList<Option<ExportFormat>> ExportFormats { get; } =
    [
        new(ExportFormat.Csv, "Export as CSV"),
        new(ExportFormat.Excel, "Export as Excel (.xlsx)"),
        new(ExportFormat.Png, "Export chart as PNG"),
        new(ExportFormat.Pdf, "Export PDF report"),
    ];

    [ObservableProperty]
    private Option<string>? _selectedScope;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasForecast), nameof(SummaryText), nameof(ModelText), nameof(IntervalHint))]
    [NotifyCanExecuteChangedFor(nameof(ExportCommand))]
    private ForecastDetail? _forecast;

    [ObservableProperty]
    private PlotModel? _chart;

    public bool HasForecast => Forecast is not null;

    public string SummaryText => Forecast is { } f
        ? $"{Format.ScopeLabel(f.Scope)} · {Format.DateRange(f.StartMonth, f.EndMonth)} · total {Format.Units(f.TotalPredicted)} units"
        : "Choose a start month and duration, then select Generate.";

    public string ModelText => Forecast is { } f
        ? $"{Format.EngineLabel(f.Engine)}{(f.UsedLlmFeatures ? " + store-note events" : string.Empty)} · hold-out accuracy {Format.Percent(f.Accuracy)}"
        : string.Empty;

    /// <summary>The note under the table, naming the interval the forecast's model was trained with.</summary>
    public string IntervalHint => Forecast is { } f
        ? $"Hover a month to see the {Format.IntervalLabel(f.IntervalWidth)}. Use Export for the full table with lower and upper bounds."
        : string.Empty;

    /// <summary>Start month as a DateTime for the month picker control.</summary>
    public DateTime StartMonthValue
    {
        get => Options.StartMonthDate.ToDateTime(TimeOnly.MinValue);
        set
        {
            Options.StartMonthDate = DateOnly.FromDateTime(value);
            OnPropertyChanged();
        }
    }

    public override async Task OnNavigatedToAsync()
    {
        OnPropertyChanged(nameof(StartMonthValue));
        if (Workspace.Datasets.Count == 0)
        {
            await RunAsync("Loading datasets…", () => Workspace.RefreshDatasetsAsync(), showErrorDialog: false);
            RefreshScopes();
        }
    }

    public void Show(ForecastDetail forecast)
    {
        Forecast = forecast;
        Options.StartMonthDate = forecast.StartMonth;
        Options.HorizonMonths = forecast.HorizonMonths;
        SelectedScope = Scopes.FirstOrDefault(s => s.Value == forecast.Scope) ?? SelectedScope;
        OnPropertyChanged(nameof(StartMonthValue));

        LeftRows.Clear();
        RightRows.Clear();
        var points = forecast.Points.OrderBy(p => p.Month).ToList();
        var half = (points.Count + 1) / 2;
        var interval = Format.IntervalLabel(forecast.IntervalWidth);
        for (var i = 0; i < points.Count; i++)
        {
            var p = points[i];
            var range = $"{Format.Units(p.Lower)} – {Format.Units(p.Upper)}";
            var row = new ForecastRow(
                Format.MonthLabel(p.Month),
                Format.Units(p.Predicted),
                range,
                p.Actual is null ? null : Format.Units(p.Actual.Value),
                $"{interval}: {range} units");
            (i < half ? LeftRows : RightRows).Add(row);
        }

        RebuildChart();
    }

    private void RebuildChart()
    {
        Chart = Forecast is null ? null : ForecastChartBuilder.Build(Forecast, ChartPalette.For(_theme.Current));
    }

    private void RefreshScopes()
    {
        var current = SelectedScope?.Value ?? string.Empty;
        Scopes.Clear();
        Scopes.Add(new Option<string>(string.Empty, "All products"));
        foreach (var category in Workspace.ActiveDataset?.Categories ?? [])
        {
            Scopes.Add(new Option<string>(category, category));
        }

        SelectedScope = Scopes.FirstOrDefault(s => s.Value == current) ?? Scopes[0];
    }

    [RelayCommand]
    private async Task GenerateAsync()
    {
        if (Workspace.ActiveDataset is null)
        {
            Dialogs.ShowInfo("Generate Forecast", "Upload a sales CSV file first (Dashboard or Upload CSV).");
            return;
        }

        var scope = SelectedScope?.Value ?? string.Empty;
        ForecastDetail? forecast = null;
        var trained = false;
        var ok = await RunAsync("Generating forecast…", async () =>
        {
            (forecast, trained) = await Workspace.GenerateForecastAsync(Options.StartYear, Options.StartMonth, Options.HorizonMonths, scope);
        });
        if (ok && forecast is not null)
        {
            Show(forecast);
            Status.Success(trained ? "Model trained and forecast generated successfully" : "Forecast generated successfully");
        }
    }

    private bool CanExport() => Forecast is not null;

    [RelayCommand(CanExecute = nameof(CanExport))]
    private async Task ExportAsync(ExportFormat format)
    {
        if (Forecast is not { } forecast)
        {
            return;
        }

        var path = Dialogs.SaveFile(
            ForecastExporter.DefaultFileName(forecast, format),
            ForecastExporter.FileFilter(format),
            Workspace.Settings.LastExportFolder);
        if (path is null)
        {
            return;
        }

        var palette = ChartPalette.For(_theme.Current);
        var ok = await RunAsync($"Exporting {format}…", () => Task.Run(() => _exporter.Export(forecast, format, path, palette)));
        if (ok)
        {
            Workspace.Settings.LastExportFolder = Path.GetDirectoryName(path);
            Workspace.SaveSettings();
            Status.Success($"Exported to {Path.GetFileName(path)}");
            if (Dialogs.Confirm("Export complete", $"Saved {Path.GetFileName(path)}.\n\nOpen the file now?"))
            {
                _shell.Open(path);
            }
        }
    }
}
