using RetailForecast.Core.Services;
using RetailForecast.Core.Utilities;

namespace RetailForecast.Core.Tests;

public class FormatTests
{
    [Fact]
    public void Month_labels_match_the_mockup() => Assert.Equal("Jul 2024", Format.MonthLabel(new DateOnly(2024, 7, 1)));

    [Theory]
    [InlineData(0, "0")]
    [InlineData(19224.4, "19,224")]
    [InlineData(1234567.6, "1,234,568")]
    public void Units_are_rounded_with_thousands_separators(double value, string expected) => Assert.Equal(expected, Format.Units(value));

    [Theory]
    [InlineData(0, "0")]
    [InlineData(950, "950")]
    [InlineData(30000, "30K")]
    [InlineData(12500, "12.5K")]
    [InlineData(2_000_000, "2M")]
    public void Compact_axis_labels(double value, string expected) => Assert.Equal(expected, Format.Compact(value));

    [Fact]
    public void Percent_handles_missing_values()
    {
        Assert.Equal("97.4%", Format.Percent(97.36));
        Assert.Equal("2.65%", Format.Percent(2.645, 2));
        Assert.Equal("–", Format.Percent(null));
    }

    [Theory]
    [InlineData(0.8, "80%")]
    [InlineData(0.9, "90%")]
    [InlineData(0.95, "95%")]
    [InlineData(0.975, "97.5%")]
    public void Interval_widths_read_as_percentages(double width, string expected)
    {
        Assert.Equal(expected, Format.IntervalPercent(width));
        Assert.Equal(expected + " prediction interval", Format.IntervalLabel(width));
    }

    [Theory]
    [InlineData(512, "512 B")]
    [InlineData(2048, "2.00 KB")]
    [InlineData(2_569_011, "2.45 MB")]
    public void File_sizes(long bytes, string expected) => Assert.Equal(expected, Format.FileSize(bytes));

    [Theory]
    [InlineData(3, "3 Months (Quarter)")]
    [InlineData(6, "6 Months (Half-Year)")]
    [InlineData(12, "12 Months (Year)")]
    public void Horizon_labels_match_the_mockup(int months, string expected) => Assert.Equal(expected, Format.HorizonLabel(months));

    [Fact]
    public void Scope_and_engine_labels()
    {
        Assert.Equal("All products", Format.ScopeLabel(""));
        Assert.Equal("Grocery", Format.ScopeLabel("Grocery"));
        Assert.Equal("Prophet", Format.EngineLabel("prophet"));
        Assert.Equal("Seasonal trend", Format.EngineLabel("seasonal_trend"));
        Assert.Equal("Jan 2025 – Mar 2025", Format.DateRange(new DateOnly(2025, 1, 1), new DateOnly(2025, 3, 1)));
    }

    [Fact]
    public void Option_displays_its_label() => Assert.Equal("Light", new Option<int>(1, "Light").ToString());
}

public class SettingsStoreTests
{
    [Fact]
    public void Round_trips_settings()
    {
        using var dir = new TempDir();
        var store = new JsonSettingsStore(dir.File("nested/settings.json"));
        var settings = new AppSettings
        {
            Theme = AppTheme.Dark,
            ApiBaseUrl = "http://localhost:9001/",
            DefaultHorizonMonths = 12,
            ActiveDatasetId = 42,
            OverrideDatabase = true,
            DatabasePasswordProtected = "secret",
        };

        store.Save(settings);
        var loaded = store.Load();

        Assert.Equal(AppTheme.Dark, loaded.Theme);
        Assert.Equal("http://localhost:9001/", loaded.ApiBaseUrl);
        Assert.Equal(12, loaded.DefaultHorizonMonths);
        Assert.Equal(42, loaded.ActiveDatasetId);
        Assert.True(loaded.OverrideDatabase);
        Assert.Contains("\"Dark\"", File.ReadAllText(store.FilePath));
        Assert.False(File.Exists(store.FilePath + ".tmp"));
    }

    [Fact]
    public void Missing_or_corrupt_file_gives_defaults()
    {
        using var dir = new TempDir();
        var path = dir.File("settings.json");
        Assert.Equal(AppSettings.DefaultApiUrl, new JsonSettingsStore(path).Load().ApiBaseUrl);

        File.WriteAllText(path, "{ this is not json");
        var loaded = new JsonSettingsStore(path).Load();
        Assert.Equal(AppSettings.DefaultApiUrl, loaded.ApiBaseUrl);
        Assert.Equal(AppTheme.Light, loaded.Theme);
    }

