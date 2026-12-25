using System.Globalization;
using System.Text;
using ClosedXML.Excel;
using OxyPlot;
using OxyPlot.SkiaSharp;
using RetailForecast.Core.Charts;
using RetailForecast.Core.Models;
using RetailForecast.Core.Utilities;
using SkiaSharp;

namespace RetailForecast.Core.Services;

public enum ExportFormat
{
    Csv,
    Excel,
    Png,
    Pdf,
}

public interface IForecastExporter
{
    void Export(ForecastDetail forecast, ExportFormat format, string path, ChartPalette palette);
}

/// <summary>Writes a forecast to CSV, Excel (.xlsx), a PNG chart image or a PDF report.</summary>
public sealed class ForecastExporter : IForecastExporter
{
    private static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;

    internal const string PredictionIntervalLabel = "Prediction interval";
    private const string TotalPredictedLabel = "Total predicted units";

    public static string Extension(ExportFormat format) => format switch
    {
        ExportFormat.Csv => ".csv",
        ExportFormat.Excel => ".xlsx",
        ExportFormat.Png => ".png",
        ExportFormat.Pdf => ".pdf",
        _ => throw new ArgumentOutOfRangeException(nameof(format)),
    };

    public static string FileFilter(ExportFormat format) => format switch
    {
        ExportFormat.Csv => "CSV file (*.csv)|*.csv",
        ExportFormat.Excel => "Excel workbook (*.xlsx)|*.xlsx",
        ExportFormat.Png => "PNG image (*.png)|*.png",
        ExportFormat.Pdf => "PDF document (*.pdf)|*.pdf",
        _ => throw new ArgumentOutOfRangeException(nameof(format)),
    };

    public static string DefaultFileName(ForecastSummary forecast, ExportFormat format)
    {
        var scope = string.IsNullOrEmpty(forecast.Scope) ? "all" : new string(forecast.Scope.Where(char.IsLetterOrDigit).ToArray()).ToLowerInvariant();
        return $"forecast_{scope}_{forecast.StartMonth:yyyy-MM}_{forecast.HorizonMonths}m{Extension(format)}";
    }

    public void Export(ForecastDetail forecast, ExportFormat format, string path, ChartPalette palette)
    {
        var directory = Path.GetDirectoryName(Path.GetFullPath(path));
        if (!string.IsNullOrEmpty(directory))
        {
            Directory.CreateDirectory(directory);
        }

        switch (format)
        {
            case ExportFormat.Csv:
                File.WriteAllText(path, ToCsv(forecast), new UTF8Encoding(encoderShouldEmitUTF8Identifier: true));
                break;
            case ExportFormat.Excel:
                WriteExcel(forecast, path);
                break;
            case ExportFormat.Png:
                WritePng(forecast, path, palette);
                break;
            case ExportFormat.Pdf:
                WritePdf(forecast, path, palette);
                break;
            default:
                throw new ArgumentOutOfRangeException(nameof(format));
        }

        AppLog.Info($"Exported forecast {forecast.Id} as {format} to {path}");
    }

    public static string ToCsv(ForecastDetail forecast)
    {
        var sb = new StringBuilder();
        sb.AppendLine("Month,Predicted Sales (Units),Lower Bound,Upper Bound,Actual Sales (Units)");
        foreach (var p in forecast.Points.OrderBy(p => p.Month))
        {
            sb.Append(p.Month.ToString("yyyy-MM", Invariant)).Append(',')
                .Append(Math.Round(p.Predicted).ToString("0", Invariant)).Append(',')
                .Append(Math.Round(p.Lower).ToString("0", Invariant)).Append(',')
                .Append(Math.Round(p.Upper).ToString("0", Invariant)).Append(',')
                .Append(p.Actual is null ? string.Empty : Math.Round(p.Actual.Value).ToString("0", Invariant))
                .AppendLine();
        }

        return sb.ToString();
    }

