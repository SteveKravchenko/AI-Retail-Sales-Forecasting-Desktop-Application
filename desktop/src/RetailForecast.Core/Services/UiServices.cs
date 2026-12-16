namespace RetailForecast.Core.Services;

/// <summary>File pickers and message boxes, implemented with WPF dialogs in the desktop app.</summary>
public interface IDialogService
{
    string? OpenCsvFile(string? initialFolder = null);

    string? OpenFile(string title, string filter, string? initialFolder = null);

    string? SaveFile(string defaultFileName, string filter, string? initialFolder = null);

    bool Confirm(string title, string message);

    void ShowError(string title, string message);

    void ShowInfo(string title, string message);
}

public interface IThemeService
{
    AppTheme Current { get; }

    event EventHandler<AppTheme>? ThemeChanged;

    void Apply(AppTheme theme);
}

/// <summary>Opens a file or folder with the shell (e.g. to show an exported report).</summary>
public interface IShellService
{
    void Open(string path);
}

/// <summary>Theme service without UI, used in tests and as a fallback.</summary>
public sealed class InMemoryThemeService : IThemeService
{
    public AppTheme Current { get; private set; } = AppTheme.Light;

    public event EventHandler<AppTheme>? ThemeChanged;

    public void Apply(AppTheme theme)
    {
        if (Current == theme)
        {
            return;
        }

        Current = theme;
        ThemeChanged?.Invoke(this, theme);
    }
}
