using ClosedXML.Excel;
using OxyPlot;
using OxyPlot.Axes;
using OxyPlot.Series;
using RetailForecast.Core.Charts;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.Tests;

public class ForecastChartBuilderTests
{
    [Fact]
    public void Builds_historical_and_forecast_series_like_the_mockup()
    {
        var forecast = Fixtures.Forecast12;

        var model = ForecastChartBuilder.Build(forecast, ChartPalette.Dark);

        var lines = model.Series.OfType<LineSeries>().Where(s => s is not AreaSeries).ToList();
        var historical = lines.Single(s => s.Title == ForecastChartBuilder.HistoricalTitle);
        var predicted = lines.Single(s => s.Title == ForecastChartBuilder.ForecastTitle);
        Assert.Equal(LineStyle.Solid, historical.LineStyle);
        Assert.Equal(LineStyle.Dash, predicted.LineStyle);
        Assert.Equal(ChartPalette.Dark.Historical, historical.Color);
        Assert.Equal(ChartPalette.Dark.Forecast, predicted.Color);
        Assert.Equal(forecast.History.Count, historical.Points.Count);

        // The forecast line starts at the last historical point so the two lines connect.
        Assert.Equal(forecast.Points.Count + 1, predicted.Points.Count);
        Assert.Equal(historical.Points[^1], predicted.Points[0]);
        Assert.Contains(model.Series, s => s is AreaSeries);
    }

    [Fact]
    public void Axes_show_months_and_units()
    {
        var forecast = Fixtures.Forecast12;

        var model = ForecastChartBuilder.Build(forecast, ChartPalette.Light);

        var months = model.Axes.OfType<CategoryAxis>().Single();
        var labels = months.ItemsSource.Cast<string>().ToList();
        Assert.Equal("Jan 2024", labels[0]);
        Assert.Equal("Dec 2025", labels[^1]);
        Assert.Equal(forecast.History.Count + forecast.Points.Count, labels.Count);

        var units = model.Axes.OfType<LinearAxis>().Single(a => a is not CategoryAxis);
        Assert.Equal("Sales (Units)", units.Title);
        Assert.Equal(0, units.Minimum);
        Assert.True(units.Maximum >= forecast.Points.Max(p => p.Upper));
        Assert.Equal("30K", units.LabelFormatter!(30000));
    }

    [Fact]
    public void Export_variant_has_title_legend_and_background()
    {
        var model = ForecastChartBuilder.Build(Fixtures.Forecast3, ChartPalette.Light, forExport: true);

        Assert.StartsWith("Sales Forecast", model.Title);
        Assert.True(model.IsLegendVisible);
        Assert.Equal(ChartPalette.Light.Background, model.Background);
    }

    [Fact]
    public void Export_legend_names_the_prediction_interval()
    {
        static string? BandTitle(PlotModel model) => model.Series.OfType<AreaSeries>().Single().Title;

        Assert.Equal("95% prediction interval", BandTitle(ForecastChartBuilder.Build(Fixtures.Forecast3 with { IntervalWidth = 0.95 }, ChartPalette.Light, forExport: true)));
        Assert.Equal("80% prediction interval", BandTitle(ForecastChartBuilder.Build(Fixtures.Forecast3, ChartPalette.Light, forExport: true)));
        Assert.Null(BandTitle(ForecastChartBuilder.Build(Fixtures.Forecast3, ChartPalette.Light))); // the page has its own legend
    }

    [Theory]
    [InlineData(0, 10)]
    [InlineData(7, 8)]
    [InlineData(27_000, 30_000)]
    [InlineData(43_632 * 1.1, 50_000)]
    [InlineData(1_150_000, 1_500_000)]
    public void Nice_ceiling(double value, double expected) => Assert.Equal(expected, ForecastChartBuilder.NiceCeiling(value));

    [Theory]
    [InlineData(50_000, 10_000)]
    [InlineData(30_000, 5_000)]
    [InlineData(1_500_000, 250_000)]
    [InlineData(8, 2)]
    [InlineData(0, 1)]
    public void Nice_step(double maximum, double expected) => Assert.Equal(expected, ForecastChartBuilder.NiceStep(maximum));

