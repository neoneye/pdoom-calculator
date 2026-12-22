# Database setup (Supabase)

The site uses [Supabase](https://supabase.com/) to store P(doom) submissions.

## 1. Create a Supabase project

1. Go to [supabase.com](https://supabase.com/) and create a free project.
2. Copy the **Project URL** and **anon public** key from **Settings > API**.
3. Paste them into `_data/supabase.yml`:

```yaml
url: "https://YOUR_PROJECT.supabase.co"
anon_key: "YOUR_ANON_KEY"
```

## 2. Create the submissions table

Open the **SQL Editor** in the Supabase dashboard and run:

```sql
CREATE TABLE submissions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  submitted_at timestamptz NOT NULL DEFAULT now(),
  factors jsonb,
  summary jsonb,
  quiz_flow_id text,
  quiz_answers jsonb,
  gate_score int,
  gate_recommended_level text,
  expert_verified boolean,
  gate_answers jsonb,
  visitor_key text,
  submit_count int,
  signed_payload text,
  signature text,
  page_version text,
  calibration jsonb,
  interaction jsonb,
  origin jsonb
);
```

### Migrating an existing table

The expert gate columns were added on 19 Aug 2026. Existing projects need:

```sql
ALTER TABLE submissions
  ADD COLUMN IF NOT EXISTS gate_score int,
  ADD COLUMN IF NOT EXISTS gate_recommended_level text,
  ADD COLUMN IF NOT EXISTS expert_verified boolean,
  ADD COLUMN IF NOT EXISTS gate_answers jsonb,
  ADD COLUMN IF NOT EXISTS visitor_key text,
  ADD COLUMN IF NOT EXISTS submit_count int,
  ADD COLUMN IF NOT EXISTS signed_payload text,
  ADD COLUMN IF NOT EXISTS signature text;
```

`page_version` was added on 2 Sep 2026. **Run this before deploying a page that
sends it**, or PostgREST will reject every submission for naming an unknown column:

```sql
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS page_version text;
```

Every path on the page now sets a level, so a row without one cannot come from the
current page. Tighten the insert policy so such rows are refused rather than stored.
Policies only judge new inserts, so the historical `NULL` and `decide` rows stay:

```sql
ALTER POLICY "Allow anonymous inserts" ON submissions
  WITH CHECK (quiz_flow_id IN ('beginner', 'medium', 'expert'));
```

A refused insert comes back as `42501`, which the page reports as "This page is out
of date. Reload and try again." A script posting directly can of course set any
level it likes; the policy catches stale tabs and page bugs, not forgery.

`calibration` was added on 12 Sep 2026. **Run this before deploying a page that
sends it**, for the same reason as `page_version`:

```sql
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS calibration jsonb;
```

After a quiz the page proposes a p(doom) and a spread from the answers and sets
every factor to the cube root of the proposal. This column records that proposal,
so a row says both what the page set and what the visitor registered:

```json
{"flow": "beginner", "midpoint": 72.4, "spread": 38.0, "per_factor": 89.7,
 "applied_at": "2026-09-12T20:14:03.118Z"}
```

Units are the page's, percent. `per_factor` is the value written to each slider,
so a row whose three factor midpoints all equal `per_factor / 100` is one where
the visitor never moved a midpoint. The report flags those rows and gives every
figure with and without them. `NULL` when no quiz ran, and on every row before
this date, for which the report recomputes the proposal from `quiz_answers`.
Diagnostic, not identity: it stays outside the signed string like `page_version`.

`interaction` and `origin` were added on 19 Nov 2026. **Run this before deploying a
page that sends them**, for the same reason as `page_version`:

```sql
ALTER TABLE submissions
  ADD COLUMN IF NOT EXISTS interaction jsonb,
  ADD COLUMN IF NOT EXISTS origin jsonb;
```

`interaction` counts what the visitor did to the sliders, per factor, since the
last proposal, path reset or registered submission, whichever came last:

```json
{"since": "2026-11-19T20:14:03.118Z", "first_ms": 4210, "last_ms": 38770,
 "factors": [{"key": "powerfulAi", "knob": 2, "track": 0, "keys": 0, "spread": 1}]}
```

A drag is one gesture however far it travels, and a gesture that ends where it
began is not counted. `knob` is a drag on the handle under the curve, `track` a tap
or drag on the curve itself, `keys` a key press on the focused curve, `spread` a
release of the ± slider. `first_ms` and `last_ms` are milliseconds from `since` to
the first and the latest gesture, `null` when nothing was touched. A row that kept
the proposal with every count at zero never engaged with the sliders; one that
kept it after several gestures put the number back where the page had it.

`origin` records where the visit came from, read once when the page loads:

```json
{"referrer": "neoneye.github.io", "cohort": null, "utm_source": null,
 "first": {"referrer": "news.ycombinator.com", "cohort": null, "utm_source": null},
 "tz": "Europe/Copenhagen", "tz_offset": 60, "lang": "da-DK", "langs": ["da-DK", "en"]}
```

`referrer` is the host of the referring page only, never its path or query, and is
the site's own host when the visitor arrived from another page here. `cohort` and
`utm_source` come from the link (`?cohort=newsletter`), lower-cased and limited to
`a-z 0-9 _ . -`, 40 characters.

`first`, added on 22 Dec 2026 (no migration: it is a key inside the column), is the
same three values for the page where the visit began, so a visitor who landed on the
statistics and clicked through to the calculator keeps their outside source. Every
page with the shared layout notes its arrival in the tab's `sessionStorage` if there
is no note yet; the note never leaves the browser except in a submission, and goes
when the tab does. All three `null` inside `first` means the visit began without a
referrer. `first` itself `null` means the start is not known: the visitor came from
a page that leaves no note (the reports), or opened the calculator in a new tab.
Rows before that date have no `first` key.

`tz` is the browser's IANA zone, `tz_offset` minutes
east of UTC, `lang` and `langs` the browser's language settings (at most three).
The table is publicly readable, and the note beside the submit button says only
that answers join a public dataset; this file is where the stored fields are
listed. Both columns are diagnostic and outside the signed string.

Rows submitted before this date keep `NULL` in all eight. The four gate columns
are also `NULL` for any beginner or medium submission that never met the gate,
and the four identity columns are `NULL` whenever the browser could not generate
a key — a submission is never blocked over identity.

`gate_score` is non-null exactly when the visitor clicked **Expert quiz**, since the
check is not reachable any other way. That makes the whole expert journey queryable:

```sql
SELECT expert_verified, quiz_flow_id, count(*)
FROM submissions WHERE gate_score IS NOT NULL GROUP BY 1, 2;
```

`expert_verified = true` cleared the bar; `false` with `quiz_flow_id = 'expert'` went on
anyway; `false` with a lower `quiz_flow_id` accepted the reroute. What no query can show
is anyone who took the check and left without submitting -- they leave no row.

Grouping repeat submissions is then a plain query:

```sql
SELECT visitor_key, count(*) FROM submissions
WHERE visitor_key IS NOT NULL GROUP BY visitor_key HAVING count(*) > 1;
```

## 3. Grant Data API access

As of May 30, 2026, new Supabase projects no longer expose `public` tables to the Data API by default. Grant access explicitly so the anon key (used by supabase-js) can reach the table:

```sql
GRANT SELECT, INSERT ON submissions TO anon;
```

Without this, PostgREST returns a `42501` error.

## 4. Enable Row Level Security (RLS)

RLS is required for the anon key to work. Enable it on the table, then add policies for anonymous insert and read access:

```sql
ALTER TABLE submissions ENABLE ROW LEVEL SECURITY;

-- Allow anyone to submit predictions
CREATE POLICY "Allow anonymous inserts"
  ON submissions FOR INSERT TO anon
  WITH CHECK (true);

-- Allow anyone to read submissions (needed for the stats page)
CREATE POLICY "Allow anonymous reads"
  ON submissions FOR SELECT TO anon
  USING (true);
```

## Column reference

| Column | Type | Description |
|---|---|---|
| `id` | bigint | Auto-incrementing primary key |
| `submitted_at` | timestamptz | When the prediction was registered |
| `factors` | jsonb | Array of `{key, label, lower, upper, midpoint, spread}` per stage |
| `summary` | jsonb | `{lower, upper, midpoint, p10, p90}` — the combined P(doom) result |
| `quiz_flow_id` | text | Which quiz was taken: `beginner`, `medium`, `expert`, or `null` if skipped. Historical rows may hold `decide`, the knowledge-check path retired on 19 Aug 2026. |
| `quiz_answers` | jsonb | Array of `{question_id, type, value/values}` — the user's quiz selections |
| `gate_score` | int | Expert gate score, 0–30. `null` if the gate never ran. |
| `gate_recommended_level` | text | Level the gate recommended: `beginner`, `medium` or `expert`. `null` if the gate never ran. |
| `expert_verified` | boolean | True when `gate_score >= 26`. A submission with `quiz_flow_id = 'expert'` and `expert_verified = false` is a self-declared expert. `null` if the gate never ran. |
| `gate_answers` | jsonb | The term ids ticked on the expert check, so per-decoy performance can be measured. `null` if the gate never ran; `[]` means it ran and nothing was ticked. |
| `visitor_key` | text | `p256:` + base64url of the browser's ECDSA P-256 public key. `null` for unsigned rows and everything submitted before 19 Aug 2026. |
| `submit_count` | int | 1-based submission number for that `visitor_key`. |
| `signed_payload` | text | The exact string the signature covers. Stored verbatim so verification never has to reconstruct it. |
| `signature` | text | base64url of the raw 64-byte r‖s ECDSA signature over `signed_payload`. |
| `interaction` | jsonb | Gesture counts per slider since the last proposal, reset or submission: `{since, first_ms, last_ms, factors: [{key, knob, track, keys, spread}]}`. Not covered by the signature. `null` before 19 Nov 2026. |
| `origin` | jsonb | Where the visit came from: `{referrer, cohort, utm_source, first, tz, tz_offset, lang, langs}`, where `first` is `{referrer, cohort, utm_source}` for the page where the visit began. Referrer is a host only. Not covered by the signature. `null` before 19 Nov 2026. |
| `page_version` | text | The commit the page was built from (`site.github.build_revision`). Pins the option list, term list and quiz the row was answered on. Not covered by the signature. `null` before 2 Sep 2026. |
