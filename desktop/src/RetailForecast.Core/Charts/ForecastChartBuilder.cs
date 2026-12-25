using OxyPlot;
using OxyPlot.Axes;
using OxyPlot.Legends;
using OxyPlot.Series;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.Charts;

/// <summary>Colours of the forecast chart for one theme.</summary>
public sealed record ChartPalette(
    OxyColor Background,
    OxyColor Text,
    OxyColor SubtleText,
    OxyColor Grid,
    OxyColor Axis,
    OxyColor Historical,
    OxyColor Forecast,
    OxyColor Band)
{
    public static ChartPalette Light { get; } = new(
        Background: OxyColor.FromRgb(0xFF, 0xFF, 0xFF),
        Text: OxyColor.FromRgb(0x1F, 0x29, 0x37),
        SubtleText: OxyColor.FromRgb(0x4B, 0x55, 0x63),
        Grid: OxyColor.FromRgb(0xE5, 0xE7, 0xEB),
        Axis: OxyColor.FromRgb(0xD1, 0xD5, 0xDB),
        Historical: OxyColor.FromRgb(0x1A, 0x66, 0xE8),
        Forecast: OxyColor.FromRgb(0x2E, 0xA0, 0x4F),
        Band: OxyColor.FromAColor(0x2A, OxyColor.FromRgb(0x2E, 0xA0, 0x4F)));

    public static ChartPalette Dark { get; } = new(
        Background: OxyColor.FromRgb(0x16, 0x1A, 0x21),
        Text: OxyColor.FromRgb(0xE6, 0xE8, 0xEB),
        SubtleText: OxyColor.FromRgb(0xC9, 0xCE, 0xD6),
        Grid: OxyColor.FromRgb(0x2A, 0x30, 0x3A),
        Axis: OxyColor.FromRgb(0x3A, 0x41, 0x4D),
        Historical: OxyColor.FromRgb(0x2F, 0x6F, 0xF2),
        Forecast: OxyColor.FromRgb(0x3D, 0xC4, 0x5E),
        Band: OxyColor.FromAColor(0x30, OxyColor.FromRgb(0x3D, 0xC4, 0x5E)));

    public static ChartPalette For(AppTheme theme) => theme == AppTheme.Dark ? Dark : Light;
}

public static class ForecastChartBuilder
{
    public const string HistoricalTitle = "Historical Sales";
    public const string ForecastTitle = "Forecasted Sales";

    /// <summary>The band's legend entry, such as "95% prediction interval".</summary>
    public static string BandTitle(ForecastDetail forecast) => Format.IntervalLabel(forecast.IntervalWidth);

