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
- **Private repositories and webhooks** — with your own GitHub App
  configured (see `docs/github-app-setup.md`), private repositories
  connect with short-lived installation tokens, and push / pull
  request webhooks trigger analysis automatically, with an optional
  impact comment on the pull request
- **Upload your own files** — analyze a project ZIP, a whole folder,
  or selected Java/Kotlin/XML files directly, without GitHub; pick
  the changed files and get the same report
- **PDF reports** — download a professional multi-page PDF for any
  analysis: executive summary, ranked affected files with score
  breakdowns and reasons, regression test queue, methodology and
  the published evaluation benchmark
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
  polling and analyzed automatically; with a GitHub App configured,
  webhooks make this instant
- **Optional CodeBERT semantics** — swap the built-in TF-IDF
  similarity for trained code embeddings with one setting; the
  default install stays light and any failure falls back to TF-IDF
  automatically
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
     code and the candidate file by default; optionally CodeBERT
     code embeddings (see Configuration)
   - **History** — Git co-change frequency: how often the candidate
     file changed in the same commits as the changed files
5. The dashboard presents the blast radius, the affected files with
   reasons, and the prioritized regression tests. With Live Watch
   enabled, step 3 repeats automatically for each new commit.
6. Download the **PDF report** from the Overview or History view to
   share the full analysis.

The same analysis also runs on **uploaded files**: upload a project
ZIP, folder or source files, select the changed files, and the
report, graph, test queue, PDF and history work exactly as for a
connected repository. Uploaded projects have no Git history, so
their history score is 0.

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
6. Select **Download PDF Report** on the Overview (or **PDF** next
   to any History entry) for a shareable multi-page report.
7. Adjust the structural / semantic / history weights in
   **Settings** to re-rank the current report immediately. Settings
   also shows the active semantic backend and the GitHub App status.

### Upload your own project

In **Analyze your own files** on the Connect view, choose a project
ZIP, a project folder, or individual Java/Kotlin/XML files, then
**Upload & choose changed files**. ChangeMind lists the detected
source files; tick the ones you changed and select **Analyze
selected files**. Limits: 100 MB per upload, 5,000 files. Uploaded
code is read as text only — never executed — and is stored under
your session until you clear history.

### Private repositories and webhooks (GitHub App)

Private repositories and instant webhook analysis are implemented
and switch on when you configure your own GitHub App — full
step-by-step instructions are in
[docs/github-app-setup.md](docs/github-app-setup.md). In short:
create a GitHub App with Contents/Metadata read-only permission
(plus Pull requests read & write if you want impact comments),
subscribe to Push and Pull request events, install it on your
repositories, download its private key outside this project, and
set `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH` and
`GITHUB_WEBHOOK_SECRET` before starting the server. Then tick
**This is a private repository** when connecting. Webhooks need a
public HTTPS URL (a tunnel such as cloudflared or ngrok for local
use). Installation tokens are short-lived, kept in memory only, and
never stored or shown.

### Command line

The analyzer also runs without the server, using only the Python
standard library:

```bash
python -m changemind analyze --project path/to/android-project --changed LoginActivity.java --pdf impact-report.pdf
python -m changemind analyze --project path/to/android-project --changed LoginActivity.java --semantic codebert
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
| `CHANGEMIND_SEMANTIC` | Semantic backend: `tfidf` (default) or `codebert` |
| `CHANGEMIND_CODEBERT_MODEL` | Embedding model when CodeBERT is enabled |
| `CHANGEMIND_MAX_UPLOAD_BYTES` | Maximum upload size in bytes |
| `CHANGEMIND_MAX_UPLOAD_FILES` | Maximum files per upload |
| `GITHUB_APP_ID` | GitHub App id for private repositories / webhooks |
| `GITHUB_APP_PRIVATE_KEY_PATH` | Path to the GitHub App private key (keep outside the project) |
| `GITHUB_WEBHOOK_SECRET` | Webhook signing secret |
| `GITHUB_APP_INSTALLATION_ID` | Optional fixed installation id |
| `CHANGEMIND_PR_COMMENTS` | Set to `true` to post impact comments on pull requests |

**CodeBERT semantics (optional):** the default TF-IDF backend needs
no extra install. To use trained code embeddings instead:

```bash
pip install -r requirements-optional.txt   # sentence-transformers + torch (large download)
CHANGEMIND_SEMANTIC=codebert python -m uvicorn changemind.api:app --port 8000
```

The default model is
`flax-sentence-embeddings/st-codesearch-distilroberta-base`, a
sentence-transformers model trained for code search; the first
analysis downloads it (a few hundred MB) and embeddings are cached
under the data directory. If the optional packages or model are
unavailable, analysis falls back to TF-IDF automatically and the
report labels which backend was used. In the published benchmark
CodeBERT was measured on a 78-case subset and did not beat TF-IDF
(hybrid F1@10 0.1664 versus 0.1720), so TF-IDF remains the
recommended default and no CodeBERT accuracy improvement is claimed.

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
  api.py            FastAPI backend, uploads, PDF, webhooks, Live Watch
  pdf_report.py     Professional PDF report generation
  uploads.py        Safe upload storage and validation
  github_app.py     GitHub App auth, webhooks, PR comments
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
  semantic.py       TF-IDF baseline and optional CodeBERT embeddings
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
  github-app-setup.md     Private repositories and webhook setup
requirements-optional.txt  Optional CodeBERT dependencies
run.ps1 / run.sh    One-command setup and start scripts
```

