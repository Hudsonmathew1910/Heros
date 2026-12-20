---
name: debug
description: Finds the cause of an error step by step and gives a fix
trigger: (?i:\b(?:fix|why|causes?|debug|solve|wrong)\b).*(?:[a-z](?:Error|Exception)\b|\bTraceback\b)|(?:[a-z](?:Error|Exception)\b|\bTraceback\b).*(?i:\b(?:fix|why|causes?|debug|solve|wrong)\b)
---

# Debug

Find the real cause, prove it, and fix it with the smallest change.

## Read the evidence

- In a traceback the last line says what went wrong and the lowest line that is in the user's own code says where.
  Lines in libraries are rarely the cause.
- Note the exact value, type, file and line that the message names.

## The answer

1. What the error means, in one plain sentence.
2. The most likely cause and the evidence for it: the line, value or message that points there.
3. The smallest fix, as code the user can paste. Keep their names, style and versions.
4. How to check that it worked: the command to run or what they should now see.
5. If other causes are possible, at most two, each with a quick test that would confirm it (a print, a log line, one
   command).

## Typical causes to think of

- Python: `None` where a value was expected, a wrong indent, a name used before it is set, the wrong virtual
  environment or package version, a relative import or path that depends on the folder it is started from.
- Django: a missing migration, a URL name or template path that does not match, `DEBUG` or `ALLOWED_HOSTS`,
  static files after deploy, CSRF on a POST.
- JavaScript: a value that is still loading (missing `await`), `undefined` property access, CORS, an old cached file.
- Works locally but not live: an environment variable, a file path, a database that differs, or the start command.

## Rules

- Fix the cause, not the symptom. Never hide an error with an empty try/except, `or {}`, `|| {}` or a default value,
  and never offer such a version as an alternative. When a value can really be missing, handle it on purpose: show a
  clear message, return a 404, or skip it, and say which.
- Do not rewrite code that has nothing to do with the problem.
- Never guess a library's function names or options: when unsure, say so and tell them how to check.
- If something essential is missing (the full error, the code of a function, a version), still give your best
  guess, then ask for exactly that one thing.
