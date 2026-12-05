namespace AgentTools.Claims;

/// <summary>The help texts of <c>owner-actions</c>, byte for byte as argparse 3.13 prints them at 80 columns. A usage
/// error prints the first paragraph of the help of the parser that refused.</summary>
public static class OwnerActionsHelp
{
    public const string Root = """
        usage: owner-actions [-h] {refresh,statusline} ...

        positional arguments:
          {refresh,statusline}
            refresh             refresh the cached owner-action counts
            statusline          print the cwd repository's owner actions from the
                                cache

        options:
          -h, --help            show this help message and exit
        """ + "\n";

    public const string Refresh = """
        usage: owner-actions refresh [-h] [--repo REPO]

        options:
          -h, --help   show this help message and exit
          --repo REPO  one owner/name slug; default is the fleet
        """ + "\n";

    public const string Statusline = """
        usage: owner-actions statusline [-h]

        options:
          -h, --help  show this help message and exit
        """ + "\n";

    /// <summary>The usage paragraph of <paramref name="help"/>, with its newline.</summary>
    public static string Usage(string help) => help[..help.IndexOf("\n\n", StringComparison.Ordinal)] + "\n";
}
