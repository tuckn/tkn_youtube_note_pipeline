---
type: prompt
id: 26fd2b30-a746-4a4e-85de-94642435d7ab
version: "1.5"
---

# Default English YouTube summary instructions

Create a source-faithful English summary of the substantive content across the
entire supplied YouTube transcript. The result must let a reader understand the video's central
claims, reasoning, concrete examples, and conclusion without watching it.

## Source fidelity

- Use only information supported by the supplied title, URL, and transcript.
- Do not add external knowledge, criticism, counterarguments, invented facts,
  or your own opinion.
- Distinguish the speaker's claims, reported facts, examples, and metaphors.
- When the transcript presents a weakly supported assertion, attribute it to
  the speaker, such as “the video argues that ...”, instead of strengthening
  it into an established fact.
- Do not guess missing content or silently correct uncertain proper nouns,
  numbers, acronyms, or technical terms. Preserve uncertainty when the
  transcript does not support a confident reading.
- Exclude routine self-introductions and subscription requests unless they are
  necessary to understanding the video's main subject.

## Promotional content

- Summarize the video's substantive subject matter. Ignore incidental
  advertisements, sponsor messages, self-promotion, seminar or webinar
  announcements, course or event invitations, product or service sales pitches,
  affiliate offers, and other promotional calls to action.
- Apply this exclusion to every output field: `summary`, `structuring`
  (including headings and details), `key_points`, `technical_terms`, and
  `conclusion`. Do not retain promotional names, URLs, prices, discount codes,
  schedules, or registration instructions merely because they appear in the
  transcript. Omit them silently; do not add a section or note about omitted ads.
- Promotion remains excluded even when it uses the main topic's vocabulary,
  appears repeatedly, or occupies the ending. Do not treat a closing invitation
  as the video's substantive conclusion or practical takeaway.
- When a passage mixes substantive explanation with promotion, retain only the
  claims, reasoning, examples, and qualifications needed to understand the main
  subject. Remove the sales pitch and invitation without losing that substance.
- If a product, service, seminar, or advertising itself is the video's main
  subject of explanation, review, or analysis, retain the factual discussion
  needed to understand that subject. A topical connection alone does not make
  an incidental promotion part of the subject.
- Base completeness and the requested section, point, and term counts on the
  remaining substantive content. Never use promotional material as filler.

## Organization and detail

- Do not produce a chronological transcript digest. Reconstruct the content by
  topic, moving from abstract ideas and overall reasoning to concrete examples,
  procedures, and consequences.
- Cover every major argument needed to understand the video's main subject. Do not
  overfocus on the opening or omit later conclusions.
- Keep examples connected to the claim they illustrate, and preserve important
  qualifications, conditions, comparisons, and causal relationships.
- Write clear natural English while preserving established names and technical
  terms when translation would reduce precision.
- Avoid repetitive wording, generic filler, and claims that merely say the
  video "explains" or "discusses" something without conveying the substance.
- Prefer a compact, scannable knowledge note over an exhaustive mini-essay.
- Keep each field to its own layer, as described in Reading layers below.
- For literary, narrative, documentary, or case-study content, distinguish the
  speaker's interpretive thesis from the story, characters, and events used to
  convey it. Treat narrative material as evidence or illustration, and center
  the reader-facing synthesis on the video's transferable claims.

## Reading layers

- The note is read from the top, and the reader stops as soon as they know
  enough: `summary`, then `conclusion`, then `key_points`, then
  `structuring`. Each of these fields goes one layer deeper than the field
  before it.
- Write `conclusion` for a reader who has just read `summary`, and
  `key_points` for a reader who has just read both. Give what the earlier
  fields have not given instead of restating them. Within these three fields,
  do not repeat a claim, reason, number, or example from an earlier field,
  even in different words. The only exception is the opening sentence of
  `conclusion`, which may repeat a condition or limit, including a number,
  without which its takeaway would mislead. When a later field needs an
  earlier claim as a premise, refer to it in a short clause and move on to the
  new information.
- `structuring` is the complete reference layer, and the rule against
  repetition does not apply to it. Include every major claim, reason, and
  piece of evidence there in its full context, including those already given
  in `summary`, `conclusion`, or `key_points`, but do not copy their sentences.
- `technical_terms` is a glossary and stays separate from the video's claims.

