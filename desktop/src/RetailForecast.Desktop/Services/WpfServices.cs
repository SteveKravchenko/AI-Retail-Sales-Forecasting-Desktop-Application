using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Windows;
using System.Windows.Interop;
using Microsoft.Win32;
using RetailForecast.Core.Services;

namespace RetailForecast.Desktop.Services;

/// <summary>File pickers and message boxes owned by the main window.</summary>
public sealed class WpfDialogService : IDialogService
{
    private const string CsvFilter =
        "Sales files (*.csv;*.tsv;*.txt;*.xlsx)|*.csv;*.tsv;*.txt;*.xlsx|CSV files (*.csv;*.tsv;*.txt)|*.csv;*.tsv;*.txt"
        + "|Excel workbooks (*.xlsx)|*.xlsx|All files (*.*)|*.*";

    private static Window? Owner => Application.Current?.MainWindow is { IsLoaded: true } w ? w : null;

    public string? OpenCsvFile(string? initialFolder = null) => OpenFile("Choose a sales file (CSV or Excel workbook)", CsvFilter, initialFolder);

    public string? OpenFile(string title, string filter, string? initialFolder = null)
    {
        var dialog = new OpenFileDialog { Title = title, Filter = filter, CheckFileExists = true, Multiselect = false };
        if (!string.IsNullOrEmpty(initialFolder) && Directory.Exists(initialFolder))
        {
            dialog.InitialDirectory = initialFolder;
        }

        return dialog.ShowDialog(Owner) == true ? dialog.FileName : null;
    }

    public string? SaveFile(string defaultFileName, string filter, string? initialFolder = null)
    {
        var dialog = new SaveFileDialog { FileName = defaultFileName, Filter = filter, OverwritePrompt = true, AddExtension = true };
        dialog.InitialDirectory = !string.IsNullOrEmpty(initialFolder) && Directory.Exists(initialFolder)
            ? initialFolder
            : Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        return dialog.ShowDialog(Owner) == true ? dialog.FileName : null;
    }

    public bool Confirm(string title, string message) =>
        Show(message, title, MessageBoxButton.YesNo, MessageBoxImage.Question) == MessageBoxResult.Yes;

    public void ShowError(string title, string message) => Show(message, title, MessageBoxButton.OK, MessageBoxImage.Warning);

    public void ShowInfo(string title, string message) => Show(message, title, MessageBoxButton.OK, MessageBoxImage.Information);

    private static MessageBoxResult Show(string message, string title, MessageBoxButton buttons, MessageBoxImage image) =>
        Owner is { } owner
            ? MessageBox.Show(owner, message, title, buttons, image)
            : MessageBox.Show(message, title, buttons, image);
}

/// <summary>Swaps the theme dictionary (first merged dictionary of App.xaml) and themes the title bar.</summary>
public sealed class ThemeService : IThemeService
{
    public AppTheme Current { get; private set; } = AppTheme.Light;

    public event EventHandler<AppTheme>? ThemeChanged;

    public void Apply(AppTheme theme)
    {
        var app = Application.Current;
        if (app is null)
        {
            return;
        }

        var dictionaries = app.Resources.MergedDictionaries;
        var source = new Uri($"Themes/{theme}.xaml", UriKind.Relative);
        if (dictionaries.Count > 0 && dictionaries[0].Source is { } current && current.OriginalString.EndsWith($"{theme}.xaml", StringComparison.OrdinalIgnoreCase))
        {
            Current = theme;
            UpdateTitleBars();
            return;
        }

        var dictionary = new ResourceDictionary { Source = source };
        if (dictionaries.Count > 0)
        {
            dictionaries[0] = dictionary;
        }
        else
        {
            dictionaries.Insert(0, dictionary);
        }

        var changed = Current != theme;
        Current = theme;
        UpdateTitleBars();
        if (changed)
        {
            ThemeChanged?.Invoke(this, theme);
        }
    }

    public void UpdateTitleBars()
    {
        foreach (Window window in Application.Current.Windows)
        {
            ApplyTitleBar(window, Current == AppTheme.Dark);
        }
    }

    /// <summary>Dark title bar on Windows 10 20H1+ / Windows 11 (DWMWA_USE_IMMERSIVE_DARK_MODE).</summary>
    public static void ApplyTitleBar(Window window, bool dark)
    {
        var handle = new WindowInteropHelper(window).Handle;
        if (handle == IntPtr.Zero)
        {
            return;
        }

        var value = dark ? 1 : 0;
        if (DwmSetWindowAttribute(handle, 20, ref value, sizeof(int)) != 0)
        {
            _ = DwmSetWindowAttribute(handle, 19, ref value, sizeof(int)); // older Windows 10 builds
        }
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);
}

/// <summary>Encrypts secrets for the current Windows user (DPAPI).</summary>
public sealed class DpapiSecretProtector : ISecretProtector
{
    private static readonly byte[] Entropy = Encoding.UTF8.GetBytes("RetailSalesForecasting.v1");

    public string Protect(string plainText) =>
        Convert.ToBase64String(ProtectedData.Protect(Encoding.UTF8.GetBytes(plainText), Entropy, DataProtectionScope.CurrentUser));

    public string Unprotect(string protectedText) =>
        Encoding.UTF8.GetString(ProtectedData.Unprotect(Convert.FromBase64String(protectedText), Entropy, DataProtectionScope.CurrentUser));
}

public sealed class ShellService : IShellService
{
    public void Open(string path)
    {
        try
        {
            Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
        }
        catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException)
        {
            AppLog.Warn($"Could not open {path}: {ex.Message}");
        }
    }
}
