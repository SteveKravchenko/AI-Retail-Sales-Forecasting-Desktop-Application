using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace RetailForecast.Desktop.Controls;

/// <summary>Attached behaviour: a left click opens the button's ContextMenu below it (drop-down / split buttons).</summary>
public static class DropDown
{
    public static readonly DependencyProperty OpenOnClickProperty =
        DependencyProperty.RegisterAttached("OpenOnClick", typeof(bool), typeof(DropDown), new PropertyMetadata(false, OnChanged));

    public static bool GetOpenOnClick(DependencyObject element) => (bool)element.GetValue(OpenOnClickProperty);

    public static void SetOpenOnClick(DependencyObject element, bool value) => element.SetValue(OpenOnClickProperty, value);

    private static void OnChanged(DependencyObject d, DependencyPropertyChangedEventArgs e)
    {
        if (d is not ButtonBase button)
        {
            return;
        }

        button.Click -= OnClick;
        if ((bool)e.NewValue)
        {
            button.Click += OnClick;
        }
    }

    private static void OnClick(object sender, RoutedEventArgs e)
    {
        if (sender is not FrameworkElement element || element.ContextMenu is not { } menu)
        {
            return;
        }

        // The menu is not in the visual tree: give it the button's DataContext so command bindings work.
        menu.DataContext = element.DataContext;
        menu.PlacementTarget = element;
        menu.Placement = PlacementMode.Bottom;
        menu.IsOpen = true;
    }
}
