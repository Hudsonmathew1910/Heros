---
name: diagram
description: Draw a diagram: process, timeline, mind map, who does what, or how the data fits together
files: any
---

# Diagram

Draw how things connect. For amounts and comparisons a chart is better: then use the ```json chart format instead.
Give one diagram and no chart beside it.

## Code (tables)
When the diagram needs values from the file (its steps, statuses, categories or counts), get them with code first.
Whoever draws the diagram sees only `result`, so put every name it needs in there. For a diagram of the columns, make
`result` a table with each column's name, type, number of distinct values and 2 example values.

## Pick the type
Use the type the user names. Otherwise:
- steps, decisions, a process: `flowchart TD` (`flowchart LR` for up to 5 short steps)
- dates and events: `timeline`
- a topic with its parts, a document overview: `mindmap`
- messages between people or systems: `sequenceDiagram`
- columns and how they fit together: `mindmap` with the columns in groups (when, where, what, amounts)
- several tables and how they relate: `erDiagram`
- the states something goes through: `stateDiagram-v2`
- tasks with start and end dates: `gantt`

## Answer
1. One sentence: what the diagram shows.
2. The diagram, as a block that starts with ```mermaid and ends with ```:
```mermaid
flowchart TD
  A["Order received"] --> B{"In stock?"}
  B -->|"Yes"| C["Ship (1 day)"]
  B -->|"No"| D["Order from supplier"]
```
3. Two to four bullets with what matters in it. For a PDF, give the pages the steps come from.

## Rules for the block
- At most 20 boxes; group the rest and say what was grouped. Labels of at most 6 words.
- In a flowchart put every label in double quotes, also on arrows. Use simple ids (A, B, step1); never use `end` as an id.
- In a `mindmap` or `timeline` use plain words: no brackets, quotes or colons inside a label.
- No colours, `style`, `classDef`, `click`, links, icons or HTML.
- Only things that are in the file. Show a connection only if the file says it; when you assume one, such as the order of
  the values in a status column, the bullets must say "The order is my assumption; the file does not state it."