    [Fact]
    public void First_and_last_months_are_not_clipped()
    {
        var forecast = Fixtures.Forecast12;
        var months = ForecastChartBuilder.Build(forecast, ChartPalette.Light).Axes.OfType<CategoryAxis>().Single();
        Assert.Equal(-0.5, months.Minimum);
        Assert.Equal(forecast.History.Count + forecast.Points.Count - 0.5, months.Maximum);
    }

    [Fact]
    public void Unfinished_last_month_is_not_drawn_as_a_drop_in_sales()
    {
        // Sales stop on 10 January 2025. Those ten days are neither history nor January's actual, so the history line
        // ends with December's whole month and January shows only its forecast.
        var forecast = Fixtures.ForecastAfterUnfinishedMonth;

        var model = ForecastChartBuilder.Build(forecast, ChartPalette.Light);

        var labels = model.Axes.OfType<CategoryAxis>().Single().ItemsSource.Cast<string>().ToList();
        var lines = model.Series.OfType<LineSeries>().Where(s => s is not AreaSeries).ToList();
        var historical = lines.Single(s => s.Title == ForecastChartBuilder.HistoricalTitle);
        var predicted = lines.Single(s => s.Title == ForecastChartBuilder.ForecastTitle);
        Assert.Equal("Dec 2024", labels[(int)historical.Points[^1].X]);
        Assert.Equal(39582, historical.Points[^1].Y);
        Assert.Equal(historical.Points[^1], predicted.Points[0]);
        Assert.Equal("Jan 2025", labels[(int)predicted.Points[1].X]);
        Assert.Equal(18564, predicted.Points[1].Y);
        Assert.Single(labels, l => l == "Jan 2025");
    }

    [Fact]
    public void Palettes_follow_the_theme()
    {
        Assert.Same(ChartPalette.Dark, ChartPalette.For(AppTheme.Dark));
        Assert.Same(ChartPalette.Light, ChartPalette.For(AppTheme.Light));
    }
}

public class ForecastExporterTests
{
    private readonly ForecastExporter _exporter = new();

    [Fact]
    public void Csv_lists_every_month_with_bounds()
    {
        var forecast = Fixtures.Forecast3;

        var lines = ForecastExporter.ToCsv(forecast).TrimEnd().Split('\n').Select(l => l.TrimEnd('\r')).ToList();

        Assert.Equal("Month,Predicted Sales (Units),Lower Bound,Upper Bound,Actual Sales (Units)", lines[0]);
        Assert.Equal("2025-01,19224,18916,19513,", lines[1]);
        Assert.Equal(1 + forecast.Points.Count, lines.Count);
    }

    [Fact]
    public void Exports_leave_out_the_unfinished_last_month()
    {
        var forecast = Fixtures.ForecastAfterUnfinishedMonth;

        var lines = ForecastExporter.ToCsv(forecast).TrimEnd().Split('\n').Select(l => l.TrimEnd('\r')).ToList();
        Assert.StartsWith("2025-01,18564,", lines[1]);
        Assert.EndsWith(",", lines[1]); // no actual for the ten days of January

        using var dir = new TempDir();
        var path = dir.File("forecast.xlsx");
        _exporter.Export(forecast, ExportFormat.Excel, path, ChartPalette.Light);
        using var workbook = new XLWorkbook(path);
        var last = workbook.Worksheet("History").LastRowUsed()!;
        Assert.Equal(new DateTime(2024, 12, 1), last.Cell(1).GetDateTime());
        Assert.Equal(39582, last.Cell(2).GetDouble());
    }

    [Fact]
    public void Default_file_names_are_safe()
    {
        var forecast = Fixtures.Forecast12;
        Assert.Equal("forecast_all_2025-01_12m.xlsx", ForecastExporter.DefaultFileName(forecast, ExportFormat.Excel));
        Assert.Equal("forecast_healthbeauty_2025-01_12m.pdf", ForecastExporter.DefaultFileName(forecast with { Scope = "Health & Beauty" }, ExportFormat.Pdf));
    }

    [Theory]
    [InlineData(ExportFormat.Csv, ".csv")]
    [InlineData(ExportFormat.Excel, ".xlsx")]
    [InlineData(ExportFormat.Png, ".png")]
    [InlineData(ExportFormat.Pdf, ".pdf")]
    public void Extensions_and_filters(ExportFormat format, string extension)
    {
        Assert.Equal(extension, ForecastExporter.Extension(format));
        Assert.EndsWith("*" + extension, ForecastExporter.FileFilter(format));
    }

