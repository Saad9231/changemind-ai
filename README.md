# ChangeMind AI v1.0.4

**Hybrid Semantic and Structural Change Impact Analysis for Android
Applications with Regression Test Prioritization.**

ChangeMind is a web dashboard with a backend analysis engine. It
analyzes Android applications: connect a public GitHub repository, and
ChangeMind fetches its branches and commits, builds a dependency graph
over its Java, Kotlin and XML files, and for any selected commit
reports:

- the **blast radius** — affected files ranked by risk score
- **why** each file is affected, with a structural / semantic / history
  score breakdown
- which **regression tests to run first**, with suggested Gradle
  commands

Repositories are cached locally after the first fetch, so repeat
analysis is fast and only new commits need to be fetched. Enable
**Live Watch** and new commits on the watched branch are detected by
polling and analyzed automatically.

## Quick start

Requirements: Python 3.10 or newer, and Git available on your `PATH`.

```bash
git clone <repository-url> changemind-ai
cd changemind-ai
python -m venv .venv
```

Activate the virtual environment, then install dependencies and start
the server:

```bash
# Windows (PowerShell):  .\.venv\Scripts\Activate.ps1
# Linux / macOS:         source .venv/bin/activate
pip install -r requirements.txt
uvicorn changemind.api:app --port 8000
```

Open <http://127.0.0.1:8000/> in your browser, paste the URL of a
public Android repository (`https://github.com/owner/repository`), and
select **Connect & Analyze**. Progress is streamed while the repository
is fetched and its latest commit is analyzed. From the dashboard you
can switch branches, analyze any recent commit, inspect the impact
graph and affected files, review the prioritized regression tests,
reopen saved analyses from history, and adjust the scoring weights.

Alternatively, run `.\run.ps1` on Windows or `./run.sh` on Linux/macOS;
each script creates the virtual environment, installs dependencies and
starts the server.

### Command line

The analyzer also runs without the server, using only the Python
standard library:

```bash
python -m changemind analyze --project path/to/android-project --changed LoginActivity.java
python -m changemind analyze --project path/to/android-project --commit HEAD
python -m changemind analyze --project path/to/android-project --diff HEAD~1..HEAD --format json --output report.json
python -m changemind graph --project path/to/android-project
python -m changemind evaluate --labels path/to/labels.json
```

## How it works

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

Each candidate file receives a hybrid risk score:

```
Risk = 0.50 x Structural + 0.30 x Semantic + 0.20 x History
```

- **Structural** — weighted dependency-graph distance from the changed
  files, covering imports, inheritance, type use, layout binding,
  Intent targets, manifest declarations, custom views, XML includes,
  resource references and test targets.
- **Semantic** — TF-IDF cosine similarity between the changed code and
  the candidate file. This is a lightweight baseline, not a trained
  embedding model.
- **History** — Git co-change frequency: how often the candidate file
  changed in the same commits as the changed files.

The weights can be adjusted in the dashboard Settings view; the
current report is re-ranked immediately.

### Live Watch

Live Watch is polling-based: the backend periodically checks the
watched branch head (every 30 seconds by default, configurable) and,
when a new commit appears, fetches it and runs the analysis
automatically. Webhook-based instant notification would require a
GitHub App integration and is not part of this version.

## Security

- **Public GitHub repositories only.** Only
  `https://github.com/<owner>/<repository>` URLs are accepted; other
  hosts, SSH and file URLs, embedded credentials, ports, query strings
  and extra path segments are rejected.
- **Repository code is never executed.** Source files are read and
  parsed as text. Suggested Gradle test commands are displayed for you
  to run in your own checkout or CI; ChangeMind does not run them.
- Fetching uses the Git CLI without a shell, with terminal prompts
  disabled, timeouts, and limits on repository size, scanned files and
  individual file size. Repository hooks are disabled in the local
  cache before checkout, so cloned content cannot run code locally.
- Cached clones and the analysis history database are stored locally
  in the `data/` directory and can be deleted at any time.

