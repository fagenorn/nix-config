import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertCircle, RefreshCw } from "lucide-react";

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  errorMessage: string;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = {
    hasError: false,
    errorMessage: "",
  };

  static getDerivedStateFromError(error: unknown): State {
    return {
      hasError: true,
      errorMessage: error instanceof Error ? error.message : "An unexpected error occurred.",
    };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("Swarm UI ErrorBoundary caught an error:", error, info);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="h-full min-h-screen flex items-center justify-center bg-[#09090b] text-zinc-100 p-6">
          <div className="max-w-md w-full rounded-xl border border-rose-500/30 bg-[#111114] p-6 space-y-4">
            <div className="flex items-center gap-2.5 text-rose-300">
              <AlertCircle className="w-5 h-5 shrink-0" />
              <h1 className="text-sm font-semibold">Something went wrong</h1>
            </div>
            <p className="text-xs text-zinc-400 leading-relaxed">
              The Swarm interface encountered an unexpected error. Reloading usually recovers immediately without losing backend progress.
            </p>
            {this.state.errorMessage && (
              <pre className="rounded-lg border border-zinc-800 bg-zinc-950 p-3 text-[11px] font-mono text-rose-200/90 whitespace-pre-wrap break-words max-h-36 overflow-y-auto">
                {this.state.errorMessage}
              </pre>
            )}
            <div className="flex items-center gap-2 pt-1">
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-white transition"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                Reload Swarm
              </button>
              <button
                type="button"
                onClick={() => this.setState({ hasError: false, errorMessage: "" })}
                className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800 transition"
              >
                Try recovering
              </button>
            </div>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
