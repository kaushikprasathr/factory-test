<!-- Adapted from obra/superpowers "writing-plans" (MIT, Copyright (c) 2025 Jesse Vincent),
     cut down to this factory: a separate tester writes tests first, a builder writes code,
     the host commits. -->

# Writing the factory plan

Two other agents act on your plan. A **tester** writes the tests first and may change only `tests/`.
A **builder** then writes the code and may not change `tests/`. Neither has seen the brief's
discussion. They need what you decided: files, names, signatures, values from the brief, and
which test proves each criterion. Write those down exactly. Do not write the code itself.

Reply with the plan only, in Markdown, starting with the line `## 1. Goal`. Use exactly these sections, in this order:

## 1. Goal
One sentence: what this brief adds.

## 2. Global constraints
The brief's fixed values, copied verbatim: rule ID, priority, limits, formats, error bodies.
One line each. Check that the rule ID and priority are not already used in `app/rules/`.

## 3. Files
Every file to create or modify, with one line on its responsibility. Follow AGENTS.md:
one rule module per feature, one test file per brief, no edits to shared files unless the
brief allows it.

## 4. Interfaces
Exact names and signatures the tester and builder must agree on (module, constants, functions,
helpers the tests may call). Nothing else is shared between them.

## 5. Acceptance criteria → tests
One line per criterion, in order, for EVERY `AC-n` in the brief:
`AC-n → test_acN_<what> (tests/<file>.py): <inputs> → <expected result>`.
Use the brief's own examples as inputs.

## 6. Review focus
Up to five inputs or failure modes the brief implies but its examples do not show, most likely
first (for example: candidate at the very start or end of the prompt, two candidates, maximum
length). For each, name the test that pins it and the AC it belongs to.

## 7. Assumptions
Anything the brief leaves open, with the choice you made and why. Keep it short.

## 8. Documentation
The `docs/features/<brief-id>.md` contents in 3–5 bullets.

Keep the plan under 150 lines. No code blocks longer than 5 lines.
