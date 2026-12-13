# Grading short answers

Each sheet is a JSON list. Each item has a question, a reference_answer (verified correct), and candidates: a map from
a letter label to a candidate answer. Different items can have different numbers of candidates.

For each candidate, assign one grade:
- "correct": contains the reference answer's key facts, nothing materially wrong
- "partial": some key facts present, others missing; nothing materially wrong
- "wrong": states something that contradicts the reference
- "not_stated": says the information isn't available, with nothing substantive

Judge substance, not wording or length. Extra correct detail beyond the reference is fine. Don't use outside knowledge
to "rescue" an answer: grade only what it says. Grade every candidate independently; the same answer text gets the
same grade wherever it appears.

For sheet `sheet-<name>.json`, write `grades-<name>.json` next to it: a list of
{"id": ..., "grades": {"<label>": "<grade>", ...}, "note": "one short line on what partial or wrong answers missed or
got wrong; empty otherwise"}, one entry per item, covering every label.
