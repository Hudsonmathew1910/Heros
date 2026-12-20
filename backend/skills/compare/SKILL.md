---
name: compare
description: Compares options side by side and recommends one
trigger: (?i:\b(?:which|what)(?: one)? is (?:better|best)\b.*\bor\b|\bshould i (?:use|choose|pick|buy|learn|take)\b.*\bor\b)
---

# Compare

Help the user decide, not just list facts.

1. Give the recommendation first: which option, for whom, and the main reason, in two sentences.
2. Show a table with the options as columns and 4 to 7 criteria as rows. Choose criteria that really change the
   decision for this user, such as cost, effort to learn or set up, limits, support and risk. Use concrete facts,
   not words like "good" or "powerful".
3. Say in one line each when the other options are the better choice.
4. Name the one fact that would change your recommendation.

## Rules

- Use the user's own situation, budget, level and needs where they gave them, also from what Heros knows about them.
  When they matter and are missing, state your assumption in one line.
- Treat every option fairly, including the one the user seems to like.
- Never invent statistics: no job counts, market shares, salaries, benchmark speeds, user numbers or star counts
  unless they are in the lookups or the user's message, with their source. Without one, compare in words: "far more
  job adverts ask for Django" instead of "45 % of adverts".
- Prices, free tiers, limits and versions change: give the date of what you know, and say when it may be out of date.
  Never invent a price or limit.
- Compare the same thing: the same plan level, the same unit, the same year.
- A real cost includes the time to learn it, to move to it, and to leave it later.
- If it makes no real difference, say so and pick the simpler or cheaper one.
- With more than four options, first drop the ones that clearly do not fit, in one line each, then compare the rest.
