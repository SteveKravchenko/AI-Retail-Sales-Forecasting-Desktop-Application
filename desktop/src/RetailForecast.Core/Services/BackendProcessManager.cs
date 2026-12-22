using System.Diagnostics;
using System.Net;
using System.Net.Sockets;

namespace RetailForecast.Core.Services;

public enum BackendState
{
    AlreadyRunning,
    Started,
    NotConfigured,
    Disabled,
    Failed,
}

public sealed record BackendStartResult(BackendState State, string Message)
{
    public bool IsRunning => State is BackendState.AlreadyRunning or BackendState.Started;
}

public sealed record BackendLaunchInfo(
    string FileName,
    IReadOnlyList<string> Arguments,
    string WorkingDirectory,
    IReadOnlyDictionary<string, string> Environment);

public interface IBackendManager
{
    bool IsManaged { get; }

    string BackendLogFile { get; }

    Task<BackendStartResult> EnsureRunningAsync(AppSettings settings, CancellationToken ct = default);

    Task<BackendStartResult> RestartAsync(AppSettings settings, CancellationToken ct = default);

    void Stop();
}

/// <summary>
/// Starts the forecasting service (bundled RetailForecastApi.exe or <c>python run_server.py</c>)
/// when it is not already reachable, and stops it again when the desktop application exits.
/// </summary>
public sealed class BackendProcessManager : IBackendManager, IDisposable
{
    public const string BundledExeName = "RetailForecastApi.exe";

    private readonly IForecastApiClient _api;
    private readonly ISecretProtector _protector;
    private readonly string _baseDirectory;
    private Process? _process;

    public BackendProcessManager(IForecastApiClient api, ISecretProtector protector, string? baseDirectory = null)
    {
        _api = api;
        _protector = protector;
        _baseDirectory = baseDirectory ?? AppContext.BaseDirectory;
    }

    public TimeSpan StartupTimeout { get; set; } = TimeSpan.FromSeconds(90);

    /// <summary>How long a crashed service's output may take to reach the log before the crash is reported.</summary>
    public TimeSpan OutputDrainTimeout { get; set; } = TimeSpan.FromSeconds(5);

    public string DataDirectory { get; set; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "RetailSalesForecasting",
        "backend");

    /// <summary>
    /// The address the app uses until the user types another (<see cref="AppSettings.DefaultApiUrl"/>). Only this
    /// address moves to a free port when another program holds its port; an address the user typed never changes.
    /// </summary>
    internal Uri DefaultAddress { get; set; } = new(AppSettings.DefaultApiUrl);

    public bool IsManaged => _process is { HasExited: false };

    public async Task<BackendStartResult> EnsureRunningAsync(AppSettings settings, CancellationToken ct = default)
    {
        _api.BaseAddress = new Uri(settings.ApiBaseUrl);
        if (await IsReachableAsync(ct).ConfigureAwait(false))
        {
            return new BackendStartResult(BackendState.AlreadyRunning, $"Connected to {settings.ApiBaseUrl}");
        }

        if (!settings.AutoStartBackend)
        {
            return new BackendStartResult(BackendState.Disabled, "The forecasting service is not running and auto-start is disabled.");
        }

        var launch = ResolveLaunch(settings);
        if (launch is null)
        {
            return new BackendStartResult(
                BackendState.NotConfigured,
                "The forecasting service could not be found. Set its location in Settings → Backend.");
        }

        var configured = new Uri(settings.ApiBaseUrl);
        var (address, conflict) = ChooseAddress(configured);
        if (conflict is not null)
        {
            return new BackendStartResult(BackendState.Failed, conflict);
        }

        if (address != configured)
        {
            launch = launch with { Arguments = WithPort(launch.Arguments, address.Port) };
            _api.BaseAddress = address;
        }

        try
        {
            StartProcess(launch);
        }
        catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException or IOException)
        {
            AppLog.Error("Failed to start backend", ex);
            return new BackendStartResult(BackendState.Failed, $"Could not start the forecasting service: {ex.Message}");
        }

        var deadline = DateTime.UtcNow + StartupTimeout;
        while (DateTime.UtcNow < deadline)
        {
            ct.ThrowIfCancellationRequested();
            if (_process is { HasExited: true } exited)
            {
                await DrainOutputAsync(exited, OutputDrainTimeout, ct).ConfigureAwait(false);
                var code = exited.ExitCode;
                _process = null;
                return new BackendStartResult(
                    BackendState.Failed,
                    $"The forecasting service exited with code {code}. See {BackendLogFile} for details.");
            }

            if (await IsReachableAsync(ct).ConfigureAwait(false))
            {
                AppLog.Info($"Backend started ({launch.FileName}) at {address}");
                return new BackendStartResult(
                    BackendState.Started,
                    address == configured
                        ? "Forecasting service started"
                        : $"Forecasting service started on port {address.Port}, because port {configured.Port} is taken");
            }

            await Task.Delay(500, ct).ConfigureAwait(false);
        }

