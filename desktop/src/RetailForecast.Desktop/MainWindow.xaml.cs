using System.ComponentModel;
using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using RetailForecast.Core.Services;
using RetailForecast.Core.ViewModels;
using RetailForecast.Desktop.Services;

namespace RetailForecast.Desktop;

public partial class MainWindow : Window
{
    private readonly MainViewModel _viewModel;
    private readonly ThemeService _theme;
    private bool _closingConfirmed;

    public MainWindow(MainViewModel viewModel, ThemeService theme)
    {
        _viewModel = viewModel;
        _theme = theme;
        InitializeComponent();
        DataContext = viewModel;
        viewModel.ExitRequested += (_, _) => Close();
        SourceInitialized += (_, _) => ThemeService.ApplyTitleBar(this, _theme.Current == AppTheme.Dark);
        Loaded += OnLoaded;
    }

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        try
        {
            await _viewModel.InitializeAsync();
            if (App.Options.CaptureFolder is { } folder)
            {
                await CaptureAllPagesAsync(folder);
                Application.Current.Shutdown(0);
            }
        }
        catch (Exception ex)
        {
            AppLog.Error("Initialization failed", ex);
            if (App.Options.CaptureFolder is not null)
            {
                Application.Current.Shutdown(3);
                return;
            }

            MessageBox.Show(this, ex.Message, Title, MessageBoxButton.OK, MessageBoxImage.Error);
        }
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        if (!_closingConfirmed && App.Options.CaptureFolder is null && !_viewModel.ConfirmClose())
        {
            e.Cancel = true;
            return;
        }

        _closingConfirmed = true;
        base.OnClosing(e);
    }

    /// <summary>Renders every page in both themes to PNG (used by CI and for documentation screenshots).</summary>
    private async Task CaptureAllPagesAsync(string folder)
    {
        var original = _theme.Current;
        foreach (var theme in new[] { AppTheme.Light, AppTheme.Dark })
        {
            _theme.Apply(theme);
            foreach (var key in Enum.GetValues<PageKey>())
            {
                await _viewModel.NavigateCommand.ExecuteAsync(key);
                if (key == PageKey.GenerateForecast && _viewModel.Workspace.HasActiveDataset)
                {
                    var forecastPage = (ForecastViewModel)_viewModel.CurrentPage!;
                    if (!forecastPage.HasForecast)
                    {
                        await ShowOrGenerateYearForecastAsync(forecastPage);
                    }
                }

                await WaitForIdleAsync();
                Save(Path.Combine(folder, $"{(int)key + 1:00}-{key}-{theme}.png".ToLowerInvariant()));
            }
        }

        _theme.Apply(original);
    }

    /// <summary>Reuses the newest stored 12-month forecast so repeated captures do not fill the history.</summary>
    private async Task ShowOrGenerateYearForecastAsync(ForecastViewModel page)
    {
        var workspace = _viewModel.Workspace;
        var stored = await workspace.Api.GetForecastsAsync(workspace.ActiveDataset!.Id, limit: 20);
        var year = stored.Items.FirstOrDefault(f => f.HorizonMonths == 12 && f.Scope.Length == 0);
        if (year is not null)
        {
            page.Show(await workspace.Api.GetForecastAsync(year.Id));
            return;
        }

        workspace.Options.HorizonMonths = 12;
        await page.GenerateCommand.ExecuteAsync(null);
    }

    private async Task WaitForIdleAsync()
    {
        for (var i = 0; i < 50 && _viewModel.Status.IsBusy; i++)
        {
            await Task.Delay(100);
        }

        await Task.Delay(400);
        await Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
    }

    private void Save(string path)
    {
        var content = (FrameworkElement)Content;
        var dpi = VisualTreeHelper.GetDpi(this);
        var bitmap = new RenderTargetBitmap(
            (int)Math.Ceiling(content.ActualWidth * dpi.DpiScaleX),
            (int)Math.Ceiling(content.ActualHeight * dpi.DpiScaleY),
            dpi.PixelsPerInchX,
            dpi.PixelsPerInchY,
            PixelFormats.Pbgra32);
        var visual = new DrawingVisual();
        using (var dc = visual.RenderOpen())
        {
            dc.DrawRectangle((Brush)FindResource("Brush.Window"), null, new Rect(0, 0, content.ActualWidth, content.ActualHeight));
            dc.DrawRectangle(new VisualBrush(content), null, new Rect(0, 0, content.ActualWidth, content.ActualHeight));
        }

        bitmap.Render(visual);
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(bitmap));
        using var stream = File.Create(path);
        encoder.Save(stream);
        AppLog.Info($"Captured {path}");
    }
}