## API reference

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Dashboard |
| GET | `/api/health` · `/api/config` | Health and runtime configuration |
| POST | `/api/repos/connect` | Connect (fetch or update) a public GitHub repository |
| GET | `/api/repos/connect/stream?url=...` | Connect with streamed progress events |
| GET | `/api/repos` · `/api/repos/{id}` | List repositories / repository detail |
| DELETE | `/api/repos/{id}?delete_clone=true` | Remove a repository and optionally its cache |
| POST | `/api/repos/{id}/refresh` | Fetch the latest commits for the current branch |
| POST | `/api/repos/{id}/branch` | Switch branch |
| GET | `/api/repos/{id}/commits?branch=&limit=` | Recent commits |
| GET | `/api/repos/{id}/commits/{sha}` | Commit detail: changed files and diff |
| POST | `/api/repos/{id}/analyze` | Analyze the latest or a selected commit |
| GET | `/api/repos/{id}/analyze/stream?commit_sha=` | Analyze with streamed progress events |
| POST | `/api/analyze/local` | Analyze a local project folder |
| POST | `/api/analyze/zip` | Analyze an uploaded project ZIP |
| GET | `/api/analyses` · `/api/analyses/{id}` | Analysis history / reopen a report |
| DELETE | `/api/analyses/{id}` | Delete a saved analysis |
| POST | `/api/repos/{id}/watch` | Enable or disable Live Watch |
| GET | `/api/repos/{id}/watch` | Live Watch status |
| POST | `/api/repos/{id}/watch/check-now` | Check the watched branch immediately |

Interactive API documentation is available at
<http://127.0.0.1:8000/docs> while the server is running.

## Configuration

All settings are optional; see `.env.example`. Available variables:
`CHANGEMIND_DATA_DIR`, `CHANGEMIND_CLONE_DEPTH`,
`CHANGEMIND_CLONE_TIMEOUT`, `CHANGEMIND_MAX_REPO_FILES`,
`CHANGEMIND_MAX_SCAN_FILES`, `CHANGEMIND_MAX_FILE_BYTES` and
`CHANGEMIND_WATCH_POLL_SECONDS`.

Analysis history is stored in a local SQLite database under `data/`,
created automatically on first run.

## Project structure

```
changemind/
  api.py            FastAPI backend, progress streaming, Live Watch wiring
  analyzer.py       Scan, graph construction, hybrid ranking, report
  github_repos.py   URL validation, fetch/cache, branches, commits, diffs
  watch.py          Polling-based Live Watch manager
  db.py             SQLite persistence
  java_parser.py    Java source parser
  kotlin_parser.py  Kotlin source parser
  xml_parser.py     Layout, manifest and resource parser
  graph.py          Dependency graph and structural impact
  semantic.py       TF-IDF semantic similarity
  history.py        Git diffs and co-change history
  scoring.py        Hybrid weights and risk bands
  evaluate.py       Precision@k, Recall@k, MRR and F1 metrics
  cli.py            Command-line interface
frontend/
  index.html        Dashboard (no build step)
data/               Local repository cache and database (created at runtime)
```

## Evaluation

The `evaluate` command computes Precision@5, Recall@10, MRR and F1
from a labels file you provide, mapping commits to the files known to
be impacted. This supports comparing the hybrid ranking against
structural-only or semantic-only configurations on your own labelled
data. No accuracy figures are claimed for the default configuration.

## Limitations

- Semantic similarity uses TF-IDF rather than trained code embeddings.
- The parsers are lightweight; reflection, dependency-injection
  frameworks and generated code can hide dependency edges. Kotlin and
  Compose support is based on type references rather than full
  composition analysis.
- Co-change history is bounded by the configured fetch depth.
- Public GitHub repositories only; private repositories and webhooks
  are not supported in this version.
- Suggested test commands are never executed by ChangeMind.

## Troubleshooting

- **The server cannot find the `changemind` package.** Run the
  commands from the project root — the folder containing
  `requirements.txt` and the `changemind` package folder.
- **`pip` is not recognized.** Use `python -m pip install -r
  requirements.txt` instead, with the virtual environment activated.
- **Connecting a repository fails.** Confirm the repository is public,
  the URL matches `https://github.com/owner/repository`, Git is
  installed and on your `PATH`, and you have network access. Then try
  connecting again; an interrupted or incomplete local cache is
  recovered automatically.

## Changelog

### v1.0.4

- Reconnecting a repository now recovers cleanly when an incomplete
  local cache is left over from an interrupted fetch.

### v1.0.3

- Cached repositories recover automatically from stale lock files left
  by an interrupted fetch.

### v1.0.2

- Fixed connecting public repositories on Windows with current Git
  versions, while keeping repository hooks disabled in the local
  cache.

### v1.0.1

- Analyzing a commit with no changed files now returns a clear empty
  report instead of an error.
- Custom analysis requests with no changed files return a validation
  error with guidance.

## License

MIT — see `LICENSE`.
