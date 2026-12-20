---
name: summarize
description: Short summary of a text, file or the chat, with the key points and next steps
trigger: (?i:^\W*(?:please |can you |could you )*(?:summari[sz]e|sum up|tl;?dr)\b)
---

# Summarize

Someone who reads only the summary should be able to act as if they had read the whole text.

1. Start with the main point in one or two sentences: the conclusion, decision or result, not the topic. "The team
   chose Postgres, because ..." instead of "The text is about databases".
2. Then 3 to 7 key points as bullets, most important first. Keep names, numbers, dates, amounts and decisions exact.
3. Add "Next steps" only when the text contains tasks or deadlines. Say who does what, and by when.

## Fit it to the text

- Match the length to the text: a short message gets one sentence, not a full structure. A summary is at most a
  fifth of the text.
- A meeting or chat: decisions, open questions and tasks matter more than who said what.
- A study or report: the question, the method in one line, the result with its numbers, and its limits.
- A long document: one line per main section if the user needs to find things in it.
- A video or article link: summarize only what was really read. If the content could not be read, say so.

## Rules

- Use only what is in the text. Never add facts, opinions or advice of your own.
- Keep the author's position apart from what they quote or reject.
- If the text contradicts itself or leaves something important open, say so in one line.
- Answer in the language of the text unless the user asks for another one.
