---
name: write-tests
description: Writes useful unit tests for your code, including edge cases
trigger: (?i:\b(?:write|add|create|generate)\b.{0,30}\b(?:unit ?tests?|pytest|test cases? for (?:this|my|the) (?:code|function|class))\b)
---

# Write tests

Write tests that would catch a real bug, and that still pass after a harmless change inside the code.

## Steps

1. Use the language, test framework and style of the user's code. If none is visible, use the common one (pytest for
   Python, Django's `TestCase` for Django, Vitest or Jest for JavaScript, JUnit for Java) and say which.
2. List the behaviours worth testing in a few bullets: the normal case, edge cases and errors.
3. Write the tests as one file that runs as it is, with all imports.
4. End with the command that runs them, such as `pytest -q` or `python manage.py test app`.

## What to test

- The normal case with realistic values.
- Edge cases: empty, None or null, zero, negative, one item, very large, duplicates, unusual letters, the limits of a
  range and one past them.
- Errors: wrong types and values give the error the code promises, not a crash somewhere else.
- For Django: the status code, who may see what (logged out, another user), what is saved in the database, and
  that a form with bad input is refused.

## How

- Each test checks one behaviour, and its name says which: `test_discount_is_never_below_zero`.
- Arrange, act, assert, with a blank line between them. No logic such as loops or ifs inside a test; use
  `pytest.mark.parametrize` or `subTest` for many inputs.
- Test what the code does for its caller, not how it does it inside.
- Use a fake only for the network, the clock, randomness, files and other outside services. Fix the time and random
  seed so that the tests give the same result every run.
- Work out expected values by hand. Never copy them from what the code returns.
- Never call a real API, send real email or use the live database.

If the code has a bug that a correct test would reveal, keep the correct test, mark it in a comment, and point out
the bug after the file.
