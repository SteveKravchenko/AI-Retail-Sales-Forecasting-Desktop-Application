using System.Globalization;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace RetailForecast.Desktop.Controls;

/// <summary>Month/year picker ("Jan 2025" + calendar icon) with a 12-month popup grid.</summary>
public partial class MonthPicker : UserControl
{
    public static readonly DependencyProperty SelectedDateProperty = DependencyProperty.Register(
        nameof(SelectedDate),
        typeof(DateTime),
        typeof(MonthPicker),
        new FrameworkPropertyMetadata(new DateTime(DateTime.Today.Year, DateTime.Today.Month, 1), FrameworkPropertyMetadataOptions.BindsTwoWayByDefault, OnSelectedDateChanged));

    private static readonly CultureInfo English = CultureInfo.GetCultureInfo("en-US");
    private readonly Button[] _months = new Button[12];
    private int _displayYear;

    public MonthPicker()
    {
        InitializeComponent();
        for (var i = 0; i < 12; i++)
        {
            var month = i + 1;
            var button = new Button
            {
                Content = English.DateTimeFormat.GetAbbreviatedMonthName(month),
                Margin = new Thickness(3),
                MinHeight = 36,
                Padding = new Thickness(0),
                Tag = month,
            };
            AutomationProperties.SetName(button, English.DateTimeFormat.GetMonthName(month));
            button.Click += OnMonthClicked;
            _months[i] = button;
            MonthGrid.Children.Add(button);
        }

        Toggle.Checked += (_, _) =>
        {
            _displayYear = SelectedDate.Year;
            Refresh();
        };
        Refresh();
    }

    public DateTime SelectedDate
    {
        get => (DateTime)GetValue(SelectedDateProperty);
        set => SetValue(SelectedDateProperty, value);
    }

    private static void OnSelectedDateChanged(DependencyObject d, DependencyPropertyChangedEventArgs e)
    {
        var picker = (MonthPicker)d;
        picker._displayYear = picker.SelectedDate.Year;
        picker.Refresh();
    }

    private void Refresh()
    {
        if (_displayYear == 0)
        {
            _displayYear = SelectedDate.Year;
        }

        LabelText.Text = SelectedDate.ToString("MMM yyyy", English);
        YearText.Text = _displayYear.ToString(CultureInfo.InvariantCulture);
        for (var i = 0; i < 12; i++)
        {
            var selected = _displayYear == SelectedDate.Year && i + 1 == SelectedDate.Month;
            _months[i].SetResourceReference(StyleProperty, selected ? "Button.Primary" : "Button.Ghost");
        }
    }

    private void OnMonthClicked(object sender, RoutedEventArgs e)
    {
        SelectedDate = new DateTime(_displayYear, (int)((Button)sender).Tag, 1);
        Toggle.IsChecked = false;
    }

    private void OnPreviousYear(object sender, RoutedEventArgs e)
    {
        _displayYear--;
        Refresh();
    }

    private void OnNextYear(object sender, RoutedEventArgs e)
    {
        _displayYear++;
        Refresh();
    }
}
