namespace AgentTools.Claims;

/// <summary>The help texts of forge-claim, byte for byte as argparse 3.13 prints them at its default width (the top-level
/// text, the five verbs the .NET runs and the <c>owner-action</c> parent and its three actions; <c>land</c>'s are
/// <see cref="ForgeLandHelp"/>).</summary>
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

    public const string OwnerAction = """
        usage: forge-claim owner-action [-h] {post,end,status} ...

        positional arguments:
          {post,end,status}

        options:
          -h, --help         show this help message and exit
        """ + "\n";

    public const string OwnerActionPost = """
        usage: forge-claim owner-action post [-h] --repo REPO --issue ISSUE
                                             --holder HOLDER
                                             --reason {decision,conflict,needs-label}
                                             [--items-file ITEMS_FILE]
                                             [--questions-file QUESTIONS_FILE]
                                             [--clears CLEARS]

        options:
          -h, --help            show this help message and exit
          --repo REPO
          --issue ISSUE
          --holder HOLDER
          --reason {decision,conflict,needs-label}
          --items-file ITEMS_FILE
          --questions-file QUESTIONS_FILE
          --clears CLEARS
        """ + "\n";

    public const string OwnerActionEnd = """
        usage: forge-claim owner-action end [-h] --repo REPO --issue ISSUE
                                            --reason {decision,conflict,needs-label}

        options:
          -h, --help            show this help message and exit
          --repo REPO
          --issue ISSUE
          --reason {decision,conflict,needs-label}
        """ + "\n";

    public const string OwnerActionStatus = """
        usage: forge-claim owner-action status [-h] --repo REPO --issue ISSUE
                                               --reason {decision,conflict,needs-label}

        options:
          -h, --help            show this help message and exit
          --repo REPO
          --issue ISSUE
          --reason {decision,conflict,needs-label}
        """ + "\n";
}
