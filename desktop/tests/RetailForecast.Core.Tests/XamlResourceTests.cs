using System.Text.RegularExpressions;
using System.Xml.Linq;

namespace RetailForecast.Core.Tests;

/// <summary>
/// Static checks over the WPF project's XAML. The desktop project only builds on Windows, so these run
/// everywhere and catch the mistakes WPF would otherwise only report at run time: a missing resource key,
/// a theme dictionary that lacks a key the other one has, or malformed XAML.
/// </summary>
public sealed partial class XamlResourceTests
{
    private static readonly XNamespace Xaml = "http://schemas.microsoft.com/winfx/2006/xaml";

    private static readonly string DesktopDir = Path.Combine(FindDesktopRoot(), "src", "RetailForecast.Desktop");

    public static TheoryData<string> XamlFiles()
    {
        var data = new TheoryData<string>();
        foreach (var file in AllXamlFiles())
        {
            data.Add(Path.GetRelativePath(DesktopDir, file));
        }

        return data;
    }

    [Theory]
    [MemberData(nameof(XamlFiles))]
    public void Xaml_is_well_formed(string relativePath)
    {
        var document = XDocument.Load(Path.Combine(DesktopDir, relativePath));
        Assert.NotNull(document.Root);
    }

    [Fact]
    public void Light_and_dark_themes_define_the_same_keys()
    {
        var light = KeysIn(Path.Combine(DesktopDir, "Themes", "Light.xaml"));
        var dark = KeysIn(Path.Combine(DesktopDir, "Themes", "Dark.xaml"));

        Assert.NotEmpty(light);
        Assert.Empty(light.Except(dark));
        Assert.Empty(dark.Except(light));
    }

    [Fact]
    public void Every_brush_has_a_matching_colour()
    {
        var light = KeysIn(Path.Combine(DesktopDir, "Themes", "Light.xaml"));
        var brushes = light.Where(k => k.StartsWith("Brush.", StringComparison.Ordinal));

        var missing = brushes.Where(b => !light.Contains("Color." + b["Brush.".Length..])).ToList();

        Assert.Empty(missing);
    }

    [Fact]
    public void Every_referenced_resource_key_is_defined()
    {
        var defined = AllXamlFiles().SelectMany(KeysIn).ToHashSet(StringComparer.Ordinal);
        var missing = new List<string>();

        foreach (var file in AllXamlFiles())
        {
            var text = File.ReadAllText(file);
            foreach (Match match in ResourceReference().Matches(text))
            {
                var key = match.Groups["key"].Value;
                if (!defined.Contains(key))
                {
                    missing.Add($"{Path.GetFileName(file)}: {key}");
                }
            }
        }

        // Keys used from code: FindResource("…"), SetResourceReference(…, "…") and key names held in view models.
        var codeFiles = Directory.EnumerateFiles(DesktopDir, "*.cs", SearchOption.AllDirectories)
            .Concat(Directory.EnumerateFiles(Path.Combine(FindDesktopRoot(), "src", "RetailForecast.Core"), "*.cs", SearchOption.AllDirectories))
            .Where(f => !IsBuildOutput(f));
        foreach (var file in codeFiles)
        {
            foreach (Match match in CodeKey().Matches(File.ReadAllText(file)))
            {
                var key = match.Groups["key"].Value;
                if (!defined.Contains(key))
                {
                    missing.Add($"{Path.GetFileName(file)}: {key}");
                }
            }
        }

        Assert.Empty(missing);
    }

    [Fact]
    public void Keys_are_unique_within_each_dictionary()
    {
        var duplicates = new List<string>();
        foreach (var file in AllXamlFiles())
        {
            var keys = XDocument.Load(file).Root!.Elements()
                .Select(e => (string?)e.Attribute(Xaml + "Key"))
                .Where(k => k is not null)
                .GroupBy(k => k)
                .Where(g => g.Count() > 1)
                .Select(g => $"{Path.GetFileName(file)}: {g.Key}");
            duplicates.AddRange(keys);
        }

        Assert.Empty(duplicates);
    }

    [Fact]
    public void Every_view_model_has_a_view()
    {
        var mainWindow = File.ReadAllText(Path.Combine(DesktopDir, "MainWindow.xaml"));
        var pages = typeof(RetailForecast.Core.ViewModels.IPageViewModel).Assembly.GetTypes()
            .Where(t => t is { IsClass: true, IsAbstract: false } && typeof(RetailForecast.Core.ViewModels.IPageViewModel).IsAssignableFrom(t))
            .ToList();

        Assert.Equal(7, pages.Count);
        foreach (var page in pages)
        {
            Assert.Contains($"DataType=\"{{x:Type vm:{page.Name}}}\"", mainWindow, StringComparison.Ordinal);
        }
    }

    private static HashSet<string> KeysIn(string file) =>
        XDocument.Load(file).Descendants()
            .Select(e => (string?)e.Attribute(Xaml + "Key"))
            .Where(k => k is not null)
            .Select(k => k!)
            .ToHashSet(StringComparer.Ordinal);

    private static IEnumerable<string> AllXamlFiles() =>
        Directory.EnumerateFiles(DesktopDir, "*.xaml", SearchOption.AllDirectories)
            .Where(f => !IsBuildOutput(f))
            .Order(StringComparer.Ordinal);

    private static bool IsBuildOutput(string path) =>
        path.Contains($"{Path.DirectorySeparatorChar}bin{Path.DirectorySeparatorChar}", StringComparison.Ordinal)
        || path.Contains($"{Path.DirectorySeparatorChar}obj{Path.DirectorySeparatorChar}", StringComparison.Ordinal);

    private static string FindDesktopRoot()
    {
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir is not null; dir = dir.Parent)
        {
            if (File.Exists(Path.Combine(dir.FullName, "RetailSalesForecasting.sln")))
            {
                return dir.FullName;
            }
        }

        throw new InvalidOperationException("Could not find RetailSalesForecasting.sln above the test output folder.");
    }

    [GeneratedRegex(@"\{(?:StaticResource|DynamicResource)\s+(?<key>[A-Za-z][\w.]*)\s*\}")]
    private static partial Regex ResourceReference();

    [GeneratedRegex(@"""(?<key>(?:Brush|Color|Icon|Button|Text|Input|Table|Font|Radius|Template)\.[A-Za-z]+)""")]
    private static partial Regex CodeKey();
}
