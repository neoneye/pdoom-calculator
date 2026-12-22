# P(doom) calculator: instructions for coding agents

A public website where a visitor estimates the probability that AI causes a global
catastrophe, one link of a chain at a time, and can add the answer to a public
dataset. It is published at https://neoneye.github.io/pdoom-calculator/ by GitHub
Pages, which builds it with Jekyll from the `main` branch.

- [README.md](README.md): running the site, exporting the submissions, building a report
- [database.md](database.md): the table, what each column means, and its migrations
- [docs/definitions.md](docs/definitions.md): what the site's words mean
- [docs/2026-09-20-open-items.md](docs/2026-09-20-open-items.md): what has been
  recommended and not done, in order. When one ships, strike it there and say where.

| Where | What |
|---|---|
| `index.html` | the calculator, the quizzes and the submission |
| `stats/index.html` | the live statistics, and the list of reports |
| `reports/` | dated reports on the submissions |
| `_data/exhibits.yml` | the evidence shown after a submission and on `exhibits.html` |
| `docs/` | dated notes; these are published too |

## The live data

The page writes to a real public table. Test rows would end up in the statistics.

- **Always add `?developer=1` when trying out the calculator.** It builds and signs a
  submission and stops before sending it.
- A new column goes into the database before the page that sends it is published, or
  every submission is refused. The maintainer runs the SQL. Write it in `database.md`,
  with what the column holds.
- The table can be read by anybody. Record nothing that identifies a visitor, and list
  every stored field in `database.md`.
- Rows stay as they were submitted. An empty column means "not recorded then".

### Changing the quizzes

`prepare_report_data.py` scores old rows by the quiz they were answered on, so it has to
follow a change in `index.html`:

- a new answer option: `OPTION_ADDED`
- a change in the expert check's list of terms: `TERM_LIST_BY_VERSION` and
  `TERM_LIST_DIFFS`
- a change in how answers become a proposed number: the scores and bands near the top of
  the script

The report build recomputes the stored values and stops when they disagree. Find the
cause; don't reach for `--allow-mismatch`.

## Reading the numbers

- After a quiz the page proposes a number, and many visitors keep it. Keep those apart
  from the ones who set their own, or the page's arithmetic is reported as belief.
- Prefer medians. Count identical repeat rows from one browser once.
- **Expert** means hands-on experience with machine learning, not a degree or
  publications. When comparing with a survey, say what each label selects on.
- Say what is measured and what is somebody's impression. The change in how the site was
  received around August 2026 is the author's impression. Where a visit came from is only
  recorded since 19 November 2026.
- A difference between groups is not a cause.

## Writing for visitors

- **Beginner level:** no percentages, no multiplying and no jargon, not even in an
  example. Use everyday images, such as dominoes that all have to fall, and words such as
  "unlikely". Numbers belong in the medium and expert levels.
- **The statistics page** is for casual visitors. Keep it simple, with the histogram as a
  single series. Splits and comparisons go in the reports.
- A report is dated and stands as a record of its day. Add a new one to the list in
  `stats/index.html`. Fix errors in an old one, and say so in the commit.

## Exhibits

The rules are at the top of `_data/exhibits.yml`. In short:

- Read the primary source itself, never a summary of it.
- `limits` is required: say what the exhibit does not show.
- What stands in quotation marks is word for word, and keeps the source's own caveats.
- `python3 scripts/check_exhibits.py` checks the form only. Whether a claim is true has to
  be checked against its source.
- What still teaches something but is no longer the frontier gets `era: historical`.

## Building and checking

- The site needs Ruby 3.3; see the README. Look at a change in the browser, on a phone's
  width too.
- Nearly every file goes through Jekyll, notes included. Text that quotes `{{` or `{%`
  breaks the build unless it is wrapped in a `raw` block.
- A file that is not meant for visitors is listed under `exclude` in `_config.yml`, as
  this one is.

## Commits

Finished and checked work is committed to `main` and pushed. A push publishes the site.
This repository is public: before pushing, read what is about to be published, both diffs
and messages (`git log -p origin/main..HEAD`), and look for private data and keys. The
Supabase anon key in `_data/supabase.yml` is meant to be public.