    [Fact]
    public void Settings_that_are_read_report_no_problem()
    {
        using var dir = new TempDir();
        var store = new JsonSettingsStore(dir.File("settings.json"));
        store.Load();
        Assert.Null(store.LoadProblem);

        store.Save(new AppSettings { DatabaseHost = "db.shop.local" });
        Assert.Equal("db.shop.local", store.Load().DatabaseHost);
        Assert.Null(store.LoadProblem);
    }

    [Fact]
    public void Damaged_file_is_kept_for_recovery_and_not_overwritten()
    {
        using var dir = new TempDir();
        var path = dir.File("settings.json");
        const string damaged = "{ \"DatabaseHost\": \"db.shop.local\", \"DatabaseUser\": \"buyer\", ";
        File.WriteAllText(path, damaged);
        var store = new JsonSettingsStore(path);

        var loaded = store.Load();
        store.Save(loaded);

        Assert.Equal("127.0.0.1", loaded.DatabaseHost);
        var kept = Assert.Single(Directory.GetFiles(dir.Path, "settings.unreadable-*.json"));
        Assert.Equal(damaged, File.ReadAllText(kept));
        Assert.Contains("db.shop.local", File.ReadAllText(kept), StringComparison.Ordinal);
        Assert.Contains("127.0.0.1", File.ReadAllText(path), StringComparison.Ordinal);
        Assert.NotNull(store.LoadProblem);
        Assert.Contains("started with the default settings", store.LoadProblem, StringComparison.Ordinal);
        Assert.Contains(kept, store.LoadProblem, StringComparison.Ordinal);
    }

    [Fact]
    public void A_second_damaged_file_does_not_replace_the_first()
    {
        using var dir = new TempDir();
        var path = dir.File("settings.json");
        var store = new JsonSettingsStore(path);

        File.WriteAllText(path, "first {");
        store.Load();
        File.WriteAllText(path, "second {");
        store.Load();

        var kept = Directory.GetFiles(dir.Path, "settings.unreadable-*.json").Select(f => File.ReadAllText(f)).Order().ToList();
        Assert.Equal(["first {", "second {"], kept);
        Assert.False(File.Exists(path));
    }

    [Fact]
    public void Database_url_escapes_credentials()
    {
        var settings = new AppSettings { DatabaseUser = "shop user", DatabaseHost = "db.local", DatabasePort = 3307, DatabaseName = "sales" };

        Assert.Equal("mysql+pymysql://shop%20user:p%40ss%3Aw%2Frd@db.local:3307/sales?charset=utf8mb4", settings.BuildDatabaseUrl("p@ss:w/rd"));
        Assert.Equal("mysql+pymysql://shop%20user@db.local:3307/sales?charset=utf8mb4", settings.BuildDatabaseUrl(null));
    }

    [Fact]
    public void Clone_is_independent()
    {
        var settings = new AppSettings { ApiBaseUrl = "http://a/" };
        var clone = settings.Clone();
        clone.ApiBaseUrl = "http://b/";
        Assert.Equal("http://a/", settings.ApiBaseUrl);
    }
}

public class StatusServiceTests
{
    [Fact]
    public void Busy_scopes_nest()
    {
        var status = new StatusService();
        var outer = status.BeginBusy("Uploading");
        var inner = status.BeginBusy("Training");
        Assert.True(status.IsBusy);
        Assert.Equal("Training", status.BusyText);

        inner.Dispose();
        inner.Dispose(); // double dispose is harmless
        Assert.True(status.IsBusy);

        outer.Dispose();
        Assert.False(status.IsBusy);
        Assert.Equal(string.Empty, status.BusyText);
    }

    [Fact]
    public async Task Success_messages_clear_but_errors_stay()
    {
        var status = new StatusService { AutoClearAfter = TimeSpan.FromMilliseconds(50) };

        status.Success("Forecast generated successfully");
        Assert.Equal(StatusKind.Success, status.MessageKind);
        await WaitUntil(() => status.Message.Length == 0);
        Assert.Equal(StatusKind.None, status.MessageKind);

        status.Error("Upload failed");
        await Task.Delay(200);
        Assert.Equal("Upload failed", status.Message);
    }

    [Fact]
    public async Task A_newer_message_is_not_cleared_by_an_older_timer()
    {
        var status = new StatusService { AutoClearAfter = TimeSpan.FromMilliseconds(150) };
        status.Info("first");
        await Task.Delay(100);
        status.Error("second");
        await Task.Delay(200);
        Assert.Equal("second", status.Message);
    }

    internal static async Task WaitUntil(Func<bool> condition, int timeoutMs = 3000)
    {
        var deadline = DateTime.UtcNow.AddMilliseconds(timeoutMs);
        while (!condition())
        {
            if (DateTime.UtcNow > deadline)
            {
                throw new TimeoutException("Condition not met in time.");
            }

            await Task.Delay(10);
        }
    }
}