## Security

- **GitHub repositories only.** Only
  `https://github.com/<owner>/<repository>` URLs are accepted;
  other hosts, SSH and file URLs, embedded credentials, ports,
  query strings and extra path segments are rejected. Private
  repositories are fetched with short-lived GitHub App installation
  tokens that are never stored, logged or shown; the cached clone's
  remote URL never contains a token.
- **Webhook signatures are verified** with HMAC SHA-256 before any
  event is processed, and duplicate deliveries are ignored.
- **Uploads are contained.** Size and file-count limits, path
  traversal and symlink entries are rejected, files are stored
  under your session in the data directory, and clearing history
  deletes them.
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

ChangeMind is benchmarked on real commit history from seven public
Android repositories (AntennaPod, NewPipe, android/architecture-samples,
Etar Calendar, MaterialFiles, Tusky and syncthing-android):
**248 leakage-safe cases** where, given the largest-churn changed
file of a commit, each method ranks the other files changed in that
commit, using only the parent tree and earlier history. Ground truth
is a co-change proxy, so these are co-change prediction metrics, not
a claim of perfect impact accuracy.

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0919 | 0.2249 | 0.2561 | 0.0920 |
| Structural only | 0.1048 | 0.2701 | 0.2873 | 0.1117 |
| Semantic only (TF-IDF) | 0.1476 | 0.3363 | 0.3455 | 0.1405 |
| History only | 0.1468 | 0.3574 | 0.3427 | 0.1479 |
| **Hybrid TF-IDF (0.50 / 0.30 / 0.20)** | **0.1774** | **0.4452** | **0.4555** | **0.1826** |

The hybrid ranking beats every single-signal baseline on all four
metrics. Grid-search weight tuning on the older half of cases
improved validation but regressed on the held-out newer half, so
the shipped weights were kept under the predeclared adoption rule.

CodeBERT embeddings were also benchmarked on a 78-case subset
(AntennaPod and NewPipe, identical cases and candidates): semantic
only F1@10 0.0978 versus TF-IDF 0.1292, and hybrid F1@10 0.1664
versus hybrid TF-IDF 0.1720 (MRR 0.4515 versus 0.4704). CodeBERT
therefore did not meet the predeclared adoption rule, TF-IDF stays
the recommended default, and extending CodeBERT to the full
248-case set is deferred future work. Full methodology, per-repo
results and limitations: [docs/evaluation.md](docs/evaluation.md).
The dashboard **Evaluation** view shows the same published results
as graphs above the full tables, and you can reproduce the benchmark
on any public repository:

```bash
python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --out evaluation-report.json --markdown evaluation-report.md
python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --semantic both --out evaluation-report.json
```

The `evaluate` command also scores a labels file you provide
(`--labels`), mapping commits to the files known to be impacted.

## Limitations

- Semantic similarity uses TF-IDF by default. The optional CodeBERT
  backend was benchmarked on a 78-case subset and scored below
  TF-IDF there; extending it to the full benchmark is deferred, and
  its model configuration caps sequences at 128 tokens, so only part
  of each file chunk is embedded.
- The parsers are lightweight; reflection,
  dependency-injection frameworks and generated code can hide
  dependency edges. Kotlin and Compose support is based on type
  references rather than full composition analysis.
- Co-change history is bounded by the configured fetch depth.
- Private repositories and webhooks require your own GitHub App
  setup and, for webhooks, a public HTTPS URL; they are not active
  in a default local install.
- Uploaded projects have no Git history, so their history score
  is 0.
- Suggested test commands are never executed by ChangeMind.

## Roadmap

Implemented in v1.0.4: PDF reports, upload-your-own-files
analysis, private repositories and push / pull request webhooks
through a GitHub App (requires your own App setup), and optional
CodeBERT semantic embeddings.

Planned directions, not part of the current release:

- Benchmarking the CodeBERT backend against the TF-IDF baseline
- CI checks (status checks on pull requests)
- User accounts on top of session-private history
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

- PDF report for every analysis, downloadable from the dashboard
  and the command line.
- Analyze your own files: upload a project ZIP, folder or source
  files and pick the changed files.
- Private repositories and push / pull request webhooks through a
  GitHub App, with optional pull-request impact comments (see
  `docs/github-app-setup.md`).
- Optional CodeBERT semantic backend with automatic TF-IDF
  fallback; TF-IDF remains the default.
- Evaluation harness and benchmark expanded to 248 real commits
  from seven public Android repositories, with baselines, weight
  tuning, a 78-case CodeBERT-versus-TF-IDF subset comparison and a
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
