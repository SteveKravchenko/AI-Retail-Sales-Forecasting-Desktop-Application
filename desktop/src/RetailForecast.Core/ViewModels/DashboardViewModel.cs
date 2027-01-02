using System.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

/// <summary>Dashboard: upload sales data, choose forecast options, train and forecast.</summary>
public sealed partial class DashboardViewModel : PageViewModel
{
    private readonly INavigator _navigator;
    private readonly IThemeService _theme;

    public DashboardViewModel(Workspace workspace, INavigator navigator, IThemeService theme, StatusService status, IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _navigator = navigator;
        _theme = theme;
        Workspace.PropertyChanged += OnWorkspaceChanged;
        _theme.ThemeChanged += (_, _) => OnPropertyChanged(nameof(IsDarkTheme));
    }

    public override PageKey Key => PageKey.Dashboard;

    public override string Title => "Dashboard";

    public Workspace Workspace { get; }

    public ForecastOptions Options => Workspace.Options;

    public bool HasDataset => Workspace.ActiveDataset is not null;

    public string FileName => Workspace.ActiveDataset?.OriginalFilename ?? string.Empty;

    public string FileSizeText => Workspace.ActiveDataset is { } d ? Format.FileSize(d.SizeBytes) : string.Empty;

    public string FileDetailsText => Workspace.ActiveDataset is { } d
        ? $"{d.RowCount:N0} rows · {Format.DateRange(d.DateMin, d.DateMax)} · {d.CategoryCount} categories"
        : string.Empty;

    public string ModelStatusText
    {
        get
        {
            if (Workspace.ActiveDataset is null)
            {
                return "Upload a CSV file with historical sales to get started.";
            }

            if (Workspace.ActiveModel is not { } model)
            {
                return "No model trained yet for this dataset.";
            }

            var llm = model.UseLlmFeatures ? " + store-note events" : string.Empty;
            return $"Model ready: {Format.EngineLabel(model.Engine)}{llm} · hold-out accuracy {Format.Percent(model.Metrics.Accuracy)}";
        }
    }

    public bool IsDarkTheme => _theme.Current == AppTheme.Dark;

    [RelayCommand]
    private async Task BrowseAsync()
    {
        var path = Dialogs.OpenCsvFile(Workspace.Settings.LastOpenFolder);
        if (path is not null)
        {
            await UploadFileAsync(path);
        }
    }

    /// <summary>Uploads a file chosen with the dialog or dropped onto the drop zone.</summary>
    [RelayCommand]
    public async Task UploadFileAsync(string? path)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            return;
        }

        if (!IsSupportedFile(path))
        {
            Dialogs.ShowError("Upload CSV", UnsupportedFileMessage);
            return;
        }

        DatasetDetail? detail = null;
        var ok = await RunAsync($"Uploading {Path.GetFileName(path)} and running GPT preprocessing…", async () =>
        {
            detail = await Workspace.UploadAsync(path);
        });
        if (ok && detail is not null)
        {
            var warnings = detail.Warnings.Count > 0 ? $" ({detail.Warnings.Count} warning(s))" : string.Empty;
            Status.Success($"Uploaded {detail.OriginalFilename}: {detail.RowCount:N0} rows, {detail.MonthCount} months{warnings}");
        }
    }

    /// <summary>The file types the forecasting service reads.</summary>
    public static readonly IReadOnlyList<string> SupportedExtensions = [".csv", ".tsv", ".txt", ".xlsx"];

    public const string UnsupportedFileMessage =
        "Please choose a file with historical sales data: a CSV file (.csv), a tab-separated file (.tsv or .txt) "
        + "or an Excel workbook (.xlsx). Save older Excel files (.xls) as an Excel Workbook first.";

    public static bool IsSupportedFile(string path) =>
        SupportedExtensions.Any(extension => path.EndsWith(extension, StringComparison.OrdinalIgnoreCase));

    [RelayCommand]
    private async Task RemoveDatasetAsync()
    {
        if (Workspace.ActiveDataset is not { } dataset)
        {
            return;
        }

        if (!Dialogs.Confirm("Remove dataset", $"Remove '{dataset.OriginalFilename}' together with its models and forecasts?"))
        {
            return;
        }

        await RunAsync("Removing dataset…", () => Workspace.DeleteDatasetAsync(dataset.Id), $"Removed {dataset.OriginalFilename}");
    }

    [RelayCommand]
    private async Task TrainModelAsync()
    {
        if (Workspace.ActiveDataset is not { } dataset)
        {
            Dialogs.ShowInfo("Train Model", "Upload a sales CSV file first.");
            return;
        }

        ModelSummary? model = null;
        var ok = await RunAsync("Training a forecasting model…", async () =>
        {
            model = await Workspace.TrainAsync(new TrainRequest(dataset.Id));
        });
        if (ok && model is not null)
        {
            Status.Success($"Model trained · hold-out accuracy {Format.Percent(model.Metrics.Accuracy)} (MAPE {Format.Percent(model.Metrics.Mape)})");
        }
    }

    [RelayCommand]
    private async Task GenerateForecastAsync()
    {
        if (Workspace.ActiveDataset is null)
        {
            Dialogs.ShowInfo("Generate Forecast", "Upload a sales CSV file first.");
            return;
        }

        ForecastDetail? forecast = null;
        var ok = await RunAsync("Generating forecast…", async () =>
        {
            (forecast, _) = await Workspace.GenerateForecastAsync(Options.StartYear, Options.StartMonth, Options.HorizonMonths);
        });
        if (ok && forecast is not null)
        {
            Status.Success("Forecast generated successfully");
            _navigator.ShowForecast(forecast);
        }
    }

    [RelayCommand]
    private void ToggleTheme()
    {
        _theme.Apply(_theme.Current == AppTheme.Dark ? AppTheme.Light : AppTheme.Dark);
        Workspace.Settings.Theme = _theme.Current;
        Workspace.SaveSettings();
    }

    private void OnWorkspaceChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(Workspace.ActiveDataset) or nameof(Workspace.ActiveModel))
        {
            OnPropertyChanged(nameof(HasDataset));
            OnPropertyChanged(nameof(FileName));
            OnPropertyChanged(nameof(FileSizeText));
            OnPropertyChanged(nameof(FileDetailsText));
            OnPropertyChanged(nameof(ModelStatusText));
        }
    }
}