    /// <summary>
    /// Builds the "Sales Forecast" chart: historical months (solid line) followed by the
    /// forecast months (dashed line, joined to the last historical point) and the
    /// prediction interval band.
    /// </summary>
    public static PlotModel Build(ForecastDetail forecast, ChartPalette palette, bool forExport = false)
    {
        var history = forecast.History.OrderBy(h => h.Month).ToList();
        var points = forecast.Points.OrderBy(p => p.Month).ToList();
        var months = history.Select(h => h.Month).Concat(points.Select(p => p.Month)).Distinct().OrderBy(m => m).ToList();
        var index = months.Select((m, i) => (m, i)).ToDictionary(t => t.m, t => t.i);

        var model = new PlotModel
        {
            Background = forExport ? palette.Background : OxyColors.Transparent,
            PlotAreaBorderThickness = new OxyThickness(0),
            TextColor = palette.Text,
            DefaultFont = "Segoe UI",
            DefaultFontSize = forExport ? 11 : 12,
            Padding = new OxyThickness(4, 8, 16, 4),
            Title = forExport ? $"Sales Forecast – {Format.ScopeLabel(forecast.Scope)}" : null,
            TitleFontSize = 15,
            TitleFontWeight = FontWeights.Bold,
            IsLegendVisible = forExport,
        };

        if (forExport)
        {
            model.Legends.Add(new Legend
            {
                LegendPosition = LegendPosition.TopLeft,
                LegendPlacement = LegendPlacement.Outside,
                LegendOrientation = LegendOrientation.Horizontal,
                LegendTextColor = palette.Text,
                LegendBorderThickness = 0,
            });
        }

        var categoryAxis = new CategoryAxis
        {
            Position = AxisPosition.Bottom,
            ItemsSource = months.Select(Format.MonthLabel).ToList(),
            TextColor = palette.SubtleText,
            TicklineColor = palette.Axis,
            AxislineColor = palette.Axis,
            AxislineStyle = LineStyle.Solid,
            MajorGridlineStyle = LineStyle.Solid,
            MajorGridlineColor = palette.Grid,
            GapWidth = 0,
            IsPanEnabled = false,
            IsZoomEnabled = false,
            MajorStep = Math.Max(1, (int)Math.Ceiling(months.Count / 14.0)),
            Angle = months.Count > 16 ? -35 : 0,

            // Half a month of padding on both sides so the first and last markers are not clipped.
            Minimum = -0.5,
            Maximum = months.Count - 0.5,
        };
        model.Axes.Add(categoryAxis);

        var maxValue = Math.Max(
            history.Select(h => h.Units).DefaultIfEmpty(0).Max(),
            points.Select(p => p.Upper).DefaultIfEmpty(0).Max());
        var maximum = NiceCeiling(maxValue * 1.1);
        var step = NiceStep(maximum);
        model.Axes.Add(new LinearAxis
        {
            Position = AxisPosition.Left,
            Title = "Sales (Units)",
            TitleColor = palette.Text,
            TextColor = palette.SubtleText,
            Minimum = 0,
            Maximum = maximum,
            MajorStep = step,
            MinorStep = step / 2,
            MajorGridlineStyle = LineStyle.Solid,
            MajorGridlineColor = palette.Grid,
            AxislineColor = palette.Axis,
            TicklineColor = palette.Axis,
            LabelFormatter = Format.Compact,
            IsPanEnabled = false,
            IsZoomEnabled = false,
            MinimumPadding = 0,
        });

        if (points.Count > 0)
        {
            var band = new AreaSeries
            {
                Title = forExport ? BandTitle(forecast) : null,
                Color = OxyColors.Transparent,
                Color2 = OxyColors.Transparent,
                Fill = palette.Band,
                StrokeThickness = 0,
                RenderInLegend = forExport,
            };
            foreach (var p in points)
            {
                band.Points.Add(new DataPoint(index[p.Month], p.Upper));
                band.Points2.Add(new DataPoint(index[p.Month], p.Lower));
            }

            model.Series.Add(band);
        }

        var historical = new LineSeries
        {
            Title = HistoricalTitle,
            LineStyle = LineStyle.Solid,
            Color = palette.Historical,
            StrokeThickness = 2.5,
            MarkerType = MarkerType.Circle,
            MarkerSize = 4,
            MarkerFill = palette.Historical,
            TrackerFormatString = "{0}\n{2}: {4:N0} units",
        };
        foreach (var h in history)
        {
            historical.Points.Add(new DataPoint(index[h.Month], h.Units));
        }

        model.Series.Add(historical);

        var predicted = new LineSeries
        {
            Title = ForecastTitle,
            Color = palette.Forecast,
            StrokeThickness = 2.5,
            LineStyle = LineStyle.Dash,
            MarkerType = MarkerType.Circle,
            MarkerSize = 4,
            MarkerFill = palette.Forecast,
            TrackerFormatString = "{0}\n{2}: {4:N0} units",
        };

        // Join the dashed forecast line to the last historical month before the forecast starts.
        var anchor = history.LastOrDefault(h => points.Count == 0 || h.Month < points[0].Month);
        if (anchor is not null && points.Count > 0 && index[points[0].Month] == index[anchor.Month] + 1)
        {
            predicted.Points.Add(new DataPoint(index[anchor.Month], anchor.Units));
        }

        foreach (var p in points)
        {
            predicted.Points.Add(new DataPoint(index[p.Month], p.Predicted));
        }

        model.Series.Add(predicted);
        return model;
    }

    /// <summary>A round gridline step that splits 0..<paramref name="maximum"/> into at most six intervals.</summary>
    internal static double NiceStep(double maximum)
    {
        if (maximum <= 0)
        {
            return 1;
        }

        var magnitude = Math.Pow(10, Math.Floor(Math.Log10(maximum)));
        foreach (var factor in new[] { 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10 })
        {
            var step = factor * magnitude;
            if (maximum / step <= 6 + 1e-9)
            {
                return step;
            }
        }

        return maximum / 5;
    }

    internal static double NiceCeiling(double value)
    {
        if (value <= 0)
        {
            return 10;
        }

        var magnitude = Math.Pow(10, Math.Floor(Math.Log10(value)));
        var normalized = value / magnitude;
        double nice = normalized switch
        {
            <= 1 => 1,
            <= 1.5 => 1.5,
            <= 2 => 2,
            <= 2.5 => 2.5,
            <= 3 => 3,
            <= 4 => 4,
            <= 5 => 5,
            <= 6 => 6,
            <= 8 => 8,
            _ => 10,
        };
        return nice * magnitude;
    }
}
