using AgentTools.System;
using Xunit;

namespace AgentTools.Claims.Tests;

public sealed class ForgeIssueArgumentsTests : IDisposable
{
    private const string Slug = "fagenorn/nix-config";
    private const string RootHelp = "usage: forge-issue [-h] {create,link,read} ...\n\nFile a forge issue and record its blocking edges natively.\n\npositional arguments:\n  {create,link,read}\n\noptions:\n  -h, --help          show this help message and exit\n";
    private const string CreateHelp = "usage: forge-issue create [-h] --repo REPO [--blocked-by BLOCKED_BY]\n                          [--blocks BLOCKS] --title TITLE\n                          --body-file BODY_FILE [--label LABELS]\n\noptions:\n  -h, --help            show this help message and exit\n  --repo REPO\n  --blocked-by BLOCKED_BY\n  --blocks BLOCKS\n  --title TITLE\n  --body-file BODY_FILE\n  --label LABELS\n";
    private const string LinkHelp = "usage: forge-issue link [-h] --repo REPO [--blocked-by BLOCKED_BY]\n                        [--blocks BLOCKS] --issue ISSUE\n\noptions:\n  -h, --help            show this help message and exit\n  --repo REPO\n  --blocked-by BLOCKED_BY\n  --blocks BLOCKS\n  --issue ISSUE\n";
    private const string ReadHelp = "usage: forge-issue read [-h] --repo REPO --issue ISSUE\n\noptions:\n  -h, --help     show this help message and exit\n  --repo REPO\n  --issue ISSUE\n";

    private readonly ForgeIssueWorld world = new();

    public static TheoryData<string[], string> Helps() => new()
    {
        { ["-h"], RootHelp },
        { ["--he"], RootHelp },
        { ["create", "-h"], CreateHelp },
        { ["link", "--help"], LinkHelp },
        { ["read", "-h"], ReadHelp },
        { ["read", "--repo", "a/b", "-h"], ReadHelp },
    };

    public static TheoryData<string[], string?, string?, string?> EqualsValues() => new()
    {
        { ["create", "--repo", Slug, "--title=Wire the widget", "--body-file", "{B}"], "Wire the widget", ForgeIssueWorld.Body, null },
        { ["create", "--repo", "a/b", "--tit=Wire the widget", "--body-file", "{B}"], "Wire the widget", ForgeIssueWorld.Body, null },
        { ["create", "--repo", "a/b", "--title", "T", "--body-file={X}"], "T", "hi", null },
        { ["read", "--repo=a b", "--issue", "7"], null, null, "argument --repo: repository 'a b' is not <owner>/<name>" },
    };

    public static TheoryData<string[], string> SpacedTokens() => new()
    {
        { ["read", "--repo", "a/b", "--issue", "7", "-x y"], "unrecognized arguments: -x y" },
        { ["read", "--repo", "a/b", "--issue", "-5 x"], "argument --issue: issue number '-5 x' is outside [1-9][0-9]*" },
    };

    public void Dispose() => world.Dispose();

    private ParsedArguments Parse(params string[] argv)
    {
        var spaced = Path.Combine(world.Folder, "x y");
        File.WriteAllText(spaced, "hi");
        return ForgeIssueArguments.Parse([.. argv.Select(token => token.Replace("{B}", world.BodyFile, StringComparison.Ordinal).Replace("{X}", spaced, StringComparison.Ordinal))]);
    }

    private static string Refusal(ParsedArguments parsed) => Assert.IsType<UsageRefused>(parsed).Message;

    [Theory]
    [MemberData(nameof(Helps))]
    public async Task HelpPrintsTheArgparseTextAndExits0(string[] argv, string text)
    {
        var (exit, written) = await world.RunTextAsync(new InMemoryGh(), argv);

        Assert.Equal(0, exit);
        Assert.Equal(text, written);
    }

    [Fact]
    public void AnAmbiguousPrefixIsAUsageError()
    {
        var parsed = Parse("create", "--repo", "a/b", "--b", "5");

        Assert.Equal("ambiguous option: --b could match --blocked-by, --blocks, --body-file", Refusal(parsed));
    }

    [Fact]
    public void AUniquePrefixAndAnEqualsValueAreAccepted()
    {
        var parsed = Parse("read", "--re=fagenorn/nix-config", "--iss", "701");

        Assert.Equal(new RequestParsed(new ReadRequest(Slug, 701)), parsed);
    }

    [Theory]
    [MemberData(nameof(EqualsValues))]
    public void AnEqualsValueWithASpaceIsAnOptionValue(string[] argv, string? title, string? body, string? refusal)
    {
        var parsed = Parse(argv);

        if (refusal is not null)
        {
            Assert.Equal(refusal, Refusal(parsed));
            return;
        }

        var request = Assert.IsType<CreateRequest>(Assert.IsType<RequestParsed>(parsed).Request);
        Assert.Equal((title, body), (request.Title, request.Body));
    }

