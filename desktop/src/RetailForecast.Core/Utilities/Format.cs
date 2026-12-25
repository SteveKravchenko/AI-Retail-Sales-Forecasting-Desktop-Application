using System.Globalization;

namespace RetailForecast.Core.Utilities;

/// <summary>Display formatting shared by view models, exports and reports.</summary>
public static class Format
{
    private static readonly CultureInfo English = CultureInfo.GetCultureInfo("en-US");

    public static readonly IReadOnlyList<string> MonthNames =
        Enumerable.Range(1, 12).Select(m => English.DateTimeFormat.GetMonthName(m)).ToArray();

    /// <summary>"Jan 2025".</summary>
    public static string MonthLabel(DateOnly month) => month.ToString("MMM yyyy", English);

    /// <summary>"12,450".</summary>
    public static string Units(double value) => Math.Round(value).ToString("N0", English);

    /// <summary>"12.5K" style axis labels.</summary>
    public static string Compact(double value)
    {
        var abs = Math.Abs(value);
        if (abs >= 1_000_000)
        {
            return (value / 1_000_000).ToString("0.#", English) + "M";
        }

        return abs >= 1000 ? (value / 1000).ToString("0.#", English) + "K" : value.ToString("0", English);
    }

    public static string Percent(double? value, int decimals = 1) =>
        value is null ? "–" : value.Value.ToString("F" + decimals, English) + "%";

    /// <summary>"95%" for a prediction interval width of 0.95.</summary>
    public static string IntervalPercent(double width) => (width * 100).ToString("0.#", English) + "%";

    /// <summary>"95% prediction interval".</summary>
    public static string IntervalLabel(double width) => $"{IntervalPercent(width)} prediction interval";

    public static string FileSize(long bytes)
    {
        string[] units = ["B", "KB", "MB", "GB"];
        double size = bytes;
        var unit = 0;
        while (size >= 1024 && unit < units.Length - 1)
        {
            size /= 1024;
            unit++;
        }

        return unit == 0 ? $"{bytes} B" : size.ToString("0.00", English) + " " + units[unit];
    }

    public static string HorizonLabel(int months) => months switch
    {
        3 => "3 Months (Quarter)",
        6 => "6 Months (Half-Year)",
        12 => "12 Months (Year)",
        _ => $"{months} Months",
    };

    public static string ScopeLabel(string? scope) => string.IsNullOrEmpty(scope) ? "All products" : scope;

    public static string DateRange(DateOnly from, DateOnly to) => $"{MonthLabel(from)} – {MonthLabel(to)}";

    public static string Timestamp(DateTime utc) =>
        DateTime.SpecifyKind(utc, DateTimeKind.Utc).ToLocalTime().ToString("dd MMM yyyy HH:mm", English);

    public static string EngineLabel(string engine) => engine switch
    {
        "prophet" => "Prophet",
        "seasonal_trend" => "Seasonal trend",
        _ => engine,
    };
}

/// <summary>A selectable option with a display label (combo boxes).</summary>
public sealed record Option<T>(T Value, string Label)
{
    public override string ToString() => Label;
}