    [Fact]
    public void Excel_workbook_has_forecast_and_history_sheets()
    {
        using var dir = new TempDir();
        var path = dir.File("out/forecast.xlsx");
        var forecast = Fixtures.Forecast12;

        _exporter.Export(forecast, ExportFormat.Excel, path, ChartPalette.Light);

        using var workbook = new XLWorkbook(path);
        var sheet = workbook.Worksheet("Forecast");
        var headerRow = sheet.RowsUsed().First(r => r.Cell(1).GetString() == "Month");
        Assert.Equal("Predicted Sales (Units)", headerRow.Cell(2).GetString());
        var first = sheet.Row(headerRow.RowNumber() + 1);
        Assert.Equal(19224, first.Cell(2).GetDouble());
        Assert.Equal(forecast.History.Count + 1, workbook.Worksheet("History").RowsUsed().Count());
    }

    [Fact]
    public void Excel_and_pdf_reports_name_the_prediction_interval()
    {
        using var dir = new TempDir();
        var path = dir.File("forecast.xlsx");
        var forecast = Fixtures.Forecast12 with { IntervalWidth = 0.95 };

        _exporter.Export(forecast, ExportFormat.Excel, path, ChartPalette.Light);

        using var workbook = new XLWorkbook(path);
        var rows = workbook.Worksheet("Forecast").RowsUsed().ToList();
        Assert.Equal("95%", rows.Single(r => r.Cell(1).GetString() == "Prediction interval").Cell(2).GetString());
        Assert.Equal(334659, rows.Single(r => r.Cell(1).GetString() == "Total predicted units").Cell(2).GetDouble());
        Assert.Equal(19224, rows[rows.FindIndex(r => r.Cell(1).GetString() == "Month") + 1].Cell(2).GetDouble());

        Assert.Equal(
            new[] { "Month", "Predicted (Units)", "Lower (95%)", "Upper (95%)", "Actual" },
            ForecastExporter.PdfTableHeaders(forecast).ToArray());
        Assert.Equal("Lower (80%)", ForecastExporter.PdfTableHeaders(Fixtures.Forecast12)[2]);
    }

    [Fact]
    public void Pdf_footer_names_the_model_that_made_the_forecast()
    {
        var prophet = Fixtures.Forecast12; // Prophet with store-note events
        Assert.StartsWith("Generated ", ForecastExporter.PdfFooter(prophet));
        Assert.EndsWith(" by Retail Sales Forecasting · Prophet model with store-note events", ForecastExporter.PdfFooter(prophet));

        // The fallback when Prophet cannot fit the series, without store-note events.
        var footer = ForecastExporter.PdfFooter(prophet with { Engine = "seasonal_trend", UsedLlmFeatures = false });
        Assert.EndsWith(" by Retail Sales Forecasting · Seasonal trend model", footer);
        Assert.DoesNotContain("Prophet", footer);
        Assert.DoesNotContain("GPT", footer);
    }

    [Fact]
    public void Png_chart_is_written()
    {
        using var dir = new TempDir();
        var path = dir.File("chart.png");

        _exporter.Export(Fixtures.Forecast12, ExportFormat.Png, path, ChartPalette.Dark);

        var bytes = File.ReadAllBytes(path);
        Assert.True(bytes.Length > 10_000);
        Assert.Equal(new byte[] { 0x89, 0x50, 0x4E, 0x47 }, bytes[..4]);
    }

    [Fact]
    public void Pdf_report_is_written()
    {
        using var dir = new TempDir();
        var path = dir.File("report.pdf");

        _exporter.Export(Fixtures.Forecast12, ExportFormat.Pdf, path, ChartPalette.Light);

        var bytes = File.ReadAllBytes(path);
        Assert.True(bytes.Length > 5_000);
        Assert.Equal("%PDF", System.Text.Encoding.ASCII.GetString(bytes, 0, 4));
    }

    [Fact]
    public void Csv_file_is_utf8_with_bom_for_excel()
    {
        using var dir = new TempDir();
        var path = dir.File("forecast.csv");

        _exporter.Export(Fixtures.Forecast3, ExportFormat.Csv, path, ChartPalette.Light);

        var bytes = File.ReadAllBytes(path);
        Assert.Equal(new byte[] { 0xEF, 0xBB, 0xBF }, bytes[..3]);
    }
}
