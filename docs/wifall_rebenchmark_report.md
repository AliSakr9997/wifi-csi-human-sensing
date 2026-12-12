# WiFall versus in-house ESP32 re-benchmark

**Prepared:** 10 December 2026

This rerun measures the attached report's same headline quantities: in-domain
accuracy, own-to-WiFall accuracy, WiFall-to-own accuracy, and the harmonic
mean of the two transfer accuracies. It also reports balanced accuracy and
equal-group accuracy. It uses the newer shared 14-feature preprocessing and
group-disjoint splits. Current in-domain values average all four models and
valid folds; prior and current values are not a controlled apples-to-apples
experiment.

## Prior versus current compatibility measure

| Measure | Prior report | Current rerun |
|---|---:|---:|
| Own in-domain mean accuracy | 93.1% | 64.6% |
| WiFall in-domain mean accuracy | 70.9% | 57.7% |
| Own -> WiFall raw accuracy | 44.5% | 71.4% |
| WiFall -> own raw accuracy | 48.1% | 45.3% |
| Harmonic mean (raw accuracy) | 46.3% | 55.4% |
| Harmonic mean (balanced accuracy) | not reported | 47.3% |
| Mean equal-group directional accuracy | not reported | 57.1% |

A higher raw harmonic score would be directionally better for this coarse
binary task, but cannot be attributed solely to improved similarity because
features, class handling, and validation splits changed. The 50% baseline is
not generally valid for raw accuracy under unequal class balance; balanced
accuracy is included to address that issue.

The prior report states 46.3% compatibility; recomputing from its displayed
rounded directional rates gives 46.2%.

## In-domain grouped accuracy

Twenty-five group-disjoint folds per source (5 grouped folds x 5 seeds).
No recording/person contributes overlapping windows to both train and test.

| Source | Model | Accuracy mean ± SD | Balanced accuracy mean | Macro-F1 mean |
|---|---|---:|---:|---:|
| own | GradientBoosting | 62.7% ± 29.0% | 64.1% | 0.562 |
| own | LogisticRegression | 69.3% ± 26.8% | 71.9% | 0.651 |
| own | RandomForest | 60.2% ± 27.3% | 64.5% | 0.545 |
| own | SVM-RBF | 66.0% ± 21.9% | 68.9% | 0.612 |
| wifall | GradientBoosting | 64.1% ± 4.6% | 57.9% | 0.563 |
| wifall | LogisticRegression | 59.4% ± 7.3% | 61.0% | 0.558 |
| wifall | RandomForest | 57.0% ± 9.2% | 56.8% | 0.521 |
| wifall | SVM-RBF | 50.6% ± 6.9% | 59.1% | 0.496 |

## Bidirectional transfer

Five group-held-out source-training splits per direction; each model is
trained only on the source domain and evaluated on the target domain.

| Direction | Model | Accuracy mean ± SD | Balanced accuracy mean | Equal-group accuracy |
|---|---|---:|---:|---:|
| own_to_wifall | GradientBoosting | 65.7% ± 2.3% | 47.7% | 67.0% |
| own_to_wifall | LogisticRegression | 74.5% ± 0.7% | 49.4% | 73.4% |
| own_to_wifall | RandomForest | 71.7% ± 4.7% | 51.4% | 69.6% |
| own_to_wifall | SVM-RBF | 73.9% ± 0.9% | 50.7% | 71.7% |
| wifall_to_own | GradientBoosting | 41.4% ± 1.8% | 41.0% | 36.9% |
| wifall_to_own | LogisticRegression | 53.3% ± 5.3% | 53.8% | 55.8% |
| wifall_to_own | RandomForest | 40.6% ± 1.5% | 39.9% | 39.6% |
| wifall_to_own | SVM-RBF | 45.8% ± 1.9% | 45.3% | 42.5% |

## Important interpretation

The binary labels are coarse and not fully semantically matched. In-house
`empty_room` and stationary `sitting` are `still`; walking and hand wave are
`motion`. WiFall `sit` and `stand` action files are mapped to `still`, while
fall, jump, and walk are mapped to `motion`. WiFall has no empty-room data.
The resulting transfer score is therefore not a multi-class activity score.

There are 10 native recordings total (one stationary-sitting session) and
10 WiFall people. Group-aware validation is more conservative than random
window splits, but estimates remain uncertain. Previous report numbers may
have overlapping-window leakage; its split code was not available for audit.

This is better evidence for deciding whether the current feature/model
pipeline transfers than a random-window split, but it does not prove that the
underlying datasets are more physically similar. Use WiFall only as an
experimental supplement, compare against native-only on untouched sessions,
and keep collecting native empty-room and activity data.

## Reproduction

```powershell
python tools/generate_wifall_rebenchmark.py
```

The CSV inputs are the generated `outputs/wifall_transfer/feature_windows.csv`
table. Regenerate it first with `python tools/wifall_transfer.py` if data or
preprocessing has changed.
