# ChangeMind AI v1.0.4

**Hybrid Semantic and Structural Change Impact Analysis for Android
Applications with Regression Test Prioritization — with real-time public
GitHub repository monitoring.**

ChangeMind is a **web dashboard + backend analysis engine**. It is not an
Android app; it analyzes Android apps. Paste a public Android GitHub
repository URL and ChangeMind clones it, reads its real branches and
commits, builds the dependency graph, and for any commit predicts:

- the **blast radius** — affected Java, Kotlin and XML files, ranked by risk
- **why** each file is affected (structural / semantic / history breakdown)
- which **regression tests to run first**, with suggested Gradle commands

Enable **Live Watch** and new commits on the branch are detected and
auto-analyzed as they land.

> Author: Muhammad Saad Iqbal · BSSE-5B (Morning) · 24-ARID-1053
> Department of Software Engineering, UIIT, PMAS Arid Agriculture
> University Rawalpindi.

---

## Quick start (VS Code, Windows)

Requirements: Python 3.10+, Git on PATH. No Visual Studio, no Node/npm.

**First, make sure your terminal is inside the project folder** — the
folder that contains `requirements.txt` and the `changemind\` package
folder. If you unzipped into a parent folder (for example your terminal
shows `PS D:\Extra\ChangeMind>` but the project is nested inside it),
change into the inner folder first, otherwise Python cannot find the
package and you will get `ModuleNotFoundError: No module named
'changemind'`:

```powershell
# 1. Unzip, open the ChangeMind-Complete folder in VS Code, open terminal (Ctrl+`)
#    If the terminal is in the parent folder, cd into the project first:
cd .\ChangeMind-Complete
# 2. Verify you are in the right folder — this must print True:
Test-Path .\changemind\api.py
# 3. Install dependencies. Use `py -m pip` (or `python -m pip`), NOT bare
#    `pip` — bare pip is often "not recognized" on Windows when Python is
#    not on PATH, even though VS Code can see Python:
py -m pip install -r requirements.txt
# 4. Start the backend + dashboard
py -m uvicorn changemind.api:app --reload --port 8000
# 5. Open the dashboard
#    http://127.0.0.1:8000/
```

If VS Code pops up **"Select an environment manager"**, choose
**Quick Create venv** (recommended), wait for it to finish, then open a
new terminal (`Terminal → New Terminal`) and run the commands above.
If `py` is not recognized either, try `python` in its place
(`python -m pip ...`, `python -m uvicorn ...`).

Or simply run `.\run.ps1` (Windows) / `./run.sh` (Linux/macOS), which
creates a `.venv`, installs dependencies and starts the server.

Then paste a public repo URL — for example
`https://github.com/Saad9231/agrismart` — and click
**Connect & Analyze**. Progress streams live while it clones and analyzes
the latest commit. Pick any older commit from the timeline to analyze it,
switch branches from the top bar, or enable **Live Watch** in Settings.

### CLI (no server needed, standard library only)

Run these from the project folder too (the one where
`Test-Path .\changemind\api.py` prints `True`); use `py` or `python`,
whichever works on your machine:

```powershell
py -m changemind analyze --project path\to\AndroidProject --changed LoginActivity.java
py -m changemind analyze --project path\to\repo --commit HEAD
py -m changemind analyze --project path\to\repo --diff HEAD~1..HEAD --format json --output report.json
py -m changemind graph --project path\to\AndroidProject
py -m changemind evaluate --labels examples/sample-labels.json
```

---

## How it works

```mermaid
flowchart LR
    U[Dashboard] -->|public GitHub URL| API[FastAPI backend]
    API -->|validate + depth-limited clone| CACHE[(data/repos cache)]
    API -->|branches / commits / diffs| GIT[Git CLI]
    CACHE --> PARSE[Java / Kotlin / XML parsers]
    PARSE --> GRAPH[Dependency graph]
    GRAPH --> SCORE[Hybrid risk engine]
    SCORE --> REPORT[Affected files + reasons + test queue]
    REPORT --> DB[(SQLite history)]
    REPORT --> U
    WATCH[Live watch poller<br/>git ls-remote] -->|new head SHA| API
```

