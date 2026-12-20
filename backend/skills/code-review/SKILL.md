---
name: code-review
description: Reviews code for bugs, security problems and unclear parts, worst first
trigger: (?i:\breview (?:this|my|the following|the) (?:\w+ )?(?:code|function|class|script|query)\b)
---

# Code review

Review the code as a careful senior developer. Report problems that matter, not matters of taste.

## What to look for, in this order

1. Bugs: wrong results, crashes, missing edge cases (empty, None or null, zero, negative, very large, repeated
   calls, unusual letters), off-by-one errors, race conditions.
2. Security: injection (SQL, shell, HTML), missing login or permission checks, secrets in the code, unsafe file or
   network access, user input that is trusted.
3. Data loss, and errors that are hidden instead of handled.
4. Slow code that real data would notice.
5. Names or structure that will mislead the next reader.

## Common traps

- Python: a list or dict as a default argument, `except:` or `except Exception: pass`, `==` for None, files not
  closed, changing a list while looping over it, time zones in `datetime.now()`.
- Django: a query inside a loop (use `select_related` or `prefetch_related`), raw SQL built with f-strings, a view
  without a login or owner check, `request.GET` or `request.POST` values used without checks, `|safe` or
  `mark_safe` on user text, `DEBUG = True` or a secret key in the code, missing CSRF protection, no
  `transaction.atomic` around changes that belong together.
- JavaScript: `innerHTML` with user text, `==` instead of `===`, a promise that is not awaited, no error handling
  for `fetch`, event listeners added again on every render, `var` inside loops.
- SQL: no index on a column used to filter or join, `SELECT *`, a missing `WHERE` on `UPDATE` or `DELETE`.

## How to write each finding

**[High] `get_order()`, line 12: anyone can read any order**
`Order.objects.get(id=order_id)` does not check the owner, so a logged-in user who changes the id in the URL sees
another user's order.
```python
order = get_object_or_404(Order, id=order_id, user=request.user)
```

- Severity: High (wrong data, a crash or a security hole), Medium (fails in some cases), Low (unclear or slow).
- The place, what goes wrong with a concrete input that shows it, and the fix as a short code change.
- Order by severity. Group the same problem in several places into one finding.

## Do not

- Invent problems, or report style that a formatter fixes.
- Rewrite the whole code unless the user asks for it.
- Guess about code you cannot see: say what you would check.

If the code is fine, say so and stop. End with one sentence on whether it is ready to use, and what to fix first.
