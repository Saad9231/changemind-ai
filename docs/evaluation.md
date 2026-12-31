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
- **Semantic Backends:** TF-IDF identifier-token cosine (CodeBERT not benchmarked in this run)
- **Codebert Adoption Rule:** Recommend CodeBERT for accuracy only if hybrid (CodeBERT) F1@10 beats hybrid (TF-IDF) by >= 0.01 on the full case set and MRR does not regress by more than 0.01; the shipped default stays TF-IDF for a light install either way

## Repositories

| Repository | Cases | Commit dates | Mean ground truth | Mean candidates |
|---|---:|---|---:|---:|
| [AntennaPod/AntennaPod](https://github.com/AntennaPod/AntennaPod) | 40 | 2020-03-01 to 2026-12-30 | 3.35 | 933.9 |
| [TeamNewPipe/NewPipe](https://github.com/TeamNewPipe/NewPipe) | 38 | 2019-08-04 to 2026-12-30 | 3.47 | 1046.4 |
| [android/architecture-samples](https://github.com/android/architecture-samples) | 11 | 2022-07-29 to 2023-04-03 | 5.45 | 79.7 |
| [Etar-Group/Etar-Calendar](https://github.com/Etar-Group/Etar-Calendar) | 40 | 2019-09-06 to 2026-12-23 | 2.75 | 449.2 |
| [zhanghai/MaterialFiles](https://github.com/zhanghai/MaterialFiles) | 40 | 2019-02-13 to 2026-09-20 | 2.88 | 662.4 |
| [tuskyapp/Tusky](https://github.com/tuskyapp/Tusky) | 39 | 2019-02-13 to 2025-03-22 | 3.67 | 607.3 |
| [syncthing/syncthing-android](https://github.com/syncthing/syncthing-android) | 40 | 2019-01-21 to 2024-04-05 | 3.35 | 187.5 |

Repository selection was fixed before any scores were computed, using eligibility and size only:

- Included: the four repositories from the previous benchmark (AntennaPod, NewPipe, android/architecture-samples, Etar Calendar) plus MaterialFiles (767 eligible commits, 990 source files at HEAD), Tusky (697 eligible, 816 source files) and syncthing-android (62 eligible, 192 source files), each sampled at up to 40 cases.
- Excluded before scoring: AmazeFileManager (only 11 eligible commits), nextcloud-android (2,124 source files at HEAD, over the 1,500-file size cap for benchmark compute), and fdroidclient (clone failed: repository not publicly resolvable at that URL).
- CodeBERT embeddings were computed for AntennaPod and NewPipe cases; extending CodeBERT scoring to the remaining repositories is deferred future work.

Total: **248 cases**, mean ground-truth size 3.34 files.

## Results (all cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0919 | 0.2249 | 0.2561 | 0.0920 |
| Structural only | 0.1048 | 0.2701 | 0.2873 | 0.1117 |
| Semantic only (TF-IDF) | 0.1476 | 0.3363 | 0.3455 | 0.1405 |
| History only | 0.1468 | 0.3574 | 0.3427 | 0.1479 |
| Hybrid (TF-IDF, shipped weights) | 0.1774 | 0.4452 | 0.4555 | 0.1826 |
| Hybrid (tuned weights) | 0.1887 | 0.4522 | 0.4340 | 0.1836 |

### AntennaPod/AntennaPod (40 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0800 | 0.1794 | 0.2719 | 0.0696 |
| Structural only | 0.1300 | 0.3168 | 0.3876 | 0.1477 |
| Semantic only (TF-IDF) | 0.1250 | 0.3038 | 0.2981 | 0.1237 |
| History only | 0.0950 | 0.2508 | 0.2844 | 0.1037 |
| Hybrid (TF-IDF, shipped weights) | 0.1900 | 0.4209 | 0.5161 | 0.1824 |

### TeamNewPipe/NewPipe (38 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0474 | 0.1055 | 0.1347 | 0.0458 |
| Structural only | 0.0579 | 0.2454 | 0.1656 | 0.0889 |
| Semantic only (TF-IDF) | 0.1632 | 0.3065 | 0.3607 | 0.1350 |
| History only | 0.1263 | 0.2685 | 0.3084 | 0.1114 |
| Hybrid (TF-IDF, shipped weights) | 0.1895 | 0.4029 | 0.4223 | 0.1610 |

### android/architecture-samples (11 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.2545 | 0.3663 | 0.4175 | 0.2374 |
| Structural only | 0.2364 | 0.3119 | 0.5313 | 0.2191 |
| Semantic only (TF-IDF) | 0.2909 | 0.4355 | 0.5381 | 0.2968 |
| History only | 0.2182 | 0.4870 | 0.4859 | 0.2955 |
| Hybrid (TF-IDF, shipped weights) | 0.2909 | 0.4785 | 0.5266 | 0.3271 |

### Etar-Group/Etar-Calendar (40 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.1150 | 0.2768 | 0.3385 | 0.1271 |
| Structural only | 0.1150 | 0.3518 | 0.3276 | 0.1335 |
| Semantic only (TF-IDF) | 0.1650 | 0.4321 | 0.4202 | 0.1557 |
| History only | 0.1900 | 0.4258 | 0.3877 | 0.1672 |
| Hybrid (TF-IDF, shipped weights) | 0.1950 | 0.5504 | 0.5094 | 0.1997 |

### zhanghai/MaterialFiles (40 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.1050 | 0.2693 | 0.2489 | 0.0877 |
| Structural only | 0.1450 | 0.3619 | 0.3705 | 0.1333 |
| Semantic only (TF-IDF) | 0.1650 | 0.4916 | 0.3930 | 0.1757 |
| History only | 0.1500 | 0.4309 | 0.2762 | 0.1549 |
| Hybrid (TF-IDF, shipped weights) | 0.1950 | 0.5248 | 0.4910 | 0.1974 |

### tuskyapp/Tusky (39 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0769 | 0.2491 | 0.2951 | 0.0728 |
| Structural only | 0.0974 | 0.2483 | 0.2866 | 0.0968 |
| Semantic only (TF-IDF) | 0.1179 | 0.2775 | 0.3098 | 0.1018 |
| History only | 0.1538 | 0.3940 | 0.4157 | 0.1441 |
| Hybrid (TF-IDF, shipped weights) | 0.1487 | 0.5085 | 0.4653 | 0.1827 |

### syncthing/syncthing-android (40 cases)

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Keyword | 0.0800 | 0.2248 | 0.1984 | 0.1064 |
| Structural only | 0.0450 | 0.0829 | 0.1129 | 0.0391 |
| Semantic only (TF-IDF) | 0.1100 | 0.1760 | 0.2381 | 0.1066 |
| History only | 0.1450 | 0.3350 | 0.3444 | 0.1637 |
| Hybrid (TF-IDF, shipped weights) | 0.1150 | 0.2541 | 0.3078 | 0.1313 |

## CodeBERT versus TF-IDF (subset)

CodeBERT was benchmarked on a 78-case subset (AntennaPod/AntennaPod, TeamNewPipe/NewPipe) where embeddings were already computed; extending CodeBERT to the full case set is deferred future work, so this comparison is provisional and must not be read as a full-benchmark result. Both backends rank identical cases and candidates within the subset.

| Method | Precision@5 | Recall@10 | MRR | F1@10 |
|---|---:|---:|---:|---:|
| Semantic only (TF-IDF) | 0.1436 | 0.3051 | 0.3286 | 0.1292 |
| Semantic only (CodeBERT) | 0.1000 | 0.2284 | 0.2470 | 0.0978 |
| Hybrid (TF-IDF, shipped weights) | 0.1897 | 0.4121 | 0.4704 | 0.1720 |
| Hybrid (CodeBERT, shipped weights) | 0.1897 | 0.3961 | 0.4515 | 0.1664 |


Model: `flax-sentence-embeddings/st-codesearch-distilroberta-base`, embeddings from parent-tree content only, identical cases and candidates for both backends.

- Hybrid F1@10 delta (CodeBERT - TF-IDF): -0.0056
- Hybrid MRR delta (CodeBERT - TF-IDF): -0.0189
- Predeclared rule: Recommend CodeBERT for accuracy only if hybrid (CodeBERT) F1@10 beats hybrid (TF-IDF) by >= 0.01 on the full case set and MRR does not regress by more than 0.01.
- Rule met: no. Recommended semantic backend: tfidf. TF-IDF stays the shipped default because it needs no extra install; CodeBERT requires torch plus a model download (hundreds of megabytes) and is slower per analysis, so it is an opt-in setting.
- Benchmark wall time: 394.5s including 364 newly computed document embeddings (CPU, BF16 autocast, chunk-level deduplication, embedding cache reused across cases).

## Weight tuning

Validation: 123 older cases. Test: 125 newer held-out cases. Tuning uses the winning semantic backend (tfidf).

- Shipped weights: structural 0.50, semantic 0.30, history 0.20 — validation F1@10 0.1768, test F1@10 0.1882, test MRR 0.4592.
- Tuned weights: structural 0.50, semantic 0.00, history 0.50 — validation F1@10 0.1939, test F1@10 0.1735, test MRR 0.4235.
- Decision: keep shipped weights (predeclared rule: Adopt tuned weights only if validation F1@10 improves by >= 0.01 and test F1@10 does not regress).

## Limitations

- Ground truth is a co-change proxy. Commits bundle unrelated edits (false ground truth) and truly impacted files that needed no edit are invisible (missing ground truth), so absolute values understate and distort true impact quality; method comparison on identical cases is the meaningful read.
- History has a structural advantage under this protocol: it predicts co-change from past co-change. Its score should not be read as impact understanding.
- CodeBERT embeddings chunk each file (at most 14,400 characters, mean-pooled), but the model's configuration caps sequences at 128 tokens, so the encoder sees roughly the first 375 characters of each 1,800-character chunk; the model was also trained for code search, not impact analysis, and XML layout files are outside its training distribution. CodeBERT also costs a large optional install and slower per-analysis runtime than TF-IDF.
- Parsers are lightweight: reflection, dependency injection and generated code can hide dependency edges; Kotlin/Compose support is type-reference based.
- One seed file per commit (largest churn) simplifies real multi-file changes; added files are never seeds or ground truth because they do not exist in the parent tree.
- Cases are sampled evenly from first-parent history of a small set of public repositories; results may not transfer to other codebases or private development workflows.

## Reproduce

```bash
python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --out evaluation-report.json --markdown evaluation-report.md
```

A local checkout path works too; deeper local history gives more eligible commits and richer co-change history.
