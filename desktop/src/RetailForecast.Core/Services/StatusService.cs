using CommunityToolkit.Mvvm.ComponentModel;

namespace RetailForecast.Core.Services;

public enum StatusKind
{
    None,
    Info,
    Success,
    Warning,
    Error,
}

/// <summary>Application-wide busy state and status-bar messages.</summary>
public sealed partial class StatusService : ObservableObject
{
    private int _busyCount;
    private int _messageVersion;

    /// <summary>Success and info messages are cleared after this delay (errors stay until replaced).</summary>
    public TimeSpan AutoClearAfter { get; set; } = TimeSpan.FromSeconds(12);

    [ObservableProperty]
    private bool _isBusy;

    [ObservableProperty]
    private string _busyText = string.Empty;

    [ObservableProperty]
    private string _message = string.Empty;

    [ObservableProperty]
    private StatusKind _messageKind = StatusKind.None;

    public IDisposable BeginBusy(string text)
    {
        _busyCount++;
        BusyText = text;
        IsBusy = true;
        return new BusyScope(this);
    }

    public void Report(StatusKind kind, string message)
    {
        var version = ++_messageVersion;
        MessageKind = kind;
        Message = message;
        if (kind == StatusKind.Error)
        {
            AppLog.Warn(message);
        }
        else if (kind != StatusKind.None && AutoClearAfter > TimeSpan.Zero)
        {
            _ = ClearLaterAsync(version);
        }
    }

    public void Clear()
    {
        _messageVersion++;
        MessageKind = StatusKind.None;
        Message = string.Empty;
    }

    private async Task ClearLaterAsync(int version)
    {
        await Task.Delay(AutoClearAfter);
        if (version == _messageVersion)
        {
            Clear();
        }
    }

    public void Success(string message) => Report(StatusKind.Success, message);

    public void Error(string message) => Report(StatusKind.Error, message);

    public void Info(string message) => Report(StatusKind.Info, message);

    private void EndBusy()
    {
        _busyCount = Math.Max(0, _busyCount - 1);
        if (_busyCount == 0)
        {
            IsBusy = false;
            BusyText = string.Empty;
        }
    }

    private sealed class BusyScope(StatusService owner) : IDisposable
    {
        private bool _disposed;

        public void Dispose()
        {
            if (_disposed)
            {
                return;
            }

            _disposed = true;
            owner.EndBusy();
        }
    }
}