        Stop();
        return new BackendStartResult(BackendState.Failed, "The forecasting service did not start in time.");
    }

    public async Task<BackendStartResult> RestartAsync(AppSettings settings, CancellationToken ct = default)
    {
        Stop();
        await Task.Delay(300, ct).ConfigureAwait(false);
        return await EnsureRunningAsync(settings, ct).ConfigureAwait(false);
    }

    public string BackendLogFile => Path.Combine(DataDirectory, "logs", "backend-console.log");

    /// <summary>Works out how to launch the backend for the current installation.</summary>
    public BackendLaunchInfo? ResolveLaunch(AppSettings settings)
    {
        var uri = new Uri(settings.ApiBaseUrl);
        var args = new List<string> { "--host", uri.Host, "--port", uri.Port.ToString(System.Globalization.CultureInfo.InvariantCulture) };
        var env = new Dictionary<string, string>
        {
            ["RSF_DATA_DIR"] = DataDirectory,
            ["RSF_LLM_WARMUP"] = "true",
            ["PYTHONUNBUFFERED"] = "1",
        };
        if (settings.OverrideDatabase)
        {
            env["RSF_DATABASE_URL"] = settings.BuildDatabaseUrl(Decrypt(settings.DatabasePasswordProtected, "database password"));
        }

        AddGptEnvironment(settings, env);

        var candidate = settings.BackendPath;
        if (string.IsNullOrWhiteSpace(candidate))
        {
            candidate = FindDefaultBackend();
        }

        if (string.IsNullOrWhiteSpace(candidate) || !File.Exists(candidate))
        {
            return null;
        }

        var workingDir = Path.GetDirectoryName(Path.GetFullPath(candidate))!;
        if (candidate.EndsWith(".py", StringComparison.OrdinalIgnoreCase))
        {
            var pyArgs = new List<string> { candidate };
            pyArgs.AddRange(args);
            return new BackendLaunchInfo(settings.PythonPath, pyArgs, workingDir, env);
        }

        return new BackendLaunchInfo(candidate, args, workingDir, env);
    }

    /// <summary>
    /// Works out where the service can listen. The configured address is kept when its port is free. When another
    /// program holds the port, the default address moves to a free port on this computer, while an address the user
    /// typed is kept and the conflict is returned for the user to resolve.
    /// </summary>
    internal (Uri Address, string? Conflict) ChooseAddress(Uri configured)
    {
        if (PortProblem(configured) is not { } problem)
        {
            return (configured, null);
        }

        if (configured != DefaultAddress)
        {
            return (configured, $"Port {configured.Port} is {problem}, so the forecasting service cannot start at {configured}. "
                + "Close the program using it, or enter a free port in Settings → Forecasting service → Service URL.");
        }

        int port;
        try
        {
            port = FreeLocalPort(IPAddress.Loopback);
        }
        catch (SocketException ex)
        {
            return (configured, $"Port {configured.Port} is {problem}, and no free port was found for the forecasting service: {ex.Message}");
        }

        AppLog.Warn($"Port {configured.Port} is {problem}; the forecasting service uses port {port} instead.");
        return (new UriBuilder(configured) { Port = port }.Uri, null);
    }

    /// <summary>
    /// Says why the service could not listen at <paramref name="address"/> ("in use by another program"), or returns
    /// null when it can, or when the address is not one of this computer's and cannot be checked from here.
    /// The probe opens a listening socket the way the service does, so it sees the same conflicts.
    /// </summary>
    internal static string? PortProblem(Uri address)
    {
        var host = address.DnsSafeHost;
        var ip = string.Equals(host, "localhost", StringComparison.OrdinalIgnoreCase)
            ? IPAddress.Loopback
            : IPAddress.TryParse(host, out var parsed) ? parsed : null;
        if (ip is null)
        {
            return null;
        }

        try
        {
            using var probe = new Socket(ip.AddressFamily, SocketType.Stream, ProtocolType.Tcp);
            if (!OperatingSystem.IsWindows())
            {
                // Python sets this outside Windows, so a port that only holds connections closing down is free to it.
                // On Windows the option would let the probe share a port another program listens on.
                probe.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true);
            }

            probe.Bind(new IPEndPoint(ip, address.Port));
            probe.Listen(1);
            return null;
        }
        catch (SocketException ex) when (ex.SocketErrorCode == SocketError.AddressAlreadyInUse)
        {
            return "in use by another program";
        }
        catch (SocketException ex) when (ex.SocketErrorCode == SocketError.AccessDenied)
        {
            return "reserved by Windows or another program";
        }
        catch (SocketException)
        {
            // Not an address of this computer, for example: the service reports its own error.
            return null;
        }
    }

    private static int FreeLocalPort(IPAddress ip)
    {
        var listener = new TcpListener(ip, 0);
        listener.Start();
        try
        {
            return ((IPEndPoint)listener.LocalEndpoint).Port;
        }
        finally
        {
            listener.Stop();
        }
    }

    private static List<string> WithPort(IReadOnlyList<string> arguments, int port)
    {
        var result = arguments.ToList();
        var index = result.LastIndexOf("--port");
        result[index + 1] = port.ToString(System.Globalization.CultureInfo.InvariantCulture);
        return result;
    }

    private string? FindDefaultBackend()
    {
        // 1) Installed layout: <app>\backend\RetailForecastApi.exe
        foreach (var name in new[] { BundledExeName, "RetailForecastApi" })
        {
            var bundled = Path.Combine(_baseDirectory, "backend", name);
            if (File.Exists(bundled))
            {
                return bundled;
            }
        }

        // 2) Development layout: walk up to the repository root and use backend\run_server.py
        var dir = new DirectoryInfo(_baseDirectory);
        for (var i = 0; i < 8 && dir is not null; i++, dir = dir.Parent)
        {
            var script = Path.Combine(dir.FullName, "backend", "run_server.py");
            if (File.Exists(script))
            {
                return script;
            }
        }

        return null;
    }

    /// <summary>Tells the service which language model to preprocess with (RSF_LLM_PROVIDER and RSF_OPENAI_*).</summary>
    private void AddGptEnvironment(AppSettings settings, Dictionary<string, string> env)
    {
        switch (settings.GptProvider)
        {
            case GptProvider.OpenAi:
                env["RSF_LLM_PROVIDER"] = "openai";
                env["RSF_OPENAI_BASE_URL"] = AppSettings.OpenAiBaseUrl;
                env["RSF_OPENAI_MODEL"] = settings.OpenAiModel;
                if (Decrypt(settings.OpenAiApiKeyProtected, "OpenAI API key") is { Length: > 0 } key)
                {
                    env["RSF_OPENAI_API_KEY"] = key;
                }

                break;
            case GptProvider.LocalServer:
                env["RSF_LLM_PROVIDER"] = "openai";
                env["RSF_OPENAI_BASE_URL"] = settings.LocalGptServerUrl;
                env["RSF_OPENAI_MODEL"] = settings.LocalGptModel;
                break;
            default:
                env["RSF_LLM_PROVIDER"] = "gpt2";
                break;
        }
    }

    private string? Decrypt(string? protectedText, string what)
    {
        if (string.IsNullOrEmpty(protectedText))
        {
            return null;
        }

        try
        {
            return _protector.Unprotect(protectedText);
        }
        catch (Exception ex)
        {
            AppLog.Warn($"Stored {what} could not be decrypted: {ex.Message}");
            return null;
        }
    }

    /// <summary>
    /// Waits until the last output of an exited service is in the log. <see cref="Process.HasExited"/> turns true
    /// before the output readers deliver the final lines, which hold the reason for a crash, so without this wait
    /// the log the user is pointed to can lack them. A child process that keeps the output open cannot hold up
    /// the report for longer than <paramref name="limit"/>.
    /// </summary>
    private static async Task DrainOutputAsync(Process process, TimeSpan limit, CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(limit);
        try
        {
            await process.WaitForExitAsync(timeout.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            AppLog.Warn($"The forecasting service exited, but its output did not close within {limit.TotalSeconds:0.#} s.");
        }
    }

    private void StartProcess(BackendLaunchInfo launch)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(BackendLogFile)!);
        var info = new ProcessStartInfo
        {
            FileName = launch.FileName,
            WorkingDirectory = launch.WorkingDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        foreach (var arg in launch.Arguments)
        {
            info.ArgumentList.Add(arg);
        }

        foreach (var (key, value) in launch.Environment)
        {
            info.Environment[key] = value;
        }

        var process = new Process { StartInfo = info, EnableRaisingEvents = true };
        var logLock = new object();

        void Append(string? line)
        {
            if (line is null)
            {
                return;
            }

            lock (logLock)
            {
                try
                {
                    File.AppendAllText(BackendLogFile, line + Environment.NewLine);
                }
                catch (IOException)
                {
                    // ignore logging failures
                }
            }
        }

        process.OutputDataReceived += (_, e) => Append(e.Data);
        process.ErrorDataReceived += (_, e) => Append(e.Data);
        if (!process.Start())
        {
            throw new InvalidOperationException("Process.Start returned false.");
        }

        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
        _process = process;
        AppLog.Info($"Launching backend: {launch.FileName} {string.Join(' ', launch.Arguments)}");
    }

    private async Task<bool> IsReachableAsync(CancellationToken ct)
    {
        try
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(TimeSpan.FromSeconds(3));
            await _api.GetHealthAsync(timeout.Token).ConfigureAwait(false);
            return true;
        }
        catch (ApiException)
        {
            return false;
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return false;
        }
    }

    public void Stop()
    {
        var process = _process;
        _process = null;
        if (process is null)
        {
            return;
        }

        try
        {
            if (!process.HasExited)
            {
                process.Kill(entireProcessTree: true);
                process.WaitForExit(5000);
            }
        }
        catch (Exception ex) when (ex is InvalidOperationException or System.ComponentModel.Win32Exception)
        {
            AppLog.Warn($"Backend shutdown: {ex.Message}");
        }
        finally
        {
            process.Dispose();
        }
    }

    public void Dispose() => Stop();
}