    [Theory]
    [MemberData(nameof(SpacedTokens))]
    public void ASpacedTokenThatMatchesNoOptionIsAValue(string[] argv, string message) =>
        Assert.Equal(message, Refusal(Parse(argv)));

    [Theory]
    [InlineData("create --repo a/b --title -x", "argument --title: expected one argument")]
    [InlineData("read --repo=a/b --iss 7 --repo", "argument --repo: expected one argument")]
    public void AValueThatLooksLikeAnOptionIsMissing(string joined, string message) =>
        Assert.Equal(message, Refusal(Parse(joined.Split(' '))));

    [Theory]
    [InlineData("--issue", "-5")]
    [InlineData("--issue=-5", null)]
    public void ANegativeNumberShapeIsAValue(string first, string? second)
    {
        var argv = new[] { "read", "--repo", "a/b", first }.Concat(second is null ? [] : [second]).ToArray();

        Assert.Equal("argument --issue: issue number '-5' is outside [1-9][0-9]*", Refusal(Parse(argv)));
    }

    [Fact]
    public void RootOptionsTakeNoValue()
    {
        var parsed = Parse("--repo", "a/b", "read", "--issue", "1");

        Assert.Equal("argument command: invalid choice: 'a/b' (choose from create, link, read)", Refusal(parsed));
    }

    [Theory]
    [InlineData("x y")]
    [InlineData("--")]
    public void UnrecognizedTokensKeepTheirOrder(string extra)
    {
        var argv = new[] { "read", "--repo", "a/b", "--issue", "8" }.Concat(extra.Split(' ')).ToArray();

        Assert.Equal("unrecognized arguments: " + extra, Refusal(Parse(argv)));
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void AnUnreadableBodyFileIsUsage(bool directory)
    {
        var path = Path.Combine(world.Folder, directory ? "a-directory" : "bad.md");
        if (directory)
        {
            Directory.CreateDirectory(path);
        }
        else
        {
            File.WriteAllBytes(path, [(byte)'a', (byte)'b', 0xFF]);
        }

        var reason = directory
            ? $"[Errno 21] Is a directory: '{path}'"
            : "'utf-8' codec can't decode byte 0xff in position 2: invalid start byte";
        Assert.Equal(
            $"cannot read --body-file {path}: {reason}",
            Refusal(Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path)));
    }