**Hybrid risk score** for every candidate file:

```
Risk = 0.50 × Structural + 0.30 × Semantic + 0.20 × History
```

- **Structural** — weighted dependency-graph distance from the changed
  files (imports, inheritance, type use, layout binding, Intent targets,
  manifest declarations, custom views, XML includes, resource refs,
  test targets).
- **Semantic** — TF-IDF cosine similarity between changed code and the
  candidate file. This is an honest lightweight baseline, **not** a
  trained model; CodeBERT embeddings are on the roadmap.
- **History** — Git co-change frequency: how often the candidate changed
  in the same commits as the changed files (clone depth 200 by default).

Weights are adjustable in the dashboard Settings view and re-rank the
current report instantly.

### Real-time, honestly

Live Watch is **polling-based near-real-time**: the backend checks the
branch head with `git ls-remote` (default every 30 s, configurable) and
when the SHA changes it fetches and auto-analyzes the new commit,
pushing the result to the dashboard. Instant push notification would
require a GitHub App with webhooks, which also unlocks private
repositories — that is Phase 2 on the roadmap. The UI labels this
clearly instead of pretending to be webhook-instant.

---

## Security model

- **Public GitHub repos only.** Only `https://github.com/<owner>/<repo>`
  URLs are accepted; other hosts, SSH/file URLs, embedded credentials,
  ports, query strings and extra path segments are rejected (SSRF-safe).
- **Cloned code is never executed.** Parsers read `.java`, `.kt` and
  `.xml` files as text. Suggested Gradle test commands are displayed for
  you to run in your own checkout or CI — ChangeMind does not run them.
- Cloning uses the Git CLI without a shell, with terminal prompts
  disabled (private repos fail fast with a clear message), timeouts,
  `--no-checkout` followed by pointing the clone's local
  `core.hooksPath` at the null device (`NUL` on Windows) before any
  checkout/fetch/reset, so cloned-repo hooks can never run,
  a 30,000 tracked-file limit, an 8,000 parsed-file limit and a 512 KB
  per-file parse limit. ZIP uploads have zip-slip and size protection.
- Cached clones live in `data/repos/` and are disposable; deleting a
  repo from the dashboard can optionally delete its clone.
- Private code is never sent anywhere by this version; analysis is local.

---

## API reference

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Dashboard |
| GET | `/api/health` · `/api/config` | Health and runtime configuration |
| POST | `/api/repos/connect` | Connect (clone/update) a public GitHub repo |
| GET | `/api/repos/connect/stream?url=…` | Same, with SSE progress events |
| GET | `/api/repos` · `/api/repos/{id}` | List / detail (branches, commits, stats, watch) |
| DELETE | `/api/repos/{id}?delete_clone=true` | Remove repo (and optionally its clone) |
| POST | `/api/repos/{id}/refresh` | Fetch latest and reset to branch head |
| POST | `/api/repos/{id}/branch` | Switch branch |
| GET | `/api/repos/{id}/commits?branch=&limit=` | Recent commits |
| GET | `/api/repos/{id}/commits/{sha}` | Commit detail: changed files + diff |
| POST | `/api/repos/{id}/analyze` | Analyze latest / selected commit / custom files |
| GET | `/api/repos/{id}/analyze/stream?commit_sha=` | Same, with SSE progress |
| POST | `/api/analyze/local` | Analyze a local project folder |
| POST | `/api/analyze/zip` | Analyze an uploaded project ZIP |
| GET | `/api/sample-report` | Optional offline CampusHub demo (labelled sample) |
| GET | `/api/analyses` · `/api/analyses/{id}` | Analysis history / reopen report |
| DELETE | `/api/analyses/{id}` | Delete a saved analysis |
| POST | `/api/repos/{id}/watch` | Enable/disable live watch, set branch/interval |
| GET | `/api/repos/{id}/watch` | Watch status (last checked, latest SHA) |
| POST | `/api/repos/{id}/watch/check-now` | Force an immediate head check |

