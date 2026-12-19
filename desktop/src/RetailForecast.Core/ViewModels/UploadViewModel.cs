using System.Collections.ObjectModel;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

public sealed record MappingRow(string Field, string Column, string Method);

public sealed record LabelCountRow(string Label, int Count, string Examples);

public sealed record MergeRow(string Canonical, string Variants);

/// <summary>Upload CSV page: datasets list and the GPT preprocessing report of the selected dataset.</summary>
public sealed partial class UploadViewModel : PageViewModel
{
    private static readonly IReadOnlyDictionary<string, string> FieldNames = new Dictionary<string, string>
    {
        ["date"] = "Date",
        ["units"] = "Units sold",
        ["revenue"] = "Revenue",
        ["product"] = "Product",
        ["category"] = "Category",
        ["notes"] = "Notes",
    };

    private static readonly IReadOnlyDictionary<string, string> MethodNames = new Dictionary<string, string>
    {
        ["synonym"] = "Header name",
        ["fuzzy"] = "Similar header",
        ["gpt"] = "GPT semantic match",
        ["gpt2"] = "GPT-2 semantic match",
        ["content"] = "Column contents",
        ["override"] = "Manual mapping",
    };

    private readonly DashboardViewModel _dashboard;

    public UploadViewModel(Workspace workspace, DashboardViewModel dashboard, StatusService status, IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _dashboard = dashboard;
        Workspace.PropertyChanged += (_, e) =>
        {
            if (e.PropertyName == nameof(Workspace.ActiveDataset))
            {
                SelectedDataset = Workspace.Datasets.FirstOrDefault(d => d.Id == Workspace.ActiveDataset?.Id);
                ShowDetail(Workspace.ActiveDataset);
            }
        };
    }

    public override PageKey Key => PageKey.UploadCsv;

    public override string Title => "Upload CSV";

    public Workspace Workspace { get; }

    public ObservableCollection<DatasetSummary> Datasets => Workspace.Datasets;

    public ObservableCollection<MappingRow> MappingRows { get; } = [];

    public ObservableCollection<MergeRow> CategoryMerges { get; } = [];

    public ObservableCollection<LabelCountRow> NoteLabels { get; } = [];

    public ObservableCollection<string> Warnings { get; } = [];

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasSelection))]
    [NotifyCanExecuteChangedFor(nameof(DeleteSelectedCommand), nameof(ActivateSelectedCommand))]
    private DatasetSummary? _selectedDataset;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasDetail))]
    private DatasetDetail? _detail;

    [ObservableProperty]
    private string _summaryText = string.Empty;

    [ObservableProperty]
    private string _preprocessingText = string.Empty;

    public bool HasSelection => SelectedDataset is not null;

    public bool HasDetail => Detail is not null;

    public IAsyncRelayCommand BrowseCommand => _dashboard.BrowseCommand;

    public IAsyncRelayCommand<string?> UploadFileCommand => _dashboard.UploadFileCommand;

    public override async Task OnNavigatedToAsync()
    {
        await RunAsync("Loading datasets…", () => Workspace.RefreshDatasetsAsync(), showErrorDialog: false);
        SelectedDataset ??= Workspace.Datasets.FirstOrDefault(d => d.Id == Workspace.ActiveDataset?.Id);
        ShowDetail(Workspace.ActiveDataset);
    }

    partial void OnSelectedDatasetChanged(DatasetSummary? value)
    {
        if (value is not null && value.Id != Detail?.Id)
        {
            _ = LoadDetailAsync(value.Id);
        }
    }

    private async Task LoadDetailAsync(long id)
    {
        await RunAsync("Loading dataset…", async () => ShowDetail(await Workspace.Api.GetDatasetAsync(id)), showErrorDialog: false);
    }

    [RelayCommand(CanExecute = nameof(HasSelection))]
    private async Task ActivateSelectedAsync()
    {
        if (SelectedDataset is { } d)
        {
            await RunAsync("Activating dataset…", () => Workspace.ActivateDatasetAsync(d.Id), $"Active dataset: {d.OriginalFilename}");
        }
    }

    [RelayCommand(CanExecute = nameof(HasSelection))]
    private async Task DeleteSelectedAsync()
    {
        if (SelectedDataset is not { } d)
        {
            return;
        }

        if (!Dialogs.Confirm("Delete dataset", $"Delete '{d.OriginalFilename}' with all of its models and forecasts?"))
        {
            return;
        }

        if (await RunAsync("Deleting dataset…", () => Workspace.DeleteDatasetAsync(d.Id), $"Deleted {d.OriginalFilename}"))
        {
            ShowDetail(Workspace.ActiveDataset);
        }
    }

    internal void ShowDetail(DatasetDetail? detail)
    {
        Detail = detail;
        MappingRows.Clear();
        CategoryMerges.Clear();
        NoteLabels.Clear();
        Warnings.Clear();
        if (detail is null)
        {
            SummaryText = string.Empty;
            PreprocessingText = string.Empty;
            return;
        }

        SummaryText = $"{detail.RowCount:N0} valid rows ({detail.RejectedRows:N0} rejected) · {detail.MonthCount} months "
            + $"({Format.DateRange(detail.DateMin, detail.DateMax)}) · {detail.ProductCount} products · {detail.CategoryCount} categories";

        var pre = detail.Preprocessing;
        PreprocessingText = PreprocessingLabel(pre);

        foreach (var (field, column) in detail.ColumnMapping.OrderBy(kv => FieldOrder(kv.Key)))
        {
            var method = pre.ColumnMappingMethods is not null && pre.ColumnMappingMethods.TryGetValue(field, out var m) ? m : string.Empty;
            MappingRows.Add(new MappingRow(
                FieldNames.TryGetValue(field, out var name) ? name : field,
                column,
                MethodNames.TryGetValue(method, out var methodName) ? methodName : method));
        }

        foreach (var merge in pre.Categories?.Merges ?? [])
        {
            CategoryMerges.Add(new MergeRow(merge.Canonical, string.Join(", ", merge.Variants)));
        }

        if (pre.Notes is { } notes)
        {
            foreach (var label in new[] { "promotion", "disruption", "holiday", "other" })
            {
                var count = notes.LabelCounts.TryGetValue(label, out var c) ? c : 0;
                var examples = notes.Examples is not null && notes.Examples.TryGetValue(label, out var ex) ? string.Join(" · ", ex) : string.Empty;
                NoteLabels.Add(new LabelCountRow(char.ToUpperInvariant(label[0]) + label[1..], count, examples));
            }
        }

        foreach (var warning in detail.Warnings)
        {
            Warnings.Add(warning);
        }
    }

    /// <summary>Names what preprocessed the file: a current GPT model, GPT-2, or only the retail lexicon.</summary>
    internal static string PreprocessingLabel(PreprocessingSummary pre)
    {
        if (pre.UsedGpt)
        {
            var model = string.IsNullOrWhiteSpace(pre.Model) ? "chosen in Settings" : pre.Model;
            return $"Preprocessed with the GPT model {model} and the retail lexicon.";
        }

        return pre.UsedGpt2
            ? "Preprocessed with GPT-2 semantic analysis and the retail lexicon."
            : "Preprocessed with the rule-based retail lexicon (GPT disabled or unavailable).";
    }

    private static int FieldOrder(string field) => field switch
    {
        "date" => 0,
        "units" => 1,
        "revenue" => 2,
        "product" => 3,
        "category" => 4,
        _ => 5,
    };
}
