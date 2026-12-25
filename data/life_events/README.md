# Life-event rules

One file per life event. The deadline engine (`backend/app/deadlines/`) reads them and works out
due dates in code; the LLM never calculates a date. Format and day-count rules: ADR-010.

**Every step here is a draft until Madan reviews it.** [HUMAN] [VERIFY]

To review a step:
1. Find the official page for it (allowlisted domains only, see `data/sources.yaml`).
2. Check the title, office and deadline against that page. Fix them if they differ.
3. Put the page in `source_url` and set `verified: true`.

`make rules-review` lists every step that is still unverified. A step with `verified: true`
must have a `source_url`, or loading fails.

Fields of a step:

| Field | Meaning |
|---|---|
| `id` | Unique in the file, `snake_case` |
| `title_en`, `title_ja` | What to do |
| `applies_if` | Optional, e.g. `{visa_category: [work]}` |
| `deadline` | Optional; see below. No deadline means "no fixed date" |
| `office_en`, `office_ja` | Where to do it |
| `note_en`, `note_ja` | Short extra detail |
| `source_url` | Official page the step was checked against |
| `verified` | `true` only after review |

Deadline: `from` (a fact: `last_working_day`, `new_job_start`, `departure_date`,
`return_date`, `residence_card_expiry`) plus one of `plus_days`, `plus_months`, `minus_days`;
optional `not_after` (another fact that caps the date) and `shift: next_business_day`.
