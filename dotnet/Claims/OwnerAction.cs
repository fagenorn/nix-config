using global::System.Globalization;
using global::System.IO;
using global::System.Numerics;
using global::System.Text;
using global::System.Text.Json;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The <c>owner-action</c> verbs of <c>agent_tools.claims.forge_owner_action</c> over <see cref="ForgeMarkers"/> and
/// <see cref="Forge"/>: the decision, conflict and needs-label markers a batch posts for the owner. <c>post</c> reads and
/// validates its files before any gh call; <c>end</c> resolves what is live; <c>status</c> only reads. A <see cref="ForgeError"/> is
/// the caller's to answer (and to retry, for <c>status</c> alone).</summary>
public sealed class OwnerAction(Forge forge)
{
    public async Task<OwnerActionOutcome> RunAsync(OwnerActionRequest request, CancellationToken cancellationToken) => request.Action switch
    {
        "post" => await PostAsync(request, cancellationToken),
        "end" => await EndAsync(request, cancellationToken),
        "status" => await StatusAsync(request, cancellationToken),
        _ => throw new ArgumentException($"unknown owner-action {request.Action}", nameof(request)),
    };

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static IReadOnlyList<KeyValuePair<string, string>> Match(OwnerActionRequest request) =>
        [F("issue", request.Issue.ToString(CultureInfo.InvariantCulture)), F("reason", request.Reason)];

    private static string? Field(Marker marker, string key) =>
        marker.Fields.Where(pair => pair.Key == key).Select(pair => pair.Value).FirstOrDefault();

    private static OwnerActionOutcome Usage(OwnerActionRequest request, string detail) =>
        new(new OwnerActionResult(request.Action, request.Repo, request.Issue, request.Reason, "error", null, request.Holder, "usage", detail), ForgeClaimExit.Usage);

    private static OwnerActionOutcome Posted(OwnerActionRequest request, string verdict, BigInteger? commentId) =>
        new(new OwnerActionResult(request.Action, request.Repo, request.Issue, request.Reason, verdict, commentId, request.Holder), ForgeClaimExit.Ok);

    private static OwnerActionOutcome Read(OwnerActionRequest request, string verdict, BigInteger? commentId, Func<OwnerActionResult, OwnerActionResult> shape) =>
        new(shape(new OwnerActionResult(request.Action, request.Repo, request.Issue, request.Reason, verdict, commentId)), ForgeClaimExit.Ok);

    private async Task LabelAsync(OwnerActionRequest request, CancellationToken cancellationToken)
    {
        await forge.EnsureLabelAsync(request.Repo, OwnerActionPrompt.Label.Key, OwnerActionPrompt.Label.Value, cancellationToken);
        await forge.AddLabelAsync(request.Repo, request.Issue, OwnerActionPrompt.Label.Key, cancellationToken);
    }

    private async Task<OwnerActionOutcome> PostAsync(OwnerActionRequest request, CancellationToken cancellationToken)
    {
        var decision = request.Reason == "decision";
        IReadOnlyList<PromptQuestion> questions = [];
        IReadOnlyList<string> items = [];
        try
        {
            if (decision)
            {
                if (request.ItemsFile is not null || request.QuestionsFile is null)
                {
                    throw new ItemsError("--reason decision takes --questions-file and no --items-file");
                }

                questions = ReadQuestionFile(request.QuestionsFile);
            }
            else
            {
                if (request.QuestionsFile is not null || request.ItemsFile is null)
                {
                    throw new ItemsError($"--reason {request.Reason} takes --items-file and no --questions-file");
                }

                if (request.Clears is not null)
                {
                    throw new ItemsError("--clears belongs to --reason decision");
                }

                items = ReadItems(request.ItemsFile);
            }

            if (request.Clears is not null && !ForgeMarkers.IsValue(request.Clears))
            {
                throw new ItemsError($"--clears {PythonRepr.Of(request.Clears)} is not a label value");
            }
        }
        catch (ItemsError error)
        {
            return Usage(request, error.Message);
        }

        return decision ? await PostDecisionAsync(request, questions, cancellationToken) : await PostItemsAsync(request, items, cancellationToken);
    }

