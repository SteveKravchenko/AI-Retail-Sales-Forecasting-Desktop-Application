using System.IO;
using System.Windows;
using System.Windows.Controls;
using RetailForecast.Core.ViewModels;

namespace RetailForecast.Desktop.Views;

public partial class DashboardView : UserControl
{
    public DashboardView() => InitializeComponent();

    private static string? DroppedFile(DragEventArgs e) =>
        e.Data.GetDataPresent(DataFormats.FileDrop) && e.Data.GetData(DataFormats.FileDrop) is string[] { Length: > 0 } files
            ? files[0]
            : null;

    private void OnDragEnter(object sender, DragEventArgs e)
    {
        OnDragOver(sender, e);
        if (e.Effects != DragDropEffects.None)
        {
            DropZoneFill.SetResourceReference(System.Windows.Shapes.Shape.FillProperty, "Brush.DropZoneActive");
        }
    }

    private void OnDragOver(object sender, DragEventArgs e)
    {
        var file = DroppedFile(e);
        e.Effects = file is not null && DashboardViewModel.IsSupportedFile(file) ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
    }

    private void OnDragLeave(object sender, DragEventArgs e) =>
        DropZoneFill.SetResourceReference(System.Windows.Shapes.Shape.FillProperty, "Brush.DropZone");

    private async void OnDrop(object sender, DragEventArgs e)
    {
        OnDragLeave(sender, e);
        if (DroppedFile(e) is { } file && DataContext is DashboardViewModel vm && File.Exists(file))
        {
            await vm.UploadFileAsync(file);
        }
    }
}
