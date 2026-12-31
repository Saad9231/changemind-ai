# ChangeMind AI

**Hybrid semantic and structural change impact analysis for Android
applications, with regression test prioritization.**

![Version](https://img.shields.io/badge/version-1.0.4-teal)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688)
![License](https://img.shields.io/badge/license-MIT-green)

ChangeMind is a web dashboard with a backend analysis engine for
Android projects. Connect a public GitHub repository and ChangeMind
fetches its branches and commits, builds a dependency graph over its
Java, Kotlin and XML files, and analyzes any selected commit to
report:

- the **blast radius** — affected files ranked by risk score
- **why** each file is affected, with a structural / semantic /
  history score breakdown
- which **regression tests to run first**, with suggested Gradle
  commands

Repositories are cached locally after the first fetch, so repeat
analysis is fast and only new commits need to be fetched. Enable
**Live Watch** and new commits on the watched branch are detected
and analyzed automatically.

## Features

- **Real public repositories** — connect any public Android
  repository on GitHub by URL; branches, commits and diffs come from
  real Git data
- **Java, Kotlin and XML parsing** — activities, fragments,
  repositories, services, layouts, resources, manifest declarations
  and tests
- **Dependency graph** — imports, inheritance, type use, layout
  binding, Intent targets, custom views, XML includes, resource
  references and test targets
- **Hybrid risk scoring** — structural graph distance, semantic
  similarity and Git co-change history combined into one ranked
  score per affected file, with reasons
- **Impact graph dashboard** — interactive blast-radius graph,
  affected-file explorer, diff viewer and commit timeline
- **Regression test prioritization** — the tests most likely to be
  affected, ordered first, with copyable Gradle commands
- **Live Watch** — new commits on a watched branch are detected by
  polling and analyzed automatically
- **Private session history** — connected repositories and past
  reports belong to your browser session only; another person opening
  the dashboard sees a fresh, empty workspace, never your history
- **Adjustable scoring weights** — re-rank a report live from the
  Settings view
- **Safe by design** — repository code is read as text and never
  executed; suggested test commands are shown for you to run in
  your own checkout or CI

## How it works

1. Paste the URL of a public Android repository and select
   **Connect & Analyze**.
2. ChangeMind validates the URL, fetches the repository into a
   local cache and reads its branches and recent commits.
3. The latest commit (or any commit you select) is analyzed: its
   changed files are parsed and matched against the dependency
   graph built from the whole project.
4. Every candidate file receives a hybrid risk score:

   ```
   Risk = 0.50 x Structural + 0.30 x Semantic + 0.20 x History
   ```

   - **Structural** — weighted dependency-graph distance from the
     changed files
   - **Semantic** — TF-IDF cosine similarity between the changed
     code and the candidate file; a lightweight baseline, not a
     trained embedding model
   - **History** — Git co-change frequency: how often the candidate
     file changed in the same commits as the changed files
5. The dashboard presents the blast radius, the affected files with
   reasons, and the prioritized regression tests. With Live Watch
   enabled, step 3 repeats automatically for each new commit.

```mermaid
flowchart LR
    U[Dashboard] -->|public GitHub URL| API[FastAPI backend]
    API -->|validate + depth-limited clone| CACHE[(Local repository cache)]
    API -->|branches / commits / diffs| GIT[Git CLI]
    CACHE --> PARSE[Java / Kotlin / XML parsers]
    PARSE --> GRAPH[Dependency graph]
    GRAPH --> SCORE[Hybrid risk engine]
    SCORE --> REPORT[Affected files + reasons + test queue]
    REPORT --> DB[(SQLite history)]
    REPORT --> U
    WATCH[Live Watch poller] -->|new head commit| API
```

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.10+, FastAPI, Uvicorn |
| Dashboard | HTML, CSS and vanilla JavaScript (no build step) |
| Storage | SQLite (analysis history), local Git cache |
| Repository access | Git CLI (depth-limited clone and fetch) |
| Analysis | Custom Java / Kotlin / XML parsers, dependency graph, TF-IDF |

## Getting started

Requirements: Python 3.10 or newer, and Git available on your
`PATH`.

```bash
git clone https://github.com/Saad9231/changemind-ai.git
cd changemind-ai
python -m venv .venv
```

Activate the virtual environment, then install dependencies and
start the server:

```bash
# Windows (PowerShell):  .\.venv\Scripts\Activate.ps1
# Linux / macOS:         source .venv/bin/activate
pip install -r requirements.txt
uvicorn changemind.api:app --port 8000
```

Open <http://127.0.0.1:8000/> in your browser.

Alternatively, run `.\run.ps1` on Windows or `./run.sh` on
Linux/macOS; each script creates the virtual environment, installs
dependencies and starts the server.

## Usage

1. Paste a public Android repository URL, for example
   `https://github.com/owner/repository`, and select
   **Connect & Analyze**. Progress is streamed while the repository
   is fetched and its latest commit is analyzed.
2. Explore the **Overview** for the blast-radius summary, the
   **Impact Graph** for the visual dependency view, and
   **Affected Files** for the ranked list with score breakdowns.
3. Open **Regression Tests** to see which tests to run first, with
   suggested Gradle commands you can copy into your own checkout
   or CI.
4. Switch branches or analyze any recent commit from the commit
   timeline; reopen earlier reports from **History**.
5. Enable **Live Watch** to have new commits on the current branch
   analyzed automatically as they land.
6. Adjust the structural / semantic / history weights in
   **Settings** to re-rank the current report immediately.

### Command line

The analyzer also runs without the server, using only the Python
standard library:

```bash
python -m changemind analyze --project path/to/android-project --changed LoginActivity.java
python -m changemind analyze --project path/to/android-project --commit HEAD
python -m changemind analyze --project path/to/android-project --diff HEAD~1..HEAD --format json --output report.json
python -m changemind graph --project path/to/android-project
python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --out evaluation-report.json --markdown evaluation-report.md
python -m changemind evaluate --labels path/to/labels.json
```

## Configuration

All settings are optional; see `.env.example` for placeholders you
can copy to `.env` or set in your shell:

| Variable | Purpose |
|---|---|
| `CHANGEMIND_DATA_DIR` | Local cache and database directory |
| `CHANGEMIND_CLONE_DEPTH` | How much commit history to fetch |
| `CHANGEMIND_CLONE_TIMEOUT` | Fetch timeout in seconds |
| `CHANGEMIND_MAX_REPO_FILES` | Maximum tracked files accepted |
| `CHANGEMIND_MAX_SCAN_FILES` | Maximum source files scanned |
| `CHANGEMIND_MAX_FILE_BYTES` | Maximum size of a single scanned file |
| `CHANGEMIND_WATCH_POLL_SECONDS` | Live Watch polling interval |

Analysis history is stored in a local SQLite database under the
data directory, created automatically on first run. The data
directory is a disposable cache and can be deleted at any time.

**History privacy:** each browser tab gets a random session id, and
connected repositories, analysis history and Live Watch state are
scoped to that session on the server. A different user, browser or
tab starts with an empty history and cannot open another session's
repositories or reports; **Clear history** in the History view removes
your session's records. This is session privacy, not account
authentication — anyone using the same open tab shares that session,
and user accounts remain future work.

## Project structure

```
changemind/
  api.py            FastAPI backend, progress streaming, Live Watch wiring
  analyzer.py       Scan, graph construction, hybrid ranking, report
  github_repos.py   URL validation, fetch/cache, branches, commits, diffs
  watch.py          Polling-based Live Watch manager
  db.py             SQLite persistence
  errors.py         Professional, user-facing error messages
  config.py         Runtime configuration
  models.py         Shared data models
  java_parser.py    Java source parser
  kotlin_parser.py  Kotlin source parser
  xml_parser.py     Layout, manifest and resource parser
  graph.py          Dependency graph and structural impact
  semantic.py       TF-IDF semantic similarity
  history.py        Git diffs and co-change history
  scoring.py        Hybrid weights and risk bands
  evaluate.py       Precision@k, Recall@k, MRR and F1 metrics
  evaluation.py     Leakage-safe benchmark on real commit history
  cli.py            Command-line interface
frontend/
  index.html        Dashboard (no build step)
docs/
  evaluation.md     Benchmark methodology, results and limitations
  evaluation-results.json  Machine-readable benchmark results
run.ps1 / run.sh    One-command setup and start scripts
```

## Security

- **Public GitHub repositories only.** Only
  `https://github.com/<owner>/<repository>` URLs are accepted;
  other hosts, SSH and file URLs, embedded credentials, ports,
  query strings and extra path segments are rejected.
- **Repository code is never executed.** Source files are read and
  parsed as text. Suggested Gradle test commands are displayed for
  you to run in your own checkout or CI; ChangeMind does not run
  them.
- Fetching uses the Git CLI without a shell, with terminal prompts
  disabled, timeouts, and limits on repository size, scanned files
  and individual file size. Repository hooks are disabled in the
  local cache before checkout, so cloned content cannot run code
  locally.
- Error messages shown in the dashboard are clean and professional;
  technical diagnostics stay in the server log.

## Evaluation

ChangeMind is benchmarked on real commit history from four public
Android repositories (AntennaPod, NewPipe, android/architecture-samples
and Etar Calendar): **129 leakage-safe cases** where, given the
largest-churn changed file of a commit, each method ranks the other
files changed in that commit, using only the parent tree and earlier
history. Ground truth is a co-change proxy, so these are co-change
prediction metrics, not a claim of perfect impact accuracy.

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0961 | 0.2038 | 0.2645 | 0.0947 |
| Structural only | 0.1132 | 0.3062 | 0.3159 | 0.1320 |
| Semantic only (TF-IDF) | 0.1628 | 0.3556 | 0.3749 | 0.1517 |
| History only | 0.1442 | 0.3305 | 0.3407 | 0.1420 |
| **Hybrid (0.50 / 0.30 / 0.20)** | **0.2000** | **0.4607** | **0.4873** | **0.1938** |

The hybrid ranking beats every single-signal baseline on all four
metrics. Grid-search weight tuning on the older half of cases found
no meaningful improvement over the shipped weights on the held-out
newer half, so the defaults were kept. Full methodology, per-repo
results and limitations: [docs/evaluation.md](docs/evaluation.md).
The dashboard **Evaluation** view shows the same published results
as graphs — method comparison across all four metrics and hybrid
F1@10 per repository — above the full tables,
and you can reproduce the benchmark on any public repository:

```bash
python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --out evaluation-report.json --markdown evaluation-report.md
```

The `evaluate` command also scores a labels file you provide
(`--labels`), mapping commits to the files known to be impacted.

## Limitations

- Semantic similarity uses TF-IDF rather than trained code
  embeddings.
- The parsers are lightweight; reflection,
  dependency-injection frameworks and generated code can hide
  dependency edges. Kotlin and Compose support is based on type
  references rather than full composition analysis.
- Co-change history is bounded by the configured fetch depth.
- Public GitHub repositories only; private repositories and
  webhooks are not supported in this version.
- Suggested test commands are never executed by ChangeMind.

## Roadmap

Planned directions, not part of the current release:

- Private repository support through a read-only GitHub App
- Webhook-based instant analysis on push and pull request events
- Trained code embeddings (for example CodeBERT) for the semantic
  score
- CI integration with pull-request impact comments and checks
- Deeper Kotlin / Jetpack Compose analysis

## Troubleshooting

- **The server cannot find the `changemind` package.** Run the
  commands from the project root — the folder containing
  `requirements.txt` and the `changemind` package folder.
- **`pip` is not recognized.** Use
  `python -m pip install -r requirements.txt` instead, with the
  virtual environment activated.
- **The port is already in use.** Another server instance is
  running; stop it, or start on a different port with
  `--port 8001` and open that address instead.
- **Connecting a repository fails.** Confirm the repository is
  public, the URL matches `https://github.com/owner/repository`,
  Git is installed and on your `PATH`, and you have network
  access. Then try connecting again; an incomplete local cache is
  recovered automatically.

## Contributing

Issues and pull requests are welcome. Please keep changes focused,
describe the problem and the fix clearly, and make sure the
dashboard still works end to end with a real public repository
before submitting.

## Changelog

### v1.0.4

- Evaluation harness and benchmark on 129 real commits from four
  public Android repositories, with baselines, weight tuning and a
  dashboard Evaluation view with graphs (see `docs/evaluation.md`).
- History is private per browser session: connected repositories and
  past analyses are never shown to another user, with a Clear history
  option in the History view.
- Professional cleanup: real repositories only, clean error
  messages, and a maintained project README.
- Reconnecting a repository recovers cleanly when an incomplete
  local cache is left over from an interrupted fetch.

### v1.0.3

- Cached repositories recover automatically from stale lock files
  left by an interrupted fetch.

### v1.0.2

- Fixed connecting public repositories on Windows with current Git
  versions, while keeping repository hooks disabled in the local
  cache.

### v1.0.1

- Analyzing a commit with no changed files returns a clear empty
  report instead of an error.

## Author

**Muhammad Saad Iqbal**

## License

MIT — see `LICENSE`.