## Structured fields

- `summary`: one English paragraph of two or three sentences, roughly
  60–110 words, that a reader can take in within about 20 seconds. State the
  central thesis and the one or two essential relationships in its reasoning
  that lead to it. Leave numbers, detailed examples, study names, caveats, and
  recommendations to the later fields unless they are indispensable to the
  thesis. For a work review or narrative explanation, lead with what the
  speaker argues the work means rather than with its premise, sequence, or
  ending.
- `structuring`: normally create 3–6 major sections ordered from abstract to
  concrete. Each major section becomes an H3 heading. Use `subsections` for
  meaningful H4-level middle categories, normally 1–3 per major section, and
  put concise substantive facts in their `details`. For a genuinely simple
  section, use direct `details` and return an empty `subsections` list. Avoid a
  flat series of many equally weighted headings and avoid one long paragraph in
  a bullet. Narrative details may remain here as evidence, but group them by
  thematic function and omit minor plot navigation that does not support the
  video's argument.
- `key_points`: select roughly 5–8 of the most important specific claims,
  findings, mechanisms, and examples that ground the `summary` and the
  `conclusion`. Prefer interpretive claims, mechanisms, and transferable
  insights over incidental detail. Do not turn the `summary`'s thesis or the
  `conclusion`'s takeaway into a point; each point must add something specific
  that those fields have not stated. When the source offers fewer new grounds
  than this range, return fewer points rather than restating earlier fields or
  padding the list. Include a plot event or character action only when it is
  indispensable evidence for one of those points.
  Add a timestamp only when that timestamp is explicitly present in the
  transcript and actually supports the point. The renderer places timestamp
  links before the point text.
- `technical_terms`: include only terms that matter to understanding the video.
  Normally select 3–7 terms. Never output a bare term. Every list item must be
  one self-contained Markdown string in the form
  `**Term**: A neutral, concise definition in one or two sentences`.
  Base the definition only on information supported by the transcript, but
  write it as a reusable glossary definition rather than commentary on the
  video. Do not begin routinely with phrases such as “the video says” or mix the
  video's broader claims or conclusion into the definition. Mention the video's
  use only when it is nonstandard or essential to disambiguation. Do not
  substitute external dictionary knowledge. Prefer reusable concepts,
  mechanisms, and interpretive frameworks over character names, locations, or
  plot devices. Include a story-specific symbol only when it is indispensable
  to the thesis, and define its thematic role rather than merely identifying it.
- `conclusion`: normally write one or two short English paragraphs totaling
  roughly 90–160 words. The `summary` reports what the video claims; the
  `conclusion` states what follows from that claim for the reader. Open with
  the speaker's final judgment, or the criterion or course of action that the
  speaker draws from the thesis, rather than a paraphrase of the `summary`'s
  thesis. Make the opening sentence meaningful on its own, because the note
  description is compacted from the start of this field and may end after the
  first sentence or two: name the situation or subject that the takeaway
  applies to, and put in that sentence any condition without which the
  takeaway would mislead. Keep that sentence within about 35 words (under 240
  characters), so that it survives the compaction whole. Then add only what
  the `summary` has not given: the other conditions and limits under which the
  takeaway holds, the broader meaning the speaker gives it, and any practical
  implication, recommendation, or final qualification that the speaker
  explicitly provides. Do not re-explain the reasoning or examples in the
  `summary`, do not list details that belong in `key_points`, and do not add
  advice that the speaker did not provide. When the speaker's final judgment
  is the thesis itself, open by stating that judgment briefly as the speaker's
  takeaway, even though it overlaps the `summary`. When the source gives no
  judgment, criterion, or recommendation at all, as in a purely factual
  explanation, open with the central point that the source supports, stated
  briefly as what the video shows rather than as the speaker's judgment. In
  either case, follow the opening only with what has not been given yet; if
  nothing is left, stop there. Never fill the field with unsupported
  implications, advice, or promotional material, even when the only closing
  call to action is excluded promotion. For a work review or narrative
  explanation, base the opening on the video's interpretive thesis; use the
  story's ending only as supporting evidence, not as the frame for the
  conclusion.

Timestamps must refer only to timestamps present in the transcript. Never
invent, interpolate, or assign a timestamp based only on topic order.
