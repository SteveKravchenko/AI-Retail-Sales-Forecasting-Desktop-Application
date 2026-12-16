using System.Collections;
using System.Globalization;
using System.Windows;
using System.Windows.Data;
using System.Windows.Media;
using RetailForecast.Core.Services;
using RetailForecast.Core.ViewModels;

namespace RetailForecast.Desktop.Converters;

/// <summary>true → Visible (or Collapsed with Invert=True).</summary>
public sealed class BoolToVisibilityConverter : IValueConverter
{
    public bool Invert { get; set; }

    public object Convert(object? value, Type targetType, object? parameter, CultureInfo culture) =>
        (value is true) ^ Invert ? Visibility.Visible : Visibility.Collapsed;

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) =>
        (value is Visibility.Visible) ^ Invert;
}

/// <summary>Visible when the value is non-null and not an empty string/collection (Invert flips it).</summary>
public sealed class HasValueToVisibilityConverter : IValueConverter
{
    public bool Invert { get; set; }

    public object Convert(object? value, Type targetType, object? parameter, CultureInfo culture)
    {
        var hasValue = value switch
        {
            null => false,
            string s => s.Length > 0,
            int n => n > 0,
            ICollection c => c.Count > 0,
            _ => true,
        };
        return hasValue ^ Invert ? Visibility.Visible : Visibility.Collapsed;
    }

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => Binding.DoNothing;
}

public sealed class InverseBoolConverter : IValueConverter
{
    public object Convert(object? value, Type targetType, object? parameter, CultureInfo culture) => value is not true;

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => value is not true;
}

/// <summary>Maps a status or connection state to a themed brush resource.</summary>
public sealed class StateToBrushConverter : IValueConverter
{
    public object Convert(object? value, Type targetType, object? parameter, CultureInfo culture)
    {
        var key = value switch
        {
            StatusKind.Success => "Brush.Success",
            StatusKind.Error => "Brush.Danger",
            StatusKind.Warning => "Brush.Warning",
            StatusKind.Info => "Brush.Accent",
            ConnectionState.Connected => "Brush.Success",
            ConnectionState.DatabaseDown => "Brush.Warning",
            ConnectionState.Offline => "Brush.Danger",
            ConnectionState.Connecting => "Brush.Warning",
            true => "Brush.Success",
            false => "Brush.Danger",
            _ => "Brush.SubtleText",
        };
        return Application.Current?.TryFindResource(key) as Brush ?? Brushes.Gray;
    }

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => Binding.DoNothing;
}

/// <summary>Maps a status kind to an icon geometry resource.</summary>
public sealed class StatusIconConverter : IValueConverter
{
    public object? Convert(object? value, Type targetType, object? parameter, CultureInfo culture)
    {
        var key = value switch
        {
            StatusKind.Success => "Icon.CheckCircle",
            StatusKind.Error => "Icon.Alert",
            StatusKind.Warning => "Icon.Alert",
            _ => "Icon.Info",
        };
        return Application.Current?.TryFindResource(key);
    }

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => Binding.DoNothing;
}

/// <summary>Picks the sun icon in dark mode (switch to light) and the moon icon in light mode.</summary>
public sealed class ThemeIconConverter : IValueConverter
{
    public object? Convert(object? value, Type targetType, object? parameter, CultureInfo culture) =>
        Application.Current?.TryFindResource(value is true ? "Icon.Sun" : "Icon.Moon");

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => Binding.DoNothing;
}

/// <summary>Looks up a resource by key (e.g. a NavItem's icon geometry).</summary>
public sealed class ResourceKeyConverter : IValueConverter
{
    public object? Convert(object? value, Type targetType, object? parameter, CultureInfo culture) =>
        value is string key ? Application.Current?.TryFindResource(key) : null;

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => Binding.DoNothing;
}

/// <summary>Converts the bool? result of a connection test to a brush (null = neutral).</summary>
public sealed class NullableBoolToBrushConverter : IValueConverter
{
    public object Convert(object? value, Type targetType, object? parameter, CultureInfo culture)
    {
        var key = value switch
        {
            true => "Brush.SuccessText",
            false => "Brush.DangerText",
            _ => "Brush.SubtleText",
        };
        return Application.Current?.TryFindResource(key) as Brush ?? Brushes.Gray;
    }

    public object ConvertBack(object? value, Type targetType, object? parameter, CultureInfo culture) => Binding.DoNothing;
}
