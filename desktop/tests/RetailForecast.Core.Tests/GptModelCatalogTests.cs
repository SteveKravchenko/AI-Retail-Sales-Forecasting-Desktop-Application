using System.Net;
using RetailForecast.Core.Models;
using RetailForecast.Core.Services;

namespace RetailForecast.Core.Tests;

public class GptModelCatalogTests
{
    private const string OpenAiList = """
        {"object":"list","data":[
          {"id":"gpt-4o","object":"model","created":1715367049,"owned_by":"system"},
          {"id":"gpt-new-mini","object":"model","created":1766000000,"owned_by":"system"},
          {"id":"gpt-new","object":"model","created":1766000000,"owned_by":"system"},
          {"id":"gpt-new-pro","object":"model","created":1766000001,"owned_by":"system"},
          {"id":"gpt-4o-realtime-preview","object":"model","created":1727659998,"owned_by":"system"},
          {"id":"gpt-4o-mini-tts","object":"model","created":1742403959,"owned_by":"system"},
          {"id":"gpt-image-1","object":"model","created":1745517030,"owned_by":"system"},
          {"id":"gpt-3.5-turbo-instruct","object":"model","created":1692901427,"owned_by":"system"},
          {"id":"text-embedding-3-large","object":"model","created":1705953180,"owned_by":"system"},
          {"id":"whisper-1","object":"model","created":1677532384,"owned_by":"openai-internal"},
          {"id":"o3","object":"model","created":1744225308,"owned_by":"system"}
        ]}
        """;

    private static (GptModelCatalog Catalog, FakeHttpHandler Handler) Create(Func<FakeHttpHandler, FakeHttpHandler> routes)
    {
        var handler = routes(new FakeHttpHandler());
        return (new GptModelCatalog(new HttpClient(handler)), handler);
    }

    [Fact]
    public async Task OpenAi_lists_gpt_chat_models_newest_first_with_the_key()
    {
        string? auth = null;
        var (catalog, _) = Create(h => h.On(HttpMethod.Get, "v1/models", r =>
        {
            auth = r.Headers.Authorization?.ToString();
            return FakeHttpHandler.Response(OpenAiList);
        }));

        var models = await catalog.ListModelsAsync("https://api.openai.com/v1", "sk-test");

        Assert.Equal(["gpt-new-mini", "gpt-new", "gpt-4o"], models);
        Assert.Equal("Bearer sk-test", auth);
    }

    [Fact]
    public async Task Local_server_lists_every_model_gpt_oss_first_without_a_key()
    {
        string? auth = "unset";
        var (catalog, handler) = Create(h => h.On(HttpMethod.Get, "v1/models", r =>
        {
            auth = r.Headers.Authorization?.ToString();
            return FakeHttpHandler.Response("""{"object":"list","data":[{"id":"llama3.2:latest"},{"id":"gpt-oss:20b"},{"id":"Qwen3"}]}""");
        }));

        var models = await catalog.ListModelsAsync("http://localhost:11434", null);

        Assert.Equal(["gpt-oss:20b", "llama3.2:latest", "Qwen3"], models);
        Assert.Null(auth);
        Assert.Equal("v1/models", handler.Requests.Single().PathAndQuery);
    }

    [Theory]
    [InlineData(HttpStatusCode.Unauthorized, """{"error":{"message":"Incorrect API key provided: sk-te**st."}}""", "The API key was refused (Incorrect API key provided: sk-te**st.).")]
    [InlineData(HttpStatusCode.NotFound, "404 page not found", "http://localhost:11434/v1 has no model list. Check the address; it usually ends in /v1.")]
    [InlineData(HttpStatusCode.InternalServerError, """{"error":"model runner crashed"}""", "localhost:11434 answered 500: model runner crashed")]
    public async Task Server_errors_say_what_to_fix(HttpStatusCode status, string body, string expected)
    {
        var (catalog, _) = Create(h => h.OnJson(HttpMethod.Get, "v1/models", body, status));

        var error = await Assert.ThrowsAsync<GptCatalogException>(() => catalog.ListModelsAsync("http://localhost:11434/v1", "sk-test"));

        Assert.Equal(expected, error.Message);
    }

    [Fact]
    public async Task A_stopped_local_server_is_named()
    {
        var (catalog, _) = Create(h => { h.Offline = true; return h; });

        var error = await Assert.ThrowsAsync<GptCatalogException>(() => catalog.ListModelsAsync("http://localhost:11434/v1", null));

        Assert.StartsWith("Nothing answers at http://localhost:11434/v1. Start Ollama or LM Studio", error.Message);
    }

    [Fact]
    public async Task A_non_openai_answer_is_rejected()
    {
        var (catalog, _) = Create(h => h.On(HttpMethod.Get, "v1/models", _ =>
            new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent("<html>router login</html>") }));

        var error = await Assert.ThrowsAsync<GptCatalogException>(() => catalog.ListModelsAsync("http://192.168.1.1/v1", null));

        Assert.Contains("did not answer like an OpenAI-compatible server", error.Message);
    }

    [Theory]
    [InlineData("http://localhost:11434", "http://localhost:11434/v1")]
    [InlineData(" http://localhost:1234/v1/ ", "http://localhost:1234/v1")]
    [InlineData("https://api.openai.com/v1", "https://api.openai.com/v1")]
    public void Base_urls_are_normalised(string given, string expected) =>
        Assert.Equal(expected, GptModelCatalog.NormalizeBaseUrl(given));

    [Theory]
    [InlineData("")]
    [InlineData("localhost:11434")]
    [InlineData("ftp://host/v1")]
    public void Bad_base_urls_are_refused(string given) =>
        Assert.Throws<GptCatalogException>(() => GptModelCatalog.NormalizeBaseUrl(given));

    [Fact]
    public async Task Health_with_a_gpt_server_is_read()
    {
        const string json = """
            {"status":"ok","version":"1.0.0","app_name":"Retail Sales Forecasting",
             "database":{"connected":true,"engine":"MySQL","version":"8.0","error":null},
             "llm":{"enabled":true,"engine":"gpt","provider":"openai","model":"gpt-oss:20b","server":"localhost:11434","fallback":"gpt2","loaded":true,"error":null},
             "forecasting_engine":"prophet","prophet_version":"1.6.0","server_time":"2026-12-19T10:00:00Z"}
            """;
        var handler = new FakeHttpHandler().OnJson(HttpMethod.Get, "health", json);
        var api = new ForecastApiClient(new HttpClient(handler), new Uri("http://127.0.0.1:8000/"));

        var health = await api.GetHealthAsync();

        Assert.Equal(new LlmStatus(true, "gpt", "gpt-oss:20b", true, null, "openai", "localhost:11434", "gpt2"), health.Llm);
        Assert.True(health.Llm.UsesGptServer);
    }
}