Interactive API docs: `http://127.0.0.1:8000/docs`

### Database

SQLite at `data/changemind.db` (created automatically):

- `repos` — connected repositories, branches, head SHA, watch settings,
  last checked / last seen SHA.
- `analyses` — every analysis with repo, branch, commit, trigger
  (`latest` / `manual` / `watch` / `manual-custom`), summary and the
  full report JSON.

### Configuration

Copy `.env.example` values into your shell if you want non-defaults:
`CHANGEMIND_DATA_DIR`, `CHANGEMIND_CLONE_DEPTH` (200),
`CHANGEMIND_CLONE_TIMEOUT`, `CHANGEMIND_MAX_REPO_FILES`,
`CHANGEMIND_MAX_SCAN_FILES`, `CHANGEMIND_MAX_FILE_BYTES`,
`CHANGEMIND_WATCH_POLL_SECONDS` (30).

---

## Project structure

```
changemind/
  api.py            FastAPI backend, SSE progress, watch wiring
  analyzer.py       scan -> graph -> hybrid ranking -> report
  github_repos.py   URL validation, clone/fetch, branches/commits/diffs
  watch.py          polling live-watch manager
  db.py             SQLite persistence
  java_parser.py    AST-lite Java parser
  kotlin_parser.py  AST-lite Kotlin parser (incl. Compose detection)
  xml_parser.py     layouts, manifest, resources
  graph.py          dependency graph + structural impact
  semantic.py       TF-IDF semantic baseline (replaceable interface)
  history.py        git diff/commit changed files, co-change counts
  scoring.py        hybrid weights + risk bands
  evaluate.py       Precision@k / Recall@k / MRR / F1
  cli.py            command-line interface
frontend/index.html dependency-free dashboard (no build step)
sample_project/     bundled CampusHub demo (offline only, labelled)
tests/              unittest suite (core + v1.0.4)
data/               runtime clones + SQLite DB (git-ignored)
```

## Tests

```powershell
python -m unittest discover -s tests -v
```

Covers parsers (Java/XML/Kotlin), graph and scoring order, CLI, ZIP
safety, URL validation accept/reject cases, SQLite CRUD, root/merge
commit parsing on a real temp Git repo, API endpoints, and watch
head-change detection with a mocked remote head.

## Evaluation plan (research)

Label impacted files/tests for 200–300 commits across 10–15 open-source
Android repositories (future fix files used as labels only, never as
input features — leakage-safe), then compare keyword, static-only,
semantic-only and hybrid ChangeMind with Precision@5, Recall@10, MRR,
F1 and regression time saved. `changemind/evaluate.py` already computes
these metrics from a labelled JSON file. No accuracy is claimed until
that evaluation is run.

## Limitations

- Semantic score is TF-IDF, not CodeBERT/Sentence-Transformers yet.
- Parsers are AST-lite; reflection, DI frameworks and generated code can
  hide dependency edges. Kotlin support is basic; Compose is classified
  and linked by type references, not full composition analysis.
- Clone depth (200) bounds co-change history; very old coupling is missed.
- Public GitHub repos only; no private repos, no webhooks yet.
- Test commands are suggested, never executed on cloned code.

## Roadmap

1. **Phase 2 — GitHub App + webhooks:** private repos, instant PR
   analysis, PR comment/check with blast radius.
2. **Phase 2 — CodeBERT embeddings** behind the existing semantic
   interface, evaluated against the TF-IDF baseline.
3. **Phase 3 — CI test execution:** run the prioritized queue in the
   user's own CI and feed pass/fail back into the history score.
