using System.Windows.Controls;
using System.Windows.Input;
using RetailForecast.Core.ViewModels;

namespace RetailForecast.Desktop.Views;

public partial class HistoryView : UserControl
{
    public HistoryView() => InitializeComponent();

    private async void OnRowDoubleClick(object sender, MouseButtonEventArgs e)
    {
        if (DataContext is HistoryViewModel vm && Grid.SelectedItem is HistoryRow row)
        {
            await vm.OpenCommand.ExecuteAsync(row);
        }
    }
}
