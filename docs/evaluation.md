# ChangeMind evaluation

Co-change prediction benchmark on real open-source Android repositories. These numbers measure how well the ranker predicts which other files changed in the same commit as a seed file. They are not a claim of perfect impact accuracy: ground truth is a co-change proxy (see Limitations).

## Protocol

- **Seed Rule:** Modified/deleted non-test source file with the largest line churn in the commit (ties by path; largest test file if only tests changed)
- **Ground Truth:** Other modified/deleted source files changed in the same commit (co-change proxy)
- **Snapshot:** Parent tree only; history from the 500 first-parent commits strictly before the target
- **Eligibility:** Non-merge commits dated 2019-01-01 or later, with at least 20 older first-parent commits, changing 2-15 Java/Kotlin/XML source files, sampled evenly across first-parent history
- **Candidates:** All parent-tree source files except the seed
- **Metrics:** Precision@5, Recall@10, MRR, F1@10 (harmonic mean of Precision@10 and Recall@10), averaged per case
- **Split:** Older half of cases per repository = validation (weight tuning), newer half = held-out test
- **Adoption Rule:** Adopt tuned weights only if validation F1@10 improves by >= 0.01 and test F1@10 does not regress

## Repositories

| Repository | Cases | Commit dates | Mean ground truth | Mean candidates |
|---|---:|---|---:|---:|
| [AntennaPod/AntennaPod](https://github.com/AntennaPod/AntennaPod) | 40 | 2020-03-01 to 2026-12-30 | 3.35 | 933.9 |
| [TeamNewPipe/NewPipe](https://github.com/TeamNewPipe/NewPipe) | 38 | 2019-08-04 to 2026-12-30 | 3.47 | 1046.4 |
| [android/architecture-samples](https://github.com/android/architecture-samples) | 11 | 2022-07-29 to 2023-04-03 | 5.45 | 79.7 |
| [Etar-Group/Etar-Calendar](https://github.com/Etar-Group/Etar-Calendar) | 40 | 2019-09-06 to 2026-12-23 | 2.75 | 449.2 |

Total: **129 cases**, mean ground-truth size 3.38 files.

## Results (all cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0961 | 0.2038 | 0.2645 | 0.0947 |
| Structural only | 0.1132 | 0.3062 | 0.3159 | 0.1320 |
| Semantic only (TF-IDF) | 0.1628 | 0.3556 | 0.3749 | 0.1517 |
| History only | 0.1442 | 0.3305 | 0.3407 | 0.1420 |
| Hybrid (shipped weights) | 0.2000 | 0.4607 | 0.4873 | 0.1938 |
| Hybrid (tuned weights) | 0.1969 | 0.4607 | 0.4648 | 0.1939 |

### AntennaPod/AntennaPod (40 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0800 | 0.1794 | 0.2719 | 0.0696 |
| Structural only | 0.1300 | 0.3168 | 0.3876 | 0.1477 |
| Semantic only (TF-IDF) | 0.1250 | 0.3038 | 0.2981 | 0.1237 |
| History only | 0.0950 | 0.2508 | 0.2844 | 0.1037 |
| Hybrid (shipped weights) | 0.1900 | 0.4209 | 0.5161 | 0.1824 |

### TeamNewPipe/NewPipe (38 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0474 | 0.1055 | 0.1347 | 0.0458 |
| Structural only | 0.0579 | 0.2454 | 0.1656 | 0.0889 |
| Semantic only (TF-IDF) | 0.1632 | 0.3065 | 0.3607 | 0.1350 |
| History only | 0.1263 | 0.2685 | 0.3084 | 0.1114 |
| Hybrid (shipped weights) | 0.1895 | 0.4029 | 0.4223 | 0.1610 |

### android/architecture-samples (11 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.2545 | 0.3663 | 0.4175 | 0.2374 |
| Structural only | 0.2364 | 0.3119 | 0.5313 | 0.2191 |
| Semantic only (TF-IDF) | 0.2909 | 0.4355 | 0.5381 | 0.2968 |
| History only | 0.2182 | 0.4870 | 0.4859 | 0.2955 |
| Hybrid (shipped weights) | 0.2909 | 0.4785 | 0.5266 | 0.3271 |

### Etar-Group/Etar-Calendar (40 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.1150 | 0.2768 | 0.3385 | 0.1271 |
| Structural only | 0.1150 | 0.3518 | 0.3276 | 0.1335 |
| Semantic only (TF-IDF) | 0.1650 | 0.4321 | 0.4202 | 0.1557 |
| History only | 0.1900 | 0.4258 | 0.3877 | 0.1672 |
| Hybrid (shipped weights) | 0.1950 | 0.5504 | 0.5094 | 0.1997 |

## Weight tuning

Validation: 64 older cases. Test: 65 newer held-out cases.

- Shipped weights: structural 0.50, semantic 0.30, history 0.20 — validation F1@10 0.1952, test F1@10 0.1924, test MRR 0.4890.
- Tuned weights: structural 0.60, semantic 0.10, history 0.30 — validation F1@10 0.1960, test F1@10 0.1917, test MRR 0.4785.
- Decision: keep shipped weights (predeclared rule: Adopt tuned weights only if validation F1@10 improves by >= 0.01 and test F1@10 does not regress).

## Limitations

- Ground truth is a co-change proxy. Commits bundle unrelated edits (false ground truth) and truly impacted files that needed no edit are invisible (missing ground truth), so absolute values understate and distort true impact quality; method comparison on identical cases is the meaningful read.
- History has a structural advantage under this protocol: it predicts co-change from past co-change. Its score should not be read as impact understanding.
- Semantic similarity is TF-IDF over identifier tokens, not a trained embedding model such as CodeBERT.
- Parsers are lightweight: reflection, dependency injection and generated code can hide dependency edges; Kotlin/Compose support is type-reference based.
- One seed file per commit (largest churn) simplifies real multi-file changes; added files are never seeds or ground truth because they do not exist in the parent tree.
- Cases are sampled evenly from first-parent history of a small set of public repositories; results may not transfer to other codebases or private development workflows.

## Reproduce

```bash
python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --out evaluation-report.json --markdown evaluation-report.md
```

A local checkout path works too; deeper local history gives more eligible commits and richer co-change history.
