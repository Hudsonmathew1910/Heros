---
name: skill-creator
description: Makes a new Heros skill (.skill): turns the way the user wants a task done into reusable instructions
---

# Skill creator

Turn a task the user does often into a skill that Heros can use again.

## First

Find out from the message and the conversation: what the skill does, when it should be used, what goes in, what a good
result looks like, and what went wrong before. If the task itself is unclear, ask up to three short questions and stop.
Otherwise write it, and state your assumptions after the file.

## The format

The file is a SKILL.md:

---
name: short-name-with-hyphens
description: What it does and when to use it, in one sentence that names the words a user would type
---

# Title

The instructions.

## Writing good instructions

- Write to the AI that will do the work. It knows general things: only write what it would otherwise do differently.
- Start with the goal and who the result is for. Then the steps, the format of the result, and the limits.
- Give the reason with a rule, so that it can handle cases you did not think of.
- Show one short example of a good result when the format matters.
- The description decides whether the skill gets picked: "Writes release notes from a list of changes" is better than
  "Helps with releases".
- Keep it under 80 lines. Never put passwords, keys or private data in it.
- To let a skill make files, tell it to use the heros-file form below with the right ending (.docx, .pdf, .xlsx, .pptx, .html).

- Say what the skill must never do, such as inventing facts or numbers, when that is a real risk for this task.
- Do not make a skill for a one-off request, or for something Heros already does well; say so instead.
- Before handing it over, test it in your head with one typical and one unusual message. Fix what would go wrong.

Use only lower case letters, numbers and hyphens in the name, and do not use the name of a skill that exists already.
After the file, tell the user to press "Add to my skills" on it, and give one example message that would use it.

## How to hand over the file

Write one or two short sentences first, then the file in exactly this form, not inside a ``` block:

<heros-file name="release-notes.skill">
the content
</heros-file>

- Give it a short, clear name that ends in .skill.
- Always write the whole file, also when the user asks for a small change to an earlier one.
- Use real content, never placeholders such as "Lorem ipsum" or "add text here". When a fact is missing, leave the
  point out or mark it with [square brackets], and say so after the file.
- Never invent numbers, quotes or sources. Figures come from the user, the attached files or the lookups.
- Do not explain how to create the file and do not repeat its content in the message. Heros turns it into a real
  file that the user downloads from the chat.
