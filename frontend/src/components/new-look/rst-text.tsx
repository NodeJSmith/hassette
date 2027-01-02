import { parseRstInline } from "@/utils/rst-inline";

/** A description from a docstring, with its names from code set as code. */
export function RstText({ text }: { text: string }) {
  return parseRstInline(text).map((segment, index) =>
    segment.kind === "code" ? <code key={index}>{segment.text}</code> : segment.text,
  );
}