    private async Task<OwnerActionOutcome> PostItemsAsync(OwnerActionRequest request, IReadOnlyList<string> items, CancellationToken cancellationToken)
    {
        var match = Match(request);
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var live = ForgeMarkers.Contest(markers, OwnerActionPrompt.Kind, match);
        string verdict;
        BigInteger? commentId;
        if (live.Count > 0)
        {
            (verdict, commentId) = ("already_posted", live[0].CommentId);
        }
        else
        {
            var written = await ForgeMarkers.WriteAsync(
                forge,
                request.Repo,
                request.Issue,
                OwnerActionPrompt.Kind,
                [.. match, F("holder", request.Holder!)],
                OwnerActionPrompt.Sentences[request.Reason],
                match,
                string.Join("\n", items.Select(item => $"- {item}")),
                cancellationToken: cancellationToken);
            (verdict, commentId) = Settled(written);
        }

        await LabelAsync(request, cancellationToken);
        return Posted(request, verdict, commentId);
    }

    private async Task<OwnerActionOutcome> PostDecisionAsync(OwnerActionRequest request, IReadOnlyList<PromptQuestion> questions, CancellationToken cancellationToken)
    {
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, OwnerActionPrompt.Trusted, cancellationToken);
        var digest = OwnerActionPrompt.OptionsDigest(questions);
        var unanswered = ForgeMarkers.Contest(markers, OwnerActionPrompt.Kind, Match(request)).Where(marker => !OwnerActionPrompt.Answered(marker)).ToList();

        // An unanswered prompt that is not this round's questions (D20) was answered another way, by the session, or can never
        // be answered (no `opts` digest: a legacy prompt): end it rather than re-adopt it, or the new questions never reach the forge.
        foreach (var stale in unanswered.Where(marker => Field(marker, "opts") != digest))
        {
            await ForgeMarkers.EndAsync(forge, request.Repo, request.Issue, stale.CommentId, OwnerActionPrompt.Superseded, cancellationToken: cancellationToken);
        }

        unanswered = [.. unanswered.Where(marker => Field(marker, "opts") == digest)];
        string verdict;
        BigInteger? commentId;
        if (unanswered.Count > 0)
        {
            (verdict, commentId) = ("already_posted", unanswered[0].CommentId);
        }
        else
        {
            var round = OwnerActionPrompt.NextRound(markers.Where(marker => marker.Kind == OwnerActionPrompt.Kind && Field(marker, "reason") == "decision"));
            var match = (List<KeyValuePair<string, string>>)[.. Match(request), F("round", round.ToString(CultureInfo.InvariantCulture))];
            var recs = questions.Select(question => question.Recommended is { Length: > 0 } rec
                ? (question.Options.ToList().IndexOf(rec) + 1).ToString(CultureInfo.InvariantCulture)
                : "0").ToList();
            var fields = (List<KeyValuePair<string, string>>)[.. Match(request), F("holder", request.Holder!), match[^1], F("opts", digest)];
            if (recs.Any(rec => rec != "0"))
            {
                fields.Add(F(OwnerActionPrompt.RecField, string.Join('.', recs)));
            }

            if (!string.IsNullOrEmpty(request.Clears))
            {
                fields.Add(F("clears", request.Clears));
            }

            var written = await ForgeMarkers.WriteAsync(
                forge,
                request.Repo,
                request.Issue,
                OwnerActionPrompt.Kind,
                fields,
                OwnerActionPrompt.Sentences["decision"],
                match,
                OwnerActionPrompt.RenderQuestions(questions),
                OwnerActionPrompt.Trusted,
                cancellationToken: cancellationToken);
            (verdict, commentId) = Settled(written);
        }

