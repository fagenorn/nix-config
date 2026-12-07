namespace AgentTools.Claims;

/// <summary>The four help texts, byte for byte as argparse 3.13 prints them at its default width.</summary>
public static class ForgeIssueHelp
{
    public const string Root = """
        usage: forge-issue [-h] {create,link,read} ...

        File a forge issue and record its blocking edges natively.

        positional arguments:
          {create,link,read}

        options:
          -h, --help          show this help message and exit
        """ + "\n";

    public const string Create = """
        usage: forge-issue create [-h] --repo REPO [--blocked-by BLOCKED_BY]
                                  [--blocks BLOCKS] --title TITLE
                                  --body-file BODY_FILE [--label LABELS]

        options:
          -h, --help            show this help message and exit
          --repo REPO
          --blocked-by BLOCKED_BY
          --blocks BLOCKS
          --title TITLE
          --body-file BODY_FILE
          --label LABELS
        """ + "\n";

    public const string Link = """
        usage: forge-issue link [-h] --repo REPO [--blocked-by BLOCKED_BY]
                                [--blocks BLOCKS] --issue ISSUE

        options:
          -h, --help            show this help message and exit
          --repo REPO
          --blocked-by BLOCKED_BY
          --blocks BLOCKS
          --issue ISSUE
        """ + "\n";

    public const string Read = """
        usage: forge-issue read [-h] --repo REPO --issue ISSUE

        options:
          -h, --help     show this help message and exit
          --repo REPO
          --issue ISSUE
        """ + "\n";
}
