/** A sentence with the names from code in it, wrapped in backticks, set as code. */
export function CodeText({ text }: { text: string }) {
  return <>{text.split("`").map((piece, index) => (index % 2 ? <code key={index}>{piece}</code> : piece))}</>;
}