    private static void WriteExcel(ForecastDetail forecast, string path)
    {
        using var workbook = new XLWorkbook();
        var sheet = workbook.Worksheets.Add("Forecast");
        sheet.Cell(1, 1).Value = "Sales Forecast";
        sheet.Cell(1, 1).Style.Font.SetBold().Font.SetFontSize(16);
        var meta = new (string Label, XLCellValue Value)[]
        {
            ("Dataset", forecast.DatasetName ?? $"#{forecast.DatasetId}"),
            ("Scope", Format.ScopeLabel(forecast.Scope)),
            ("Period", Format.DateRange(forecast.StartMonth, forecast.EndMonth)),
            ("Duration", Format.HorizonLabel(forecast.HorizonMonths)),
            ("Model", $"{Format.EngineLabel(forecast.Engine)}{(forecast.UsedLlmFeatures ? " + store-note events" : string.Empty)}"),
            ("Model accuracy (hold-out)", Format.Percent(forecast.Accuracy)),
            (PredictionIntervalLabel, Format.IntervalPercent(forecast.IntervalWidth)),
            (TotalPredictedLabel, Math.Round(forecast.TotalPredicted)),
            ("Generated", Format.Timestamp(forecast.CreatedAt)),
        };
        for (var i = 0; i < meta.Length; i++)
        {
            sheet.Cell(3 + i, 1).Value = meta[i].Label;
            sheet.Cell(3 + i, 1).Style.Font.SetBold();
            sheet.Cell(3 + i, 2).Value = meta[i].Value;
            if (meta[i].Label == TotalPredictedLabel)
            {
                sheet.Cell(3 + i, 2).Style.NumberFormat.Format = "#,##0";
            }
        }

        var headerRow = 4 + meta.Length;
        string[] headers = ["Month", "Predicted Sales (Units)", "Lower Bound", "Upper Bound", "Actual Sales (Units)"];
        for (var c = 0; c < headers.Length; c++)
        {
            sheet.Cell(headerRow, c + 1).Value = headers[c];
        }

        var row = headerRow + 1;
        foreach (var p in forecast.Points.OrderBy(p => p.Month))
        {
            sheet.Cell(row, 1).Value = p.Month.ToDateTime(TimeOnly.MinValue);
            sheet.Cell(row, 2).Value = Math.Round(p.Predicted);
            sheet.Cell(row, 3).Value = Math.Round(p.Lower);
            sheet.Cell(row, 4).Value = Math.Round(p.Upper);
            if (p.Actual is not null)
            {
                sheet.Cell(row, 5).Value = Math.Round(p.Actual.Value);
            }

            row++;
        }

        var table = sheet.Range(headerRow, 1, row - 1, headers.Length).CreateTable("ForecastTable");
        table.Theme = XLTableTheme.TableStyleMedium2;
        sheet.Column(1).Style.DateFormat.Format = "mmm yyyy";
        sheet.Range(headerRow + 1, 2, Math.Max(headerRow + 1, row - 1), 5).Style.NumberFormat.Format = "#,##0";
        sheet.Column(1).Width = 26;
        sheet.Columns(2, 5).Width = 24;

        var history = workbook.Worksheets.Add("History");
        history.Cell(1, 1).Value = "Month";
        history.Cell(1, 2).Value = "Actual Sales (Units)";
        var h = 2;
        foreach (var point in forecast.History.OrderBy(p => p.Month))
        {
            history.Cell(h, 1).Value = point.Month.ToDateTime(TimeOnly.MinValue);
            history.Cell(h, 2).Value = Math.Round(point.Units);
            h++;
        }

        if (h > 2)
        {
            history.Range(1, 1, h - 1, 2).CreateTable("HistoryTable").Theme = XLTableTheme.TableStyleMedium2;
        }

        history.Column(1).Style.DateFormat.Format = "mmm yyyy";
        history.Column(2).Style.NumberFormat.Format = "#,##0";
        history.Column(1).Width = 14;
        history.Column(2).Width = 22;
        workbook.SaveAs(path);
    }

    /// <summary>Column headings of the PDF report's table; the bounds name their interval, such as "Lower (95%)".</summary>
    internal static IReadOnlyList<string> PdfTableHeaders(ForecastDetail forecast)
    {
        var interval = Format.IntervalPercent(forecast.IntervalWidth);
        return ["Month", "Predicted (Units)", $"Lower ({interval})", $"Upper ({interval})", "Actual"];
    }

    /// <summary>The last line of the PDF report: when it was made and by which model, such as "Seasonal trend model".</summary>
    internal static string PdfFooter(ForecastDetail forecast) =>
        $"Generated {Format.Timestamp(forecast.CreatedAt)} by Retail Sales Forecasting · {Format.EngineLabel(forecast.Engine)} model"
        + (forecast.UsedLlmFeatures ? " with store-note events" : string.Empty);

    private static void WritePng(ForecastDetail forecast, string path, ChartPalette palette)
    {
        var model = ForecastChartBuilder.Build(forecast, palette, forExport: true);
        using var stream = File.Create(path);
        new PngExporter { Width = 1400, Height = 700, Dpi = 144 }.Export(model, stream);
    }

