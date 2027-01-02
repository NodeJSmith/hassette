import { useEffect, useRef, useState } from "react";

import { Dropdown } from "@/components/new-look/dropdown";
import { FilterRow } from "@/components/new-look/filter-row";
import { Panel } from "@/components/new-look/panel";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { cn } from "@/lib/utils";

import { handleUnauthorized } from "../../api/client";
import type { AppSourceData } from "../../api/endpoints";
import { getAppSource } from "../../api/endpoints";
import { useCopy } from "../../hooks/use-copy";
import { useQueryParams } from "../../hooks/use-query-params";
import { parseSourceLocation } from "../../utils/format";
import type { HandlerLine } from "../../utils/handler-lines";
import { getShikiHighlighter, SHIKI_THEMES } from "../../utils/shiki";
import { ErrorAlert } from "../shared/error-alert";
import { Spinner } from "../shared/spinner";

interface Props {
  appKey: string;
  lines: readonly HandlerLine[];
}

/** A handler or job and the line it's registered on in the file shown. */
export interface Registered {
  method: string;
  name: string;
  line: number;
}

const basename = (path: string) => path.split("/").pop();

/** The handlers and jobs registered in `filename`, at their first line there. Files are matched by name, since the
 *  source and a registration spell the path differently. */
export function registeredIn(lines: readonly HandlerLine[], filename: string): Registered[] {
  return lines
    .flatMap(({ method, name, listeners, jobs }) => {
      const found = [...listeners, ...jobs]
        .map((entry) => parseSourceLocation(entry.source_location))
        .filter((source) => source.line !== null && basename(source.filename) === basename(filename))
        .map((source) => source.line as number);
      return found.length > 0 ? [{ method, name, line: Math.min(...found) }] : [];
    })
    .sort((a, b) => a.line - b.line);
}

const SHIKI_LINE_RE = /<span class="line">/g;

function injectLineNumbers(html: string, lineCount: number): string {
  if (!SHIKI_LINE_RE.test(html)) return html;
  SHIKI_LINE_RE.lastIndex = 0;

  let lineNum = 0;
  return html.replace(SHIKI_LINE_RE, (match) => {
    lineNum++;
    // Shiki emits one extra, empty line span when the source ends in a newline. Leaving any
    // span past lineCount un-numbered keeps the gutter from numbering a line the file doesn't have.
    if (lineNum > lineCount) return match;
    return `<span class="line" data-line="${lineNum}" data-testid="code-line-${lineNum}"><span class="line-num">${lineNum}</span>`;
  });
}

