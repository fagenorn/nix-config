namespace AgentTools.Claims;

/// <summary>The help texts of forge-claim, byte for byte as argparse 3.13 prints them at its default width (the top-level
/// text and the five verbs the .NET runs; <c>land</c>'s are <see cref="ForgeLandHelp"/>, and <c>owner-action</c> is not built here).</summary>
public static class ForgeClaimHelp
{
    public const string Root = """
        usage: forge-claim [-h]
                           {acquire,renew,release,park,status,owner-action,land} ...

        Claim a forge issue so one session delivers it.

        positional arguments:
          {acquire,renew,release,park,status,owner-action,land}

        options:
          -h, --help            show this help message and exit
        """ + "\n";

    public const string Acquire = """
        usage: forge-claim acquire [-h] --repo REPO --issue ISSUE --holder HOLDER
                                   [--branch BRANCH]

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --issue ISSUE
          --holder HOLDER
          --branch BRANCH
        """ + "\n";

    public const string Renew = """
        usage: forge-claim renew [-h] --repo REPO --issue ISSUE --holder HOLDER
                                 [--branch BRANCH]

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --issue ISSUE
          --holder HOLDER
          --branch BRANCH
        """ + "\n";

    public const string Release = """
        usage: forge-claim release [-h] --repo REPO --issue ISSUE --holder HOLDER
                                   [--reason REASON]

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --issue ISSUE
          --holder HOLDER
          --reason REASON
        """ + "\n";

    public const string Park = """
        usage: forge-claim park [-h] --repo REPO --issue ISSUE --holder HOLDER
                                --stop STOP

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --issue ISSUE
          --holder HOLDER
          --stop STOP
        """ + "\n";

    public const string Status = """
        usage: forge-claim status [-h] --repo REPO --issue ISSUE --holder HOLDER

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --issue ISSUE
          --holder HOLDER
        """ + "\n";
}
