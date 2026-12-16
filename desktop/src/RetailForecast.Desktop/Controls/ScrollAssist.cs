using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace RetailForecast.Desktop.Controls;

/// <summary>
/// Lets the mouse wheel scroll the page when the pointer is over a data grid that has nothing to scroll itself
/// (WPF data grids otherwise swallow wheel events inside a scrolling page).
/// </summary>
public static class ScrollAssist
{
    public static void Register() =>
        EventManager.RegisterClassHandler(typeof(DataGrid), UIElement.PreviewMouseWheelEvent, new MouseWheelEventHandler(OnPreviewMouseWheel));

    private static void OnPreviewMouseWheel(object sender, MouseWheelEventArgs e)
    {
        if (e.Handled || sender is not DataGrid grid)
        {
            return;
        }

        var inner = FindDescendant<ScrollViewer>(grid);
        if (inner is not null && inner.ScrollableHeight > 0)
        {
            return;
        }

        e.Handled = true;
        var forwarded = new MouseWheelEventArgs(e.MouseDevice, e.Timestamp, e.Delta) { RoutedEvent = UIElement.MouseWheelEvent, Source = grid };
        (VisualTreeHelper.GetParent(grid) as UIElement)?.RaiseEvent(forwarded);
    }

    private static T? FindDescendant<T>(DependencyObject root)
        where T : DependencyObject
    {
        for (var i = 0; i < VisualTreeHelper.GetChildrenCount(root); i++)
        {
            var child = VisualTreeHelper.GetChild(root, i);
            if (child is T match)
            {
                return match;
            }

            if (FindDescendant<T>(child) is { } nested)
            {
                return nested;
            }
        }

        return null;
    }
}
