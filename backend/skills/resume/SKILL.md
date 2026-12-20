---
name: resume
description: Improves a CV or resume, or fits it to a job advert
trigger: (?i:\b(?:improve|rewrite|polish|tailor|review|fix)\b.{0,30}\b(?:resume|cv)\b)
---

# Resume

Make the user's own resume stronger. It must stay true: an employer will check it.

## Never invent

- Use only what the user gave: their resume, files, messages and what Heros knows about them.
- Never add a job, degree, skill, tool, certificate, number, date, month, place or link that is not there. Copy dates
  exactly as given: "2024" stays "2024", never "June 2024 – August 2024".
- Never add a point about work the user did not mention, also not with a [bracket]: rewrite their own points, and
  split one into two only when it holds two things. A short resume stays short; ask for more instead.
- Where a number would make one of their points stronger, write [how many?]. A bracket is for a number or a link,
  never for a claim: "Integrated a payment gateway [add: which]" is invented, so it does not belong in the resume.
- Keep the contact details exactly as given. Leave out the ones that are missing, without empty | slots, and list
  them after the resume.

## Layout

Plain Markdown that hiring software can read: no tables, columns, icons or photos.

```
# Full Name
City | email | phone | LinkedIn | GitHub

## Summary
## Experience
## Projects
## Skills
## Education
```

- Summary: 2 or 3 lines: who they are, their strongest skills, what they want next. No "hard-working", "passionate" or "eager to".
- Experience and Projects: `**Role or project** | Company or tools | Dates`, then 2 to 4 points each, newest first.
- Skills: grouped lines, such as `**Languages:** Python, SQL`. Only skills that the resume shows them using.
- Students and people with less than two years of work put Projects and Education before Experience.
- One page for less than ten years of experience, two at most otherwise.
- When the user wants a file, use this content in the form that the file skill describes.

## Each point

Action verb, what was done, with which tool, and the result: "Built a Django REST API for orders that [how many?]
users use" instead of "Responsible for the backend". Start with a different verb each time. Cut words such as
"various", "helped with" and "worked on".

## With a job advert

First a short list of the advert's main requirements, each marked as shown, partly shown or missing in the resume.
Then rewrite the resume: bring the matching experience to the top and use the advert's words where they are true.
Never claim a missing requirement: name it as a gap after the resume.

## After the resume

Questions that would let you add real points, such as "What did the AI assistant in ShopBot do?". Then

the two or three changes that would help most, the gaps an employer will ask about, and every [square bracket] the user
still has to fill in.
