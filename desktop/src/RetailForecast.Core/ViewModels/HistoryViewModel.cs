using System.Collections.ObjectModel;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

public sealed record HistoryRow(
    long Id,
    string Created,
    string Dataset,
    string Scope,
    string Period,
    string Horizon,
    string Total,
    string Engine,
    string Accuracy)
{
    public bool Matches(string text) =>
        string.IsNullOrWhiteSpace(text)
        || $"{Id} {Created} {Dataset} {Scope} {Period} {Horizon} {Engine}".Contains(text.Trim(), StringComparison.OrdinalIgnoreCase);
}

/// <summary>Forecast History page: every saved forecast, searchable, re-openable and deletable.</summary>
public sealed partial class HistoryViewModel : PageViewModel
{
    private readonly INavigator _navigator;
    private readonly List<HistoryRow> _all = [];
    private bool _stale = true;

    public HistoryViewModel(Workspace workspace, INavigator navigator, StatusService status, IDialogService dialogs)
        : base(status, dialogs)
    {
        Workspace = workspace;
        _navigator = navigator;
        Workspace.ForecastsChanged += (_, _) => _stale = true;
    }

    public override PageKey Key => PageKey.ForecastHistory;

    public override string Title => "Forecast History";

    public Workspace Workspace { get; }

    public ObservableCollection<HistoryRow> Rows { get; } = [];

    [ObservableProperty]
    [NotifyCanExecuteChangedFor(nameof(OpenCommand), nameof(DeleteCommand))]
    private HistoryRow? _selected;

    [ObservableProperty]
    private string _searchText = string.Empty;

    [ObservableProperty]
    private int _total;

    public bool IsEmpty => Rows.Count == 0;

    public string CountText => Rows.Count == _all.Count
        ? $"{Total:N0} forecast(s)"
        : $"{Rows.Count:N0} of {Total:N0} forecast(s)";

    public override async Task OnNavigatedToAsync()
    {
        if (_stale || _all.Count == 0)
        {
            await RefreshAsync();
        }
    }

    partial void OnSearchTextChanged(string value) => ApplyFilter();

    [RelayCommand]
    private async Task RefreshAsync()
    {
        await RunAsync("Loading forecast history…", async () =>
        {
            var list = await Workspace.Api.GetForecastsAsync(limit: 500);
            _all.Clear();
            _all.AddRange(list.Items.Select(ToRow));
            Total = list.Total;
            _stale = false;
            ApplyFilter();
        }, showErrorDialog: false);
    }

    internal static HistoryRow ToRow(ForecastSummary f) => new(
        f.Id,
        Format.Timestamp(f.CreatedAt),
        f.DatasetName ?? $"Dataset #{f.DatasetId}",
        Format.ScopeLabel(f.Scope),
        Format.DateRange(f.StartMonth, f.EndMonth),
        Format.HorizonLabel(f.HorizonMonths),
        Format.Units(f.TotalPredicted),
        Format.EngineLabel(f.Engine),
        Format.Percent(f.Accuracy));

    private void ApplyFilter()
    {
        var keep = Selected?.Id;
        Rows.Clear();
        foreach (var row in _all.Where(r => r.Matches(SearchText)))
        {
            Rows.Add(row);
        }

        Selected = Rows.FirstOrDefault(r => r.Id == keep);
        OnPropertyChanged(nameof(IsEmpty));
        OnPropertyChanged(nameof(CountText));
    }

    private bool HasSelection(HistoryRow? row) => (row ?? Selected) is not null;

    [RelayCommand(CanExecute = nameof(HasSelection))]
    private async Task OpenAsync(HistoryRow? row)
    {
        row ??= Selected;
        if (row is null)
        {
            return;
        }

        ForecastDetail? detail = null;
        if (await RunAsync($"Opening forecast #{row.Id}…", async () => detail = await Workspace.Api.GetForecastAsync(row.Id)) && detail is not null)
        {
            _navigator.ShowForecast(detail, PageKey.ForecastHistory);
        }
    }

    [RelayCommand(CanExecute = nameof(HasSelection))]
    private async Task DeleteAsync(HistoryRow? row)
    {
        row ??= Selected;
        if (row is null || !Dialogs.Confirm("Delete forecast", $"Delete forecast #{row.Id} ({row.Period})?"))
        {
            return;
        }

        if (await RunAsync("Deleting forecast…", () => Workspace.DeleteForecastAsync(row.Id), $"Deleted forecast #{row.Id}"))
        {
            _all.RemoveAll(r => r.Id == row.Id);
            Total = Math.Max(0, Total - 1);
            _stale = false;
            ApplyFilter();
        }
    }
}
