using CommunityToolkit.Mvvm.ComponentModel;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.ViewModels;

public enum PageKey
{
    Dashboard,
    UploadCsv,
    TrainModel,
    GenerateForecast,
    ForecastHistory,
    Settings,
    About,
}

public interface INavigator
{
    void NavigateTo(PageKey key);

    /// <summary>Shows a forecast on the results page, highlighting <paramref name="highlight"/> in the sidebar.</summary>
    void ShowForecast(ForecastDetail forecast, PageKey highlight = PageKey.GenerateForecast);
}

public interface IPageViewModel
{
    PageKey Key { get; }

    string Title { get; }

    Task OnNavigatedToAsync();
}

/// <summary>Base class for pages: consistent busy handling and error reporting.</summary>
public abstract class PageViewModel : ObservableObject, IPageViewModel
{
    protected PageViewModel(StatusService status, IDialogService dialogs)
    {
        Status = status;
        Dialogs = dialogs;
    }

    public StatusService Status { get; }

    protected IDialogService Dialogs { get; }

    public abstract PageKey Key { get; }

    public abstract string Title { get; }

    public virtual Task OnNavigatedToAsync() => Task.CompletedTask;

    /// <summary>Runs an operation with the global busy indicator; errors go to the status bar (and a dialog).</summary>
    protected async Task<bool> RunAsync(string busyText, Func<Task> action, string? successMessage = null, bool showErrorDialog = true)
    {
        using (Status.BeginBusy(busyText))
        {
            try
            {
                await action();
                if (successMessage is not null)
                {
                    Status.Success(successMessage);
                }

                return true;
            }
            catch (ApiException ex)
            {
                Status.Error(ex.Message);
                if (showErrorDialog)
                {
                    Dialogs.ShowError(Title, ex.Message);
                }
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or InvalidOperationException)
            {
                AppLog.Error($"{Title}: {busyText}", ex);
                Status.Error(ex.Message);
                if (showErrorDialog)
                {
                    Dialogs.ShowError(Title, ex.Message);
                }
            }

            return false;
        }
    }
}

/// <summary>Start month and duration shared by the dashboard and the forecast page.</summary>
public sealed partial class ForecastOptions : ObservableObject
{
    public static readonly IReadOnlyList<Option<int>> HorizonOptions =
        new[] { 3, 6, 12 }.Select(m => new Option<int>(m, Format.HorizonLabel(m))).ToArray();

    public static readonly IReadOnlyList<Option<int>> MonthOptions =
        Enumerable.Range(1, 12).Select(m => new Option<int>(m, Format.MonthNames[m - 1])).ToArray();

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(StartMonthDate), nameof(StartLabel))]
    private int _startYear = DateTime.Today.Year;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(StartMonthDate), nameof(StartLabel))]
    private int _startMonth = DateTime.Today.Month;

    [ObservableProperty]
    private int _horizonMonths = 3;

    public System.Collections.ObjectModel.ObservableCollection<int> Years { get; } = [];

    public IReadOnlyList<Option<int>> Horizons => HorizonOptions;

    public IReadOnlyList<Option<int>> Months => MonthOptions;

    public DateOnly StartMonthDate
    {
        get => new(StartYear, StartMonth, 1);
        set
        {
            EnsureYear(value.Year);
            StartYear = value.Year;
            StartMonth = value.Month;
        }
    }

    public string StartLabel => Format.MonthLabel(StartMonthDate);

    public ForecastOptions()
    {
        SetYearRange(DateTime.Today.Year - 1, DateTime.Today.Year + 3);
    }

    /// <summary>Default the start to the month after the last month of history.</summary>
    public void SetDefaultsFrom(DateOnly lastHistoryDay) =>
        SetDefaultStart(new DateOnly(lastHistoryDay.Year, lastHistoryDay.Month, 1).AddMonths(1));

    /// <summary>Default the start to the month of <paramref name="month"/>, the first month that still needs a forecast.</summary>
    public void SetDefaultStart(DateOnly month)
    {
        var first = new DateOnly(month.Year, month.Month, 1);
        SetYearRange(first.Year - 2, first.Year + 3);
        StartMonthDate = first;
    }

    private void SetYearRange(int from, int to)
    {
        Years.Clear();
        for (var y = from; y <= to; y++)
        {
            Years.Add(y);
        }
    }

    private void EnsureYear(int year)
    {
        if (Years.Contains(year))
        {
            return;
        }

        var index = 0;
        while (index < Years.Count && Years[index] < year)
        {
            index++;
        }

        Years.Insert(index, year);
    }
}
