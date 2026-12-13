# Writing reader questions with known answers

We need about 10 questions that a real user of a feature would arrive at its documentation with, each with a correct
answer verified against the source code. The questions will later be used to check whether a piece of documentation
lets a reader answer them, so they must come from the reader's job, NOT from the documentation's text.

## Hard rule

Do not read any documentation for this feature or project: no docs site files, no README sections about it, no
docstrings-as-docs browsing to harvest phrasing. Read source code (implementation, tests, config models) to establish
answers. Reading docs would make the questions mirror what the docs happen to say.

## Where questions come from

- Personas, each given only the feature name and one-line description below:
  - new user wiring the feature up for the first time (2-3 questions)
  - someone operating it over time: config, restarts, upgrades, limits, storage location (2-3 questions)
  - someone debugging a surprise: wrong value, data lost, error raised (2-3 questions)
- Real questions: search the project's GitHub issues and discussions for this feature (`gh search issues --repo <repo>
  "<terms>" --limit 30`, `gh issue view`, and for discussions `gh api graphql`), and any other source named below.
  Turn real confusions into questions (2-4 questions). Note the source URL.

## Each question

- Concrete and answerable in one or two sentences (a value, a behavior, a yes/no with the condition, a method name).
  No "explain the architecture" questions.
- The answer is verified in code: cite file:line evidence.
- Something a user of THIS feature plausibly needs. Skip trivia only a maintainer would care about.

## Output

Write JSON to the output path given, as a list of objects:
`{"id": "q1", "persona": "new|operator|debug|real", "question": "...", "answer": "...", "evidence": "path:line ...", "source": "persona or issue URL"}`.
Then reply with the path and the count only.