    private static void WritePdf(ForecastDetail forecast, string path, ChartPalette _)
    {
        // Reports are always printed on white paper, whatever the UI theme.
        const float pageWidth = 595f; // A4 in points
        const float pageHeight = 842f;
        const float margin = 40f;
        var palette = ChartPalette.Light;

        using var stream = File.Create(path);
        using var document = SKDocument.CreatePdf(stream, new SKDocumentPdfMetadata
        {
            Title = "Sales Forecast",
            Creator = "Retail Sales Forecasting",
            Producer = "Retail Sales Forecasting",
            Creation = DateTime.Now,
        });

        var typeface = SKTypeface.FromFamilyName("Segoe UI") ?? SKTypeface.Default;
        var bold = SKTypeface.FromFamilyName("Segoe UI", SKFontStyle.Bold) ?? typeface;
        using var titlePaint = new SKPaint { Color = new SKColor(0x1F, 0x29, 0x37), TextSize = 20, IsAntialias = true, Typeface = bold };
        using var textPaint = new SKPaint { Color = new SKColor(0x37, 0x41, 0x51), TextSize = 10, IsAntialias = true, Typeface = typeface };
        using var boldPaint = new SKPaint { Color = new SKColor(0x1F, 0x29, 0x37), TextSize = 10, IsAntialias = true, Typeface = bold };
        using var mutedPaint = new SKPaint { Color = new SKColor(0x6B, 0x72, 0x80), TextSize = 9, IsAntialias = true, Typeface = typeface };
        using var linePaint = new SKPaint { Color = new SKColor(0xE5, 0xE7, 0xEB), StrokeWidth = 0.8f, IsAntialias = true };
        using var headerFill = new SKPaint { Color = new SKColor(0xF3, 0xF4, 0xF6), Style = SKPaintStyle.Fill };

        var canvas = document.BeginPage(pageWidth, pageHeight);
        var y = margin + 14;
        canvas.DrawText("Sales Forecast", margin, y, titlePaint);
        y += 20;
        canvas.DrawText(
            $"{Format.ScopeLabel(forecast.Scope)} · {Format.DateRange(forecast.StartMonth, forecast.EndMonth)} · {Format.HorizonLabel(forecast.HorizonMonths)}",
            margin, y, textPaint);
        y += 14;
        var modelText = $"Dataset: {forecast.DatasetName ?? "#" + forecast.DatasetId}   Model: {Format.EngineLabel(forecast.Engine)}"
            + (forecast.UsedLlmFeatures ? " + store-note events" : string.Empty)
            + $"   Hold-out accuracy: {Format.Percent(forecast.Accuracy)}";
        canvas.DrawText(modelText, margin, y, mutedPaint);
        y += 18;

        // Chart
        const float chartHeight = 300f;
        var chart = ForecastChartBuilder.Build(forecast, palette, forExport: true);
        chart.Title = null;
        canvas.Save();
        canvas.Translate(margin, y);
        using (var rc = new SkiaRenderContext { RenderTarget = RenderTarget.VectorGraphic, SkCanvas = canvas, UseTextShaping = false })
        {
            ((IPlotModel)chart).Update(true);
            ((IPlotModel)chart).Render(rc, new OxyRect(0, 0, pageWidth - 2 * margin, chartHeight));
        }

        canvas.Restore();
        y += chartHeight + 24;

        // Table
        float[] columns = [margin, margin + 130, margin + 260, margin + 360, margin + 440];
        var headers = PdfTableHeaders(forecast);
        const float rowHeight = 18f;
        canvas.DrawRect(margin, y - 12, pageWidth - 2 * margin, rowHeight, headerFill);
        for (var c = 0; c < headers.Count; c++)
        {
            canvas.DrawText(headers[c], columns[c] + 6, y, boldPaint);
        }

        y += rowHeight;
        foreach (var p in forecast.Points.OrderBy(p => p.Month))
        {
            if (y > pageHeight - margin - 30)
            {
                document.EndPage();
                canvas = document.BeginPage(pageWidth, pageHeight);
                y = margin + 14;
            }

            string[] cells =
            [
                Format.MonthLabel(p.Month), Format.Units(p.Predicted), Format.Units(p.Lower), Format.Units(p.Upper),
                p.Actual is null ? "–" : Format.Units(p.Actual.Value),
            ];
            for (var c = 0; c < cells.Length; c++)
            {
                canvas.DrawText(cells[c], columns[c] + 6, y, textPaint);
            }

            canvas.DrawLine(margin, y + 6, pageWidth - margin, y + 6, linePaint);
            y += rowHeight;
        }

        y += 8;
        canvas.DrawText($"Total predicted: {Format.Units(forecast.TotalPredicted)} units", margin + 6, y, boldPaint);
        canvas.DrawText(PdfFooter(forecast), margin, pageHeight - margin + 10, mutedPaint);
        document.EndPage();
        document.Close();
    }
}
