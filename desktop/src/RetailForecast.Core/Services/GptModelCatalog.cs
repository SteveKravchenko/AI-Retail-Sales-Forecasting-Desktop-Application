using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;

namespace RetailForecast.Core.Services;

/// <summary>A model list could not be read; the message says what to fix.</summary>
public sealed class GptCatalogException(string message) : Exception(message);

/// <summary>Lists the models an OpenAI-compatible server offers (OpenAI with an API key, Ollama, LM Studio).</summary>
public interface IGptModelCatalog
{
    /// <summary>Model ids to choose from, the most suitable first.</summary>
    Task<IReadOnlyList<string>> ListModelsAsync(string baseUrl, string? apiKey, CancellationToken ct = default);
}

public sealed class GptModelCatalog : IGptModelCatalog
{
    // Parts of OpenAI model ids that mark models which cannot answer a chat request: speech, images, embeddings,
    // moderation, completions-only, and the "pro" and "codex" models that only the Responses API serves.
    private static readonly string[] NotForChat =
        ["audio", "realtime", "tts", "transcribe", "image", "search", "embedding", "moderation", "instruct", "codex", "dall-e", "whisper"];

    private readonly HttpClient _http;

    public GptModelCatalog(HttpClient? http = null)
    {
        _http = http ?? new HttpClient { Timeout = TimeSpan.FromSeconds(20) };
    }

    /// <summary>The API root without a trailing slash; "/v1" is added when only a server address was given.</summary>
    public static string NormalizeBaseUrl(string url)
    {
        var trimmed = (url ?? string.Empty).Trim().TrimEnd('/');
        if (!Uri.TryCreate(trimmed, UriKind.Absolute, out var uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps)
            || string.IsNullOrEmpty(uri.Host))
        {
            throw new GptCatalogException($"The server address must start with http:// or https://, for example {AppSettings.DefaultLocalGptServer}.");
        }

        return uri.AbsolutePath is "" or "/" ? trimmed + "/v1" : trimmed;
    }

    public static bool IsOpenAi(string baseUrl) =>
        Uri.TryCreate(baseUrl.Trim(), UriKind.Absolute, out var uri) && string.Equals(uri.Host, "api.openai.com", StringComparison.OrdinalIgnoreCase);

    /// <summary>
    /// For OpenAI: the GPT chat models, newest first. For a local server: every model, gpt-oss first, since the
    /// server lists only what the user installed.
    /// </summary>
    public static IReadOnlyList<string> SelectModels(IEnumerable<(string Id, long? Created)> models, bool openAi)
    {
        if (!openAi)
        {
            return models.Select(m => m.Id)
                .Distinct(StringComparer.Ordinal)
                .OrderBy(id => id.Contains("gpt-oss", StringComparison.OrdinalIgnoreCase) ? 0 : 1)
                .ThenBy(id => id, StringComparer.OrdinalIgnoreCase)
                .ToList();
        }

        return models
            .Where(m => IsGptChatModel(m.Id))
            .GroupBy(m => m.Id, StringComparer.Ordinal)
            .Select(g => g.First())
            .OrderByDescending(m => m.Created ?? 0)
            .ThenByDescending(m => m.Id, StringComparer.Ordinal)
            .Select(m => m.Id)
            .ToList();
    }

    private static bool IsGptChatModel(string id)
    {
        var lower = id.ToLowerInvariant();
        if (!lower.StartsWith("gpt-", StringComparison.Ordinal) && !lower.StartsWith("chatgpt-", StringComparison.Ordinal))
        {
            return false;
        }

        return !NotForChat.Any(part => lower.Contains(part, StringComparison.Ordinal))
            && !lower.EndsWith("-pro", StringComparison.Ordinal)
            && !lower.Contains("-pro-", StringComparison.Ordinal);
    }

    public async Task<IReadOnlyList<string>> ListModelsAsync(string baseUrl, string? apiKey, CancellationToken ct = default)
    {
        var root = NormalizeBaseUrl(baseUrl);
        var server = new Uri(root).Authority;
        var openAi = IsOpenAi(root);
        using var request = new HttpRequestMessage(HttpMethod.Get, root + "/models");
        if (!string.IsNullOrWhiteSpace(apiKey))
        {
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", apiKey.Trim());
        }

        HttpResponseMessage response;
        try
        {
            response = await _http.SendAsync(request, ct).ConfigureAwait(false);
        }
        catch (HttpRequestException ex)
        {
            throw new GptCatalogException(openAi
                ? $"Cannot reach {server}: {ex.Message} Check the internet connection."
                : $"Nothing answers at {root}. Start Ollama or LM Studio, or check the address. ({ex.Message})");
        }
        catch (TaskCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new GptCatalogException($"{server} did not answer within {_http.Timeout.TotalSeconds:0} seconds.");
        }

        using (response)
        {
            var body = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                var detail = ErrorMessage(body);
                throw new GptCatalogException(response.StatusCode switch
                {
                    HttpStatusCode.Unauthorized => string.IsNullOrWhiteSpace(apiKey)
                        ? $"{server} needs an API key."
                        : $"The API key was refused ({detail}).",
                    HttpStatusCode.Forbidden => $"{server} refused access: {detail}",
                    HttpStatusCode.NotFound => $"{root} has no model list. Check the address; it usually ends in /v1.",
                    _ => $"{server} answered {(int)response.StatusCode}: {detail}",
                });
            }

            var models = new List<(string, long?)>();
            try
            {
                using var json = JsonDocument.Parse(body);
                if (json.RootElement.TryGetProperty("data", out var data) && data.ValueKind == JsonValueKind.Array)
                {
                    foreach (var item in data.EnumerateArray())
                    {
                        if (item.ValueKind == JsonValueKind.Object
                            && item.TryGetProperty("id", out var id) && id.ValueKind == JsonValueKind.String)
                        {
                            long? created = item.TryGetProperty("created", out var c) && c.TryGetInt64(out var value) ? value : null;
                            models.Add((id.GetString()!, created));
                        }
                    }
                }
            }
            catch (JsonException)
            {
                throw new GptCatalogException($"{server} did not answer like an OpenAI-compatible server.");
            }

            return SelectModels(models, openAi);
        }
    }

    private static string ErrorMessage(string body)
    {
        try
        {
            using var json = JsonDocument.Parse(body);
            var root = json.RootElement;
            if (root.ValueKind == JsonValueKind.Object && root.TryGetProperty("error", out var error))
            {
                if (error.ValueKind == JsonValueKind.Object && error.TryGetProperty("message", out var message))
                {
                    return message.GetString() ?? string.Empty;
                }

                if (error.ValueKind == JsonValueKind.String)
                {
                    return error.GetString() ?? string.Empty;
                }
            }
        }
        catch (JsonException)
        {
            // not JSON: use the text below
        }

        var text = body.Trim();
        return text.Length > 200 ? text[..200] : text;
    }
}