export function CodeTab({ appKey, lines }: Props) {
  const qp = useQueryParams();
  const lineParam = qp.get("line");
  const focusLine = lineParam ? parseInt(lineParam, 10) : undefined;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [source, setSource] = useState<AppSourceData | null>(null);
  const [highlightedHtml, setHighlightedHtml] = useState<string | null>(null);
  const { copied, copy } = useCopy(source?.filename ?? "");
  const codeRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setSource(null);
    setHighlightedHtml(null);

    async function load() {
      try {
        const data = await getAppSource(appKey, controller.signal);
        if (controller.signal.aborted) return;
        setSource(data);

        const hl = await getShikiHighlighter("python");
        if (controller.signal.aborted) return;

        const rawHtml = hl.codeToHtml(data.content, {
          lang: "python",
          themes: SHIKI_THEMES,
          defaultColor: false,
        });
        if (controller.signal.aborted) return;
        setHighlightedHtml(rawHtml);
      } catch (err) {
        if (controller.signal.aborted || handleUnauthorized(err)) return;
        const msg = err instanceof Error ? err.message : String(err);
        if (msg.includes("404") || msg.toLowerCase().includes("not found")) {
          setError("Source file not found at expected path");
        } else {
          setError(msg);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }

    void load();
    return () => {
      controller.abort();
    };
  }, [appKey]);

  useEffect(() => {
    if (!focusLine || loading || !highlightedHtml) return;
    const prev = document.querySelector(".line--focus");
    prev?.classList.remove("line--focus");
    const el = document.querySelector(`[data-testid="code-line-${focusLine}"]`);
    if (el) {
      // Not `scrollIntoView`, which scrolls the page along with the code.
      const box = codeRef.current;
      if (box) {
        const above = el.getBoundingClientRect().top - box.getBoundingClientRect().top;
        box.scrollTo({ top: box.scrollTop + above - box.clientHeight / 2, behavior: "smooth" });
      }
      el.classList.add("line--focus");
    }
  }, [focusLine, loading, highlightedHtml]);

  if (loading) {
    return <Spinner />;
  }

  if (error) {
    return (
      <div className="mt-4">
        <ErrorAlert data-testid="code-tab-error">{error}</ErrorAlert>
      </div>
    );
  }

  if (!source || !highlightedHtml) return null;

  const sourceLines = source.content.replace(/\r\n/g, "\n").split("\n");
  const lineCount = sourceLines[sourceLines.length - 1] === "" ? sourceLines.length - 1 : sourceLines.length;
  const processedHtml = injectLineNumbers(highlightedHtml, lineCount);
  const registered = registeredIn(lines, source.filename);
  const picked = registered.find((entry) => entry.line === focusLine)?.method ?? "";

  return (
    <div className="mt-[18px]">
      {registered.length > 0 && (
        <FilterRow>
          <Dropdown
            label={picked ? "Handler" : "Go to a handler"}
            options={registered.map((entry) => ({ value: entry.method, text: `${entry.name}, line ${entry.line}` }))}
            value={picked}
            defaultValue=""
            onChange={(method) => {
              const entry = registered.find((other) => other.method === method);
              if (entry) qp.set({ line: String(entry.line) });
            }}
            testId="code-handler"
          />
        </FilterRow>
      )}
      <Panel testId="code-tab-content">
        <div
          className="flex flex-wrap items-center justify-between gap-x-[18px] gap-y-1 border-b border-[var(--look-line)] px-2 py-1.5"
          data-testid="code-tab-header"
        >
          <code>{source.filename}</code>
          <button
            type="button"
            className={cn(TEXT_LINK_CLASS, "min-h-9 max-mobile:min-h-11")}
            data-testid="copy-path-btn"
            onClick={() => void copy()}
          >
            {copied ? "Copied" : "Copy path"}
          </button>
        </div>
        <div
          ref={codeRef}
          tabIndex={0}
          aria-label={source.filename}
          className={cn(
            "-mx-3 max-h-[calc(100vh-280px)] overflow-auto [-webkit-overflow-scrolling:touch] max-mobile:-mx-1.5",
            "[&_.shiki]:m-0 [&_.shiki]:rounded-none [&_.shiki]:!bg-transparent [&_.shiki]:px-0 [&_.shiki]:py-2.5",
            "[&_.shiki]:font-mono [&_.shiki]:text-sm [&_.shiki]:leading-[1.65] max-mobile:[&_.shiki]:text-[13px]",
            "[&_.shiki_code]:block [&_.shiki_code]:bg-transparent [&_.shiki_code]:p-0 [&_.shiki_code]:text-[length:inherit]",
            "[&_.shiki_span:not(.line):not(.line-num)]:text-[var(--shiki-light,var(--ink-1))]",
            "dark:[&_.shiki_span:not(.line):not(.line-num)]:text-[var(--shiki-dark,var(--ink-1))]",
            // Lines and the gutter stay inline-level: a flex/grid line turns each token span into its own
            // box, and the browser then puts a line break between tokens when serializing a copied selection.
            "[&_.line]:inline-block [&_.line]:min-w-full [&_.line]:pr-5",
            "[&_.line--focus]:bg-[var(--look-accent-bg)] [&_.line--focus]:shadow-[inset_3px_0_var(--look-accent)]",
            "[&_.line-num]:mr-[18px] [&_.line-num]:inline-block [&_.line-num]:w-[52px] [&_.line-num]:select-none",
            "[&_.line-num]:text-right [&_.line-num]:text-[var(--look-ink-dim)]",
            "max-mobile:[&_.line-num]:mr-3 max-mobile:[&_.line-num]:w-[34px]",
          )}
          // Shiki-generated HTML from our own source fetch, not user input — safe to inject.
          dangerouslySetInnerHTML={{ __html: processedHtml }}
        />
      </Panel>
    </div>
  );
}