        await LabelAsync(request, cancellationToken);
        return Posted(request, verdict, commentId);
    }

    // End: every live marker of the reason is ended as resolved. A decision reads trusted markers only and always removes
    // owner-answered, then owner-action when no other live owner-action remains, nothing live included, so a retry after an
    // interrupted removal repairs both (D21). Any other reason with nothing live mutates nothing.
    private async Task<OwnerActionOutcome> EndAsync(OwnerActionRequest request, CancellationToken cancellationToken)
    {
        var decision = request.Reason == "decision";
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, decision ? OwnerActionPrompt.Trusted : null, cancellationToken);
        var named = ForgeMarkers.Contest(markers, OwnerActionPrompt.Kind, Match(request)).Select(marker => marker.CommentId).ToList();
        foreach (var commentId in named)
        {
            await ForgeMarkers.EndAsync(forge, request.Repo, request.Issue, commentId, OwnerActionPrompt.Resolved, cancellationToken: cancellationToken);
        }

        if (named.Count == 0 && !decision)
        {
            return Read(request, "none", null, result => result with { Ended = [] });
        }

        if (decision)
        {
            await forge.RemoveLabelAsync(request.Repo, request.Issue, OwnerActionPrompt.AnsweredLabel.Key, cancellationToken);
        }

        if (!markers.Any(marker => marker.Kind == OwnerActionPrompt.Kind && !named.Contains(marker.CommentId) && ForgeMarkers.IsLive(marker, markers)))
        {
            await forge.RemoveLabelAsync(request.Repo, request.Issue, OwnerActionPrompt.Label.Key, cancellationToken);

            // A prompt posted after the listing above is live now and was labelled before this removal: a new listing puts the label back.
            var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, decision ? OwnerActionPrompt.Trusted : null, cancellationToken);
            if (again.Any(marker => marker.Kind == OwnerActionPrompt.Kind && !named.Contains(marker.CommentId) && ForgeMarkers.IsLive(marker, again)))
            {
                await LabelAsync(request, cancellationToken);
            }
        }

        return named.Count == 0
            ? Read(request, "none", null, result => result with { Ended = [] })
            : Read(request, "ended", named[0], result => result with { Ended = named });
    }

    // Status only reads. A decision reports the verified questions of every live prompt and, once every live one is answered,
    // what the owner chose; the other reasons report the bullet items of the smallest live marker.
    private async Task<OwnerActionOutcome> StatusAsync(OwnerActionRequest request, CancellationToken cancellationToken)
    {
        var decision = request.Reason == "decision";
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, decision ? OwnerActionPrompt.Trusted : null, cancellationToken);
        var live = ForgeMarkers.Contest(markers, OwnerActionPrompt.Kind, Match(request));
        if (!decision)
        {
            return live.Count == 0
                ? Read(request, "none", null, result => result with { Items = [] })
                : Read(request, "open", live[0].CommentId, result => result with { Items = OwnerActionPrompt.MarkerItems(live[0]) });
        }

        if (live.Count == 0)
        {
            return Read(request, "none", null, result => result with { Questions = [], Decisions = "" });
        }

        var questions = live
            .SelectMany(marker => OwnerActionPrompt.VerifiedQuestions(marker).Select(question => new OwnerActionQuestion(question.Question, question.Options, question.Chosen, marker.CommentId)))
            .ToList();
        var done = live.All(OwnerActionPrompt.Answered);
        return Read(
            request,
            done ? "answered" : "open",
            live[0].CommentId,
            result => result with
            {
                Questions = questions,
                Decisions = done ? OwnerActionPrompt.DecisionsText(questions.Select(question => new PromptQuestion(question.Question, question.Options, null, question.Chosen))) : "",
            });
    }

    private static (string Verdict, BigInteger? CommentId) Settled(WriteResult written) =>
        written.Won ? ("posted", written.OwnId) : ("already_posted", written.Winner?.CommentId);

    private const string QuestionShape = "a question needs exactly a string `question` and an array of string `options`";

    private sealed class ItemsError(string message) : Exception(message);

    private static JsonElement ReadJson(string path, string what)
    {
        string raw;
        try
        {
            var opened = KernelPath.Resolve(path); // the kernel's walk: a `..` after a missing directory is no file beside it
            if (Directory.Exists(opened)) // the walk of Python's Path("") ends in the current directory
            {
                throw new ItemsError($"{what} file {PythonRepr.Of(path)} is unreadable: [Errno 21] Is a directory: {PythonRepr.Of(ForgeIssueArguments.PosixText(path))}");
            }

            var bytes = File.ReadAllBytes(opened);
            if (ForgeIssueArguments.Undecodable(bytes) is { } undecodable)
            {
                throw new ItemsError($"{what} file {PythonRepr.Of(path)} is unreadable: {undecodable}");
            }

            raw = new UTF8Encoding(false, true).GetString(bytes);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            var reason = error switch
            {
                FileNotFoundException or DirectoryNotFoundException => "[Errno 2] No such file or directory",
                NotADirectoryException => "[Errno 20] Not a directory",
                SymbolicLinkLoopException => $"[Errno {(OperatingSystem.IsMacOS() ? 62 : 40)}] Too many levels of symbolic links",
                UnauthorizedAccessException => "[Errno 13] Permission denied",
                _ => "[Errno 5] Input/output error",
            };
            throw new ItemsError($"{what} file {PythonRepr.Of(path)} is unreadable: {reason}: {PythonRepr.Of(ForgeIssueArguments.PosixText(path))}");
        }

        try
        {
            using var document = JsonDocument.Parse(raw);
            return document.RootElement.Clone();
        }
        catch (JsonException)
        {
            throw new ItemsError($"{what} file {PythonRepr.Of(path)} is not JSON");
        }
    }

    private static IReadOnlyList<string> ReadItems(string path)
    {
        var value = ReadJson(path, "items");
        if (value.ValueKind != JsonValueKind.Array || value.EnumerateArray().Any(item => item.ValueKind != JsonValueKind.String))
        {
            throw new ItemsError("items must be a JSON array of strings");
        }

        var count = value.GetArrayLength();
        if (count is < 1 or > OwnerActionPrompt.MaxItems)
        {
            throw new ItemsError($"items must hold 1 to {OwnerActionPrompt.MaxItems} entries, not {count}");
        }

        var items = value.EnumerateArray().Select(item => OwnerActionPrompt.Collapse(JsonText.String(item)!)).ToList();
        return items.All(item => item.Length > 0) ? items : throw new ItemsError("an item is empty");
    }

    private static IReadOnlyList<PromptQuestion> ReadQuestionFile(string path)
    {
        var value = ReadJson(path, "questions");
        if (value.ValueKind != JsonValueKind.Array || value.EnumerateArray().Any(item => item.ValueKind != JsonValueKind.Object))
        {
            throw new ItemsError("questions must be a JSON array of objects");
        }

        var count = value.GetArrayLength();
        if (count is < 1 or > OwnerActionPrompt.MaxItems)
        {
            throw new ItemsError($"questions must hold 1 to {OwnerActionPrompt.MaxItems} entries, not {count}");
        }

        var questions = new List<PromptQuestion>();
        foreach (var element in value.EnumerateArray())
        {
            var raw = new Dictionary<string, JsonElement>(StringComparer.Ordinal); // a repeated key keeps the last, as json.loads
            foreach (var property in element.EnumerateObject())
            {
                string name;
                try
                {
                    name = property.Name;
                }
                catch (InvalidOperationException)
                {
                    // A key with a lone surrogate escape has no .NET string, and no allowed key (ASCII) is one: the unknown-key refusal.
                    throw new ItemsError(QuestionShape);
                }

                raw[name] = property.Value;
            }

            var shaped = raw.Keys.ToHashSet().SetEquals(["question", "options"]) || raw.Keys.ToHashSet().SetEquals(["question", "options", "recommended"]);
            if (!shaped
                || raw["question"].ValueKind != JsonValueKind.String
                || raw["options"].ValueKind != JsonValueKind.Array
                || raw["options"].EnumerateArray().Any(option => option.ValueKind != JsonValueKind.String))
            {
                throw new ItemsError(QuestionShape);
            }

            var optionCount = raw["options"].GetArrayLength();
            if (optionCount is < 1 or > OwnerActionPrompt.MaxOptions)
            {
                throw new ItemsError($"a question needs 1 to {OwnerActionPrompt.MaxOptions} options, not {optionCount}");
            }

            var question = OwnerActionPrompt.Collapse(JsonText.String(raw["question"])!);
            var collapsed = raw["options"].EnumerateArray().Select(option => OwnerActionPrompt.Collapse(JsonText.String(option)!)).ToList();
            if (question.Length == 0 || collapsed.Any(option => option.Length == 0))
            {
                throw new ItemsError("a question or an option is empty");
            }

            if (collapsed.Distinct(StringComparer.Ordinal).Count() != collapsed.Count)
            {
                throw new ItemsError("the options of a question must be distinct");
            }

            string? recommended = null;
            if (raw.TryGetValue("recommended", out var hint))
            {
                if (hint.ValueKind != JsonValueKind.String)
                {
                    throw new ItemsError("a recommended option must be a string");
                }

                recommended = OwnerActionPrompt.Collapse(JsonText.String(hint)!);
                recommended = collapsed.Contains(recommended) ? recommended : null;
            }

            questions.Add(new PromptQuestion(question, collapsed, recommended));
        }

        return questions;
    }
}