    [Theory]
    [InlineData("missing/../body.md", "[Errno 2] No such file or directory")]
    [InlineData("body.md/../body.md", "[Errno 20] Not a directory")]
    public void ADotDotAfterAComponentThatIsNotADirectoryIsUsageNotTheFileBeside(string tail, string reason)
    {
        var path = $"{world.Folder}/{tail}";

        Assert.Equal(
            $"cannot read --body-file {path}: {reason}: '{path}'",
            Refusal(Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path)));
    }

    [Fact]
    public void AFileUsedAsADirectoryIsNotADirectoryWithoutADotDotToo()
    {
        var path = $"{world.Folder}/body.md/x.md";

        Assert.Equal(
            $"cannot read --body-file {path}: [Errno 20] Not a directory: '{path}'",
            Refusal(Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path)));
    }

    [Theory]
    [InlineData("loop1")]
    [InlineData("loop1/../body.md")]
    public void ASymbolicLinkLoopIsTooManyLevelsOfSymbolicLinks(string tail)
    {
        File.CreateSymbolicLink(Path.Combine(world.Folder, "loop1"), "loop2");
        File.CreateSymbolicLink(Path.Combine(world.Folder, "loop2"), "loop1");
        var path = $"{world.Folder}/{tail}";
        var errno = OperatingSystem.IsMacOS() ? 62 : 40; // ELOOP, as the kernel numbers it

        Assert.Equal(
            $"cannot read --body-file {path}: [Errno {errno}] Too many levels of symbolic links: '{path}'",
            Refusal(Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path)));
    }

    [Theory]
    [InlineData("closed/inner/../x")]
    [InlineData("closed/../body.md")]
    public void AnUnsearchableDirectoryBeforeADotDotIsPermissionDenied(string tail)
    {
        if (OperatingSystem.IsWindows() || Environment.IsPrivilegedProcess)
        {
            return; // a privileged process searches every directory
        }

        var closed = Path.Combine(world.Folder, "closed");
        Directory.CreateDirectory(Path.Combine(closed, "inner"));
        File.SetUnixFileMode(closed, UnixFileMode.None);
        try
        {
            var path = $"{world.Folder}/{tail}";

            Assert.Equal(
                $"cannot read --body-file {path}: [Errno 13] Permission denied: '{path}'",
                Refusal(Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path)));
        }
        finally
        {
            File.SetUnixFileMode(closed, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        }
    }

    [Fact]
    public void ADirectoryWhoseOnlySearchBitsAreOtherClassesIsPermissionDeniedToItsOwner()
    {
        if (OperatingSystem.IsWindows() || Environment.IsPrivilegedProcess)
        {
            return; // a privileged process searches every directory
        }

        var closed = Path.Combine(world.Folder, "gx");
        Directory.CreateDirectory(closed);
        // the kernel applies the owner's bits to the owner: group and other may search, the owner may not
        File.SetUnixFileMode(
            closed,
            UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.GroupExecute | UnixFileMode.OtherExecute);
        try
        {
            var path = $"{world.Folder}/gx/../body.md";

            Assert.Equal(
                $"cannot read --body-file {path}: [Errno 13] Permission denied: '{path}'",
                Refusal(Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path)));
        }
        finally
        {
            File.SetUnixFileMode(closed, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        }
    }

    [Theory]
    [InlineData(0, true)]
    [InlineData(1, false)]
    public void ASymbolicLinkChainIsFollowedUpToTheHostKernelsLimit(int over, bool read)
    {
        var limit = OperatingSystem.IsMacOS() ? 32 : 40; // the kernel's MAXSYMLINKS
        var folder = KernelPath.Resolve(world.Folder); // the kernel counts a link in the folder's own path too
        var previous = "body.md";
        for (var i = 1; i <= limit + over; i++)
        {
            File.CreateSymbolicLink(Path.Combine(folder, $"c{i}"), previous);
            previous = $"c{i}";
        }

        var path = $"{folder}/{previous}";
        var parsed = Parse("create", "--repo", "a/b", "--title", "T", "--body-file", path);

        if (read)
        {
            Assert.Equal(ForgeIssueWorld.Body, Assert.IsType<CreateRequest>(Assert.IsType<RequestParsed>(parsed).Request).Body);
        }
        else
        {
            var errno = OperatingSystem.IsMacOS() ? 62 : 40;
            Assert.Equal(
                $"cannot read --body-file {path}: [Errno {errno}] Too many levels of symbolic links: '{path}'",
                Refusal(parsed));
        }
    }

    [Fact]
    public void ADotDotAfterASymbolicLinkLeavesThroughTheLinksTarget()
    {
        var deep = Directory.CreateDirectory(Path.Combine(world.Folder, "other", "deep")).FullName;
        File.WriteAllText(Path.Combine(world.Folder, "other", "x.md"), "through the link");
        File.WriteAllText(Path.Combine(world.Folder, "x.md"), "beside the link");
        Directory.CreateSymbolicLink(Path.Combine(world.Folder, "link"), deep);

        var parsed = Parse("create", "--repo", "a/b", "--title", "T", "--body-file", $"{world.Folder}/link/../x.md");

        Assert.Equal("through the link", Assert.IsType<CreateRequest>(Assert.IsType<RequestParsed>(parsed).Request).Body);
    }

    [Fact]
    public void ADotDotThatLeavesAnExistingDirectoryReadsTheFileBeyondIt()
    {
        Directory.CreateDirectory(Path.Combine(world.Folder, "sub"));

        var parsed = Parse("create", "--repo", "a/b", "--title", "T", "--body-file", $"{world.Folder}/sub/../body.md");

        Assert.Equal(ForgeIssueWorld.Body, Assert.IsType<CreateRequest>(Assert.IsType<RequestParsed>(parsed).Request).Body);
    }

    [Theory]
    [InlineData("--issue", 4300, true)]
    [InlineData("--issue", 4301, false)]
    [InlineData("--blocked-by", 4301, false)]
    [InlineData("--blocks", 4301, false)]
    public void ANumberOfMoreThan4300DigitsIsUsageAsPythonsIntRefusesIt(string option, int digits, bool accepted)
    {
        var number = new string('1', digits);
        var argv = option == "--issue"
            ? new[] { "read", "--repo", "a/b", option, number }
            : ["link", "--repo", "a/b", "--issue", "7", option, number];

        var parsed = Parse(argv);

        if (accepted)
        {
            Assert.IsType<RequestParsed>(parsed);
        }
        else
        {
            Assert.Equal($"argument {option}: invalid _number value: '{number}'", Refusal(parsed));
        }
    }

    [Fact]
    public void ARepeatedStoreOptionKeepsTheLastValue()
    {
        var parsed = Parse("read", "--repo", "a/b", "--repo", "c/d", "--issue", "7");

        Assert.Equal(new RequestParsed(new ReadRequest("c/d", 7)), parsed);
    }
}
