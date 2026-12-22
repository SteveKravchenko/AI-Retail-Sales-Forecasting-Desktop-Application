using System.Net;
using System.Net.Sockets;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.Tests;

public class BackendProcessManagerTests
{
    private static string RepoRoot()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir is not null && !File.Exists(Path.Combine(dir.FullName, "backend", "run_server.py")))
        {
            dir = dir.Parent;
        }

        return dir?.FullName ?? throw new InvalidOperationException("Repository root not found.");
    }

    private static BackendProcessManager Create(string baseDirectory, FakeHttpHandler? handler = null) =>
        new(new ForecastApiClient(new HttpClient(handler ?? new FakeHttpHandler { Offline = true }), new Uri(AppSettings.DefaultApiUrl)),
            new PassthroughSecretProtector(),
            baseDirectory);

    [Fact]
    public void Development_layout_uses_python_and_run_server()
    {
        var manager = Create(AppContext.BaseDirectory);
        var settings = new AppSettings { ApiBaseUrl = "http://127.0.0.1:8123/", PythonPath = "/usr/bin/python3" };

        var launch = manager.ResolveLaunch(settings)!;

        Assert.Equal("/usr/bin/python3", launch.FileName);
        Assert.EndsWith(Path.Combine("backend", "run_server.py"), launch.Arguments[0]);
        Assert.Equal(["--host", "127.0.0.1", "--port", "8123"], launch.Arguments.Skip(1));
        Assert.Equal(Path.Combine(RepoRoot(), "backend"), launch.WorkingDirectory);
        Assert.Equal("true", launch.Environment["RSF_LLM_WARMUP"]);
        Assert.False(launch.Environment.ContainsKey("RSF_DATABASE_URL"));
    }

    [Fact]
    public void Installed_layout_prefers_the_bundled_executable()
    {
        using var dir = new TempDir();
        Directory.CreateDirectory(dir.File("backend"));
        File.WriteAllText(dir.File(Path.Combine("backend", BackendProcessManager.BundledExeName)), "");
        var manager = Create(dir.Path);

        var launch = manager.ResolveLaunch(new AppSettings())!;

        Assert.Equal(dir.File(Path.Combine("backend", BackendProcessManager.BundledExeName)), launch.FileName);
        Assert.Equal(["--host", "127.0.0.1", "--port", "8000"], launch.Arguments);
    }

    [Fact]
    public void Gpt2_is_the_default_language_model()
    {
        var launch = Create(AppContext.BaseDirectory).ResolveLaunch(new AppSettings())!;

        Assert.Equal("gpt2", launch.Environment["RSF_LLM_PROVIDER"]);
        Assert.DoesNotContain(launch.Environment.Keys, k => k.StartsWith("RSF_OPENAI_", StringComparison.Ordinal));
    }

    [Fact]
    public void OpenAi_choice_passes_the_model_and_the_decrypted_key()
    {
        var settings = new AppSettings { GptProvider = GptProvider.OpenAi, OpenAiModel = "gpt-test", OpenAiApiKeyProtected = "sk-test" };

        var env = Create(AppContext.BaseDirectory).ResolveLaunch(settings)!.Environment;

        Assert.Equal("openai", env["RSF_LLM_PROVIDER"]);
        Assert.Equal("https://api.openai.com/v1", env["RSF_OPENAI_BASE_URL"]);
        Assert.Equal("gpt-test", env["RSF_OPENAI_MODEL"]);
        Assert.Equal("sk-test", env["RSF_OPENAI_API_KEY"]);
    }

    [Fact]
    public void Local_gpt_oss_choice_passes_the_server_and_no_key()
    {
        var settings = new AppSettings
        {
            GptProvider = GptProvider.LocalServer,
            LocalGptServerUrl = "http://localhost:1234/v1",
            LocalGptModel = "openai/gpt-oss-20b",
            OpenAiApiKeyProtected = "sk-not-for-local",
        };

        var env = Create(AppContext.BaseDirectory).ResolveLaunch(settings)!.Environment;

        Assert.Equal("openai", env["RSF_LLM_PROVIDER"]);
        Assert.Equal("http://localhost:1234/v1", env["RSF_OPENAI_BASE_URL"]);
        Assert.Equal("openai/gpt-oss-20b", env["RSF_OPENAI_MODEL"]);
        Assert.False(env.ContainsKey("RSF_OPENAI_API_KEY"));
    }

    [Fact]
    public void Database_override_is_passed_with_the_decrypted_password()
    {
        var manager = Create(AppContext.BaseDirectory);
        var settings = new AppSettings { OverrideDatabase = true, DatabaseHost = "db", DatabasePasswordProtected = "pw" };

        var launch = manager.ResolveLaunch(settings)!;

        Assert.Equal("mysql+pymysql://rsf:pw@db:3306/retail_forecast?charset=utf8mb4", launch.Environment["RSF_DATABASE_URL"]);
    }

    [Fact]
    public void Missing_backend_cannot_be_resolved()
    {
        using var dir = new TempDir();
        var manager = Create(dir.Path);
        Assert.Null(manager.ResolveLaunch(new AppSettings()));
        Assert.Null(manager.ResolveLaunch(new AppSettings { BackendPath = dir.File("nope.exe") }));
    }

    [Fact]
    public async Task Running_service_is_reused()
    {
        var manager = Create(AppContext.BaseDirectory, FakeHttpHandler.WithSampleData());

        var result = await manager.EnsureRunningAsync(new AppSettings());

        Assert.Equal(BackendState.AlreadyRunning, result.State);
        Assert.True(result.IsRunning);
        Assert.False(manager.IsManaged);
    }

    [Fact]
    public async Task Auto_start_can_be_disabled()
    {
        var manager = Create(AppContext.BaseDirectory);
        var result = await manager.EnsureRunningAsync(new AppSettings { AutoStartBackend = false });
        Assert.Equal(BackendState.Disabled, result.State);
    }

    [Fact]
    public async Task Unknown_location_reports_not_configured()
    {
        using var dir = new TempDir();
        var manager = Create(dir.Path);
        var result = await manager.EnsureRunningAsync(new AppSettings());
        Assert.Equal(BackendState.NotConfigured, result.State);
        Assert.False(result.IsRunning);
    }

    [Fact]
    public void A_free_port_is_kept()
    {
        var manager = Create(AppContext.BaseDirectory);
        var address = new Uri($"http://127.0.0.1:{FreePort()}/");
        manager.DefaultAddress = address;

        var (chosen, conflict) = manager.ChooseAddress(address);

        Assert.Equal(address, chosen);
        Assert.Null(conflict);
    }

    [Fact]
    public void A_taken_default_port_moves_to_a_free_one()
    {
        using var other = Occupy(out var port);
        var manager = Create(AppContext.BaseDirectory);
        manager.DefaultAddress = new Uri($"http://127.0.0.1:{port}/");
        Assert.NotNull(BackendProcessManager.PortProblem(manager.DefaultAddress));

        var (chosen, conflict) = manager.ChooseAddress(manager.DefaultAddress);

        Assert.Null(conflict);
        Assert.Equal("127.0.0.1", chosen.Host);
        Assert.NotEqual(port, chosen.Port);
        Assert.Null(BackendProcessManager.PortProblem(chosen));
    }

    [Fact]
    public async Task A_taken_port_the_user_typed_is_kept_and_named()
    {
        using var other = Occupy(out var port);
        var manager = Create(AppContext.BaseDirectory);
        var typed = $"http://127.0.0.1:{port}/";

        var (chosen, conflict) = manager.ChooseAddress(new Uri(typed));
        var result = await manager.EnsureRunningAsync(new AppSettings { ApiBaseUrl = typed });

        Assert.Equal(new Uri(typed), chosen);
        Assert.NotNull(conflict);
        Assert.Equal(BackendState.Failed, result.State);
        Assert.StartsWith($"Port {port} is ", result.Message);
        Assert.Contains("another program", result.Message);
        Assert.Contains(typed, result.Message);
        Assert.Contains("Service URL", result.Message);
        Assert.False(manager.IsManaged);
    }

    [Fact]
    public void Addresses_of_other_computers_are_not_probed()
    {
        Assert.Null(BackendProcessManager.PortProblem(new Uri("http://forecast-server:8000/")));
    }

    /// <summary>Starts a stand-in service that answers /health while another program holds the default port.</summary>
    [SkippableFact]
    public async Task The_service_starts_on_a_free_port_when_the_default_one_is_taken()
    {
        var python = Environment.GetEnvironmentVariable("RSF_TEST_PYTHON") ?? "python3";
        Skip.IfNot(CanRun(python), "python is not available");
        using var dir = new TempDir();
        File.WriteAllText(dir.File("health.json"), Fixtures.Json("health"));
        var script = dir.File("run_server.py");
        File.WriteAllText(script, HealthServerScript);
        using var other = Occupy(out var port);
        var defaultAddress = new Uri($"http://127.0.0.1:{port}/");
        var api = new ForecastApiClient(new HttpClient(), defaultAddress);
        using var manager = new BackendProcessManager(api, new PassthroughSecretProtector(), dir.Path)
        {
            DataDirectory = dir.File("data"),
            DefaultAddress = defaultAddress,
            StartupTimeout = TimeSpan.FromSeconds(60),
        };

        try
        {
            var result = await manager.EnsureRunningAsync(new AppSettings { ApiBaseUrl = defaultAddress.AbsoluteUri, BackendPath = script, PythonPath = python });

            Assert.True(result.IsRunning, result.Message + Environment.NewLine + (File.Exists(manager.BackendLogFile) ? File.ReadAllText(manager.BackendLogFile) : string.Empty));
            Assert.Equal(BackendState.Started, result.State);
            Assert.NotEqual(port, api.BaseAddress.Port);
            Assert.Equal($"Forecasting service started on port {api.BaseAddress.Port}, because port {port} is taken", result.Message);
            Assert.Equal("1.0.0", (await api.GetHealthAsync()).Version);
        }
        finally
        {
            manager.Stop();
        }
    }

    private const string HealthServerScript = """
        import argparse
        import http.server
        import os

        parser = argparse.ArgumentParser()
        parser.add_argument("--host")
        parser.add_argument("--port", type=int)
        args = parser.parse_args()
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "health.json"), "rb") as f:
            body = f.read()


        class Health(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)


        http.server.HTTPServer((args.host, args.port), Health).serve_forever()
        """;

    [SkippableFact]
    public async Task Crashing_backend_is_detected()
    {
        using var dir = new TempDir();
        var script = dir.File("run_server.py");
        File.WriteAllText(script, "import sys; print('boom'); sys.exit(3)");
        var manager = Create(dir.Path);
        manager.DataDirectory = dir.File("data");
        var python = Environment.GetEnvironmentVariable("RSF_TEST_PYTHON") ?? "python3";
        Skip.IfNot(CanRun(python), "python is not available");

        var result = await manager.EnsureRunningAsync(new AppSettings { BackendPath = script, PythonPath = python, ApiBaseUrl = $"http://127.0.0.1:{FreePort()}/" });

        Assert.Equal(BackendState.Failed, result.State);
        Assert.Contains("exited with code 3", result.Message);
        Assert.Contains("boom", File.ReadAllText(manager.BackendLogFile));
    }

    [SkippableFact]
    public async Task A_crash_is_reported_even_when_a_child_keeps_the_output_open()
    {
        using var dir = new TempDir();
        var script = dir.File("run_server.py");
        File.WriteAllText(
            script,
            "import subprocess, sys\n"
            + "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4)'])\n"
            + "print('boom', flush=True)\n"
            + "sys.exit(3)\n");
        var manager = Create(dir.Path);
        manager.DataDirectory = dir.File("data");
        manager.OutputDrainTimeout = TimeSpan.FromMilliseconds(500);
        var python = Environment.GetEnvironmentVariable("RSF_TEST_PYTHON") ?? "python3";
        Skip.IfNot(CanRun(python), "python is not available");

        var watch = System.Diagnostics.Stopwatch.StartNew();
        var result = await manager.EnsureRunningAsync(new AppSettings { BackendPath = script, PythonPath = python, ApiBaseUrl = $"http://127.0.0.1:{FreePort()}/" });

        Assert.Equal(BackendState.Failed, result.State);
        Assert.Contains("exited with code 3", result.Message);
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(3.5), $"The crash took {watch.Elapsed} to report.");
    }

    /// <summary>
    /// Starts the real FastAPI backend through the desktop launcher. Requires RSF_TEST_PYTHON (an interpreter with
    /// the backend requirements) and a MySQL server reachable with the backend's default/.env configuration
    /// (or RSF_TEST_MYSQL_URL).
    /// </summary>
    /// <summary>
    /// Starts the real service with "gpt-oss on this computer" chosen and checks the choice arrives (RSF_TEST_PYTHON).
    /// With RSF_TEST_GPT_BASE_URL and RSF_TEST_GPT_MODEL the service reaches that GPT server; otherwise it is pointed
    /// at an address where nothing listens and must say so while GPT-2 stands in.
    /// </summary>
    [SkippableFact]
    public async Task Launches_the_real_backend_with_the_gpt_choice()
    {
        var python = Environment.GetEnvironmentVariable("RSF_TEST_PYTHON");
        Skip.If(string.IsNullOrEmpty(python), "RSF_TEST_PYTHON is not set");
        var gptUrl = Environment.GetEnvironmentVariable("RSF_TEST_GPT_BASE_URL");
        var gptModel = Environment.GetEnvironmentVariable("RSF_TEST_GPT_MODEL");
        var live = !string.IsNullOrEmpty(gptUrl) && !string.IsNullOrEmpty(gptModel);
        using var dir = new TempDir();
        var port = FreePort();
        var api = new ForecastApiClient(new HttpClient(), new Uri($"http://127.0.0.1:{port}/"));
        using var manager = new BackendProcessManager(api, new PassthroughSecretProtector(), AppContext.BaseDirectory)
        {
            DataDirectory = dir.File("data"),
            StartupTimeout = TimeSpan.FromMinutes(3),
        };
        var settings = new AppSettings
        {
            ApiBaseUrl = $"http://127.0.0.1:{port}/",
            PythonPath = python!,
            GptProvider = GptProvider.LocalServer,
            LocalGptServerUrl = live ? gptUrl!.TrimEnd('/') : $"http://127.0.0.1:{FreePort()}/v1",
            LocalGptModel = live ? gptModel! : "gpt-oss:20b",
        };

        try
        {
            var result = await manager.EnsureRunningAsync(settings);
            Assert.True(result.IsRunning, result.Message + Environment.NewLine + (File.Exists(manager.BackendLogFile) ? File.ReadAllText(manager.BackendLogFile) : string.Empty));

            // The service checks the GPT server in the background after it starts.
            var llm = (await api.GetHealthAsync()).Llm;
            for (var i = 0; i < 120 && !llm.Loaded && llm.Error is null; i++)
            {
                await Task.Delay(500);
                llm = (await api.GetHealthAsync()).Llm;
            }

            Assert.Equal("openai", llm.Provider);
            Assert.Equal(settings.LocalGptModel, llm.Model);
            Assert.Equal(new Uri(settings.LocalGptServerUrl).Authority, llm.Server);
            if (live)
            {
                Assert.True(llm.Loaded, llm.Error);
                Assert.Equal("gpt", llm.Engine);
            }
            else
            {
                Assert.False(llm.Loaded);
                Assert.Contains("Cannot reach the GPT server", llm.Error);
                Assert.Equal("gpt2", llm.Fallback);
            }
        }
        finally
        {
            manager.Stop();
        }
    }

    [SkippableFact]
    public async Task Launches_the_real_backend()
    {
        var python = Environment.GetEnvironmentVariable("RSF_TEST_PYTHON");
        Skip.If(string.IsNullOrEmpty(python), "RSF_TEST_PYTHON is not set");
        using var dir = new TempDir();
        var port = FreePort();
        var http = new HttpClient();
        var api = new ForecastApiClient(http, new Uri($"http://127.0.0.1:{port}/"));
        using var manager = new BackendProcessManager(api, new PassthroughSecretProtector(), AppContext.BaseDirectory)
        {
            DataDirectory = dir.File("data"),
            StartupTimeout = TimeSpan.FromMinutes(3),
        };
        var settings = new AppSettings { ApiBaseUrl = $"http://127.0.0.1:{port}/", PythonPath = python! };
        if (Environment.GetEnvironmentVariable("RSF_TEST_MYSQL_URL") is { Length: > 0 } url && Uri.TryCreate(url.Replace("mysql+pymysql", "mysql", StringComparison.Ordinal), UriKind.Absolute, out var db))
        {
            var credentials = db.UserInfo.Split(':', 2);
            settings.OverrideDatabase = true;
            settings.DatabaseHost = db.Host;
            settings.DatabasePort = db.Port > 0 ? db.Port : 3306;
            settings.DatabaseName = db.AbsolutePath.Trim('/');
            settings.DatabaseUser = Uri.UnescapeDataString(credentials[0]);
            settings.DatabasePasswordProtected = credentials.Length > 1 ? Uri.UnescapeDataString(credentials[1]) : null;
        }

        try
        {
            var result = await manager.EnsureRunningAsync(settings);
            Assert.True(result.IsRunning, result.Message + Environment.NewLine + (File.Exists(manager.BackendLogFile) ? File.ReadAllText(manager.BackendLogFile) : string.Empty));
            Assert.Equal(BackendState.Started, result.State);
            Assert.True(manager.IsManaged);
            var health = await api.GetHealthAsync();
            Assert.Equal("1.1.0", health.Version);
        }
        finally
        {
            manager.Stop();
        }

        Assert.False(manager.IsManaged);
        await Assert.ThrowsAsync<ApiException>(() => api.GetHealthAsync());
    }

    private static bool CanRun(string file)
    {
        try
        {
            using var p = System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(file, "--version")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
            });
            p!.WaitForExit(10_000);
            return p.ExitCode == 0;
        }
        catch (System.ComponentModel.Win32Exception)
        {
            return false;
        }
    }

    /// <summary>Stands in for another program listening on a free local port.</summary>
    private static Socket Occupy(out int port)
    {
        var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
        socket.Bind(new IPEndPoint(IPAddress.Loopback, 0));
        socket.Listen(1);
        port = ((IPEndPoint)socket.LocalEndPoint!).Port;
        return socket;
    }

    internal static int FreePort()
    {
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        return ((IPEndPoint)listener.LocalEndpoint).Port;
    }
}