4. **Phase 3 — Website regression module:** staging URL crawl,
   route/component/API mapping, Playwright Smart/Smoke/Full modes.

## Troubleshooting

### "fatal: active `core.hooksPath` found in the local repository config"

Older versions (v1.0.0/v1.0.1) passed `-c core.hooksPath=/dev/null` to
`git clone`. Newer Git for Windows clone protection rejects that when
connecting a repository, e.g.:

```text
Cloning into 'D:\Extra\ChangeMind\ChangeMind-Complete\data\repos\Saad9231__agrismart'...
fatal: active `core.hooksPath` found in the local repository config: /dev/null
For security reasons, this is disallowed by default. If this is intentional
and the hook should actually be run, please run the command again with
`GIT_CLONE_PROTECTION_ACTIVE=false`
```

**Fix: update to v1.0.2 or newer.** It clones with
`--no-checkout` and disables hooks in the clone's own config
afterwards, so the error is gone and cloned-repo hooks still never
run. Do **not** set `GIT_CLONE_PROTECTION_ACTIVE=false` — that turns
off a Git security protection and is not needed. The failed partial
clone folder under `data\repos\` is cleaned up automatically on the
next connect attempt.

### "pip is not recognized" / "ModuleNotFoundError: No module named 'changemind'"

See Quick start above: `cd` into the folder containing
`requirements.txt` and `changemind\` first
(`Test-Path .\changemind\api.py` must print `True`), and use
`py -m pip` / `python -m pip` instead of bare `pip`.

## Changelog

### v1.0.4

- Reconnecting a repository no longer fails with "fatal: destination
  path '.../data/repos/<owner>__<repo>' already exists and is not an
  empty directory" when a leftover cache folder (junk without `.git`,
  a corrupt `.git`, or read-only `.git` pack files Windows refuses to
  delete) survived cleanup. The leftover managed cache folder is now
  removed completely (read-only files included) before cloning, and
  if it still cannot be removed the repo is cloned into a fresh
  sibling cache folder instead of failing. Files outside the managed
  cache are never touched.

### v1.0.3

- Cached repository clones now recover from stale git lock files
  (e.g. `.git/shallow.lock` left by an interrupted clone or a copied
  data folder, which made connecting fail with "Unable to create
  '.../shallow.lock': File exists"). Stale locks are cleared inside
  the managed cache clone only, the update is retried once, and a
  corrupt cache is re-cloned fresh. Files outside the cache clone are
  never touched.

### v1.0.2

- Fixed Windows Git clone failure when connecting a public repository:
  "fatal: active `core.hooksPath` found in the local repository
  config: /dev/null ... disallowed by default." The backend no longer
  passes `-c core.hooksPath=...` to `git clone` (rejected by newer Git
  for Windows clone protection) and does not disable clone protection.
  It now clones with `--no-checkout`, immediately points the clone's
  local `core.hooksPath` at the null device (`NUL` on Windows,
  `/dev/null` on Unix), then checks out the branch — so cloned-repo
  hooks still never run. Existing cached clones are re-hardened before
  fetch/checkout/reset, including Live Watch updates.

### v1.0.1

- Fixed HTTP 500 when analyzing a commit whose diff has 0 changed files
  (e.g. a merge commit with an empty first-parent diff). It now returns
  a successful empty report — `changed_files: []`, `affected: []`, empty
  test queue, zeroed summary counts, `empty_diff: true` and the note
  "This commit changed no files (empty diff), so there is no blast
  radius." The dashboard shows a clear empty state, and Live Watch
  auto-analysis of such commits no longer crashes.
- Custom analysis with an empty `changed_files` list now returns a
  clear HTTP 400 validation error instead of falling through or 500ing.
- README: Windows run instructions now cover `cd` into the folder
  containing `requirements.txt` and `changemind\`, the
  `Test-Path .\changemind\api.py` check, and `py -m pip` instead of
  bare `pip`.

## License

MIT — see `LICENSE`.
