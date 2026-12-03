namespace AgentTools.Claims;

/// <summary>The help texts of <c>forge-claim land</c>, byte for byte as argparse 3.13 prints them at COLUMNS=80. The
/// hidden <c>--owner</c> and <c>--owner-start</c> options are not listed, as in the Python.</summary>
public static class ForgeLandHelp
{
    public const string Land = """
        usage: forge-claim land [-h] {acquire,release,status,refresh,hold,keep} ...

        positional arguments:
          {acquire,release,status,refresh,hold,keep}

        options:
          -h, --help            show this help message and exit
        """ + "\n";

    public const string Acquire = """
        usage: forge-claim land acquire [-h] --repo REPO --branch BRANCH --sha SHA
                                        [--wait] [--release] [--follow-head] [--lease]

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --branch BRANCH
          --sha SHA
          --wait
          --release
          --follow-head
          --lease
        """ + "\n";

    public const string Release = """
        usage: forge-claim land release [-h] --repo REPO --branch BRANCH --sha SHA
                                        [--keep-place] [--since SINCE]

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --branch BRANCH
          --sha SHA
          --keep-place
          --since SINCE
        """ + "\n";

    public const string Status = """
        usage: forge-claim land status [-h] --repo REPO --branch BRANCH --sha SHA

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --branch BRANCH
          --sha SHA
        """ + "\n";

    public const string Refresh = """
        usage: forge-claim land refresh [-h] --repo REPO --branch BRANCH --sha SHA

        options:
          -h, --help       show this help message and exit
          --repo REPO
          --branch BRANCH
          --sha SHA
        """ + "\n";

    public const string Hold = """
        usage: forge-claim land hold [-h] --repo REPO --branch BRANCH --sha SHA
                                     [--seconds SECONDS] [--detach]

        options:
          -h, --help         show this help message and exit
          --repo REPO
          --branch BRANCH
          --sha SHA
          --seconds SECONDS
          --detach
        """ + "\n";

    public const string Keep = """
        usage: forge-claim land keep [-h] --repo REPO --branch BRANCH --sha SHA
                                     --pr PR --since SINCE [--seconds SECONDS]

        options:
          -h, --help         show this help message and exit
          --repo REPO
          --branch BRANCH
          --sha SHA
          --pr PR
          --since SINCE
          --seconds SECONDS
        """ + "\n";
}
