# WiFall and in-house ESP32 CSI similarity report

**Prepared:** 10 December 2026
**Purpose:** assess whether public WiFall ESP32-S3 CSI is suitable to augment
the in-house ESP32-WROOM-32 motion/activity dataset.

## Executive conclusion

There is no scientifically defensible single similarity percentage for these
datasets. They share a CSI representation and a walking label, but they do
not share a complete activity taxonomy, sensing hardware, room, antenna setup,
or collection protocol. The only exact common action used here is walking.

On group-aggregated walking features, mean absolute standardized difference is 1.17 pooled standard deviations; 8 of 14 features exceed |SMD| = 1. A logistic domain classifier held out complete people/recordings and achieved 85.4% mean balanced accuracy over three folds (50% is chance). With only 3 in-house walking sessions, this is a small, descriptive comparison, not a population-level estimate.

The earlier Still/Motion transfer test scored 42.4% on two in-house recordings
and missed all 59 walking windows. Its WiFall mapping treats `sit` and `stand`
action files as `still`, although WiFall has no empty-room class and these
action labels are not demonstrated to represent stationary presence. That
score is a warning about the current mapping/model, not a clean universal
similarity percentage.

## Dataset and label inventory

| Source | Original action | Binary mapping in current experiment | Windows | Groups |
|---|---|---:|---:|---:|
| own | empty_room | still | 92 | 4 |
| own | hand_wave | motion | 26 | 2 |
| own | sitting | still | 59 | 1 |
| own | walking | motion | 131 | 3 |
| wifall | fall | motion | 871 | 10 |
| wifall | jump | motion | 218 | 10 |
| wifall | sit | still | 218 | 10 |
| wifall | stand | still | 210 | 10 |
| wifall | walk | motion | 223 | 10 |

The shared preprocessing produced 308 in-house and 1740 WiFall feature windows. 8 of 928 WiFall CSV files were excluded as too short or discontinuous for a two-second window.

In-house recordings include empty room, stationary sitting, walking, and
hand waving. WiFall includes fall, jump, sit, stand, and walk. Only walking
is an unambiguous exact activity overlap in the supplied capture descriptions.
WiFall cannot directly provide the in-house empty-room/no-motion negative class.

## Matched walking comparison

- In-house: 131 windows from 3 walking recordings.
- WiFall: 223 windows from 10 participant groups.
- Same IQ parsing, invalid-first-word handling, clock unwrapping, 50 Hz
  resampling, 2 s windows, 1 s stride, and 14 amplitude-derived features.
- The comparison does not assume WiFall and WROOM subcarrier indices map to
  identical RF frequencies.

Mean absolute SMD: 1.174; median absolute SMD: 1.194; features with |SMD| > 1: 8/14.
Group-held-out domain balanced-accuracy folds: 97.5%, 96.8%, 62.0%.
Mean per-feature Wasserstein distance divided by pooled group-level SD: 1.244.
These are descriptive feature-space distances. They are not percentages of
physical equivalence and have no universal pass/fail threshold.

| Feature | Signed SMD (WiFall - in-house) | Group-mean Wasserstein / pooled SD |
|---|---:|---:|
| delta_p90 | 2.510 | 2.510 |
| cv_p90 | 2.027 | 2.027 |
| subcarrier_correlation | -1.931 | 1.931 |
| cv_p10 | 1.702 | 1.702 |
| cv_p50 | 1.400 | 1.400 |
| delta_p50 | 1.293 | 1.293 |
| delta_p10 | 1.290 | 1.290 |
| band_0p2_1 | 1.098 | 1.098 |
| band_3_6 | 0.882 | 1.009 |
| band_12_25 | -0.790 | 0.869 |

## What the previous transfer run says

The selected Logistic Regression hybrid had 42.4% accuracy and balanced
accuracy on two held-out in-house recordings (one empty-room and one walking
session). Still recall was 84.7%; motion recall was 0.0%. The held-out sample
was only 118 windows from two sessions, so it cannot estimate generalization
across people, rooms, or hardware. Do not deploy this candidate.

The prior report's 93.1% in-domain and 46.3% similarity figures came from a
different analysis. They are not the result of this matched-label/group-aware
analysis and are not restated as verified findings here.

## Recommended path for the project's actual goal

1. Keep the primary target as hierarchical sensing: first detect presence/motion
   versus empty/still, then classify supported activities (sitting, walking,
   hand wave, and later other motions). Do not collapse a transition into a
   stationary class without an explicit labeling rule.
2. Expand native recordings across multiple people and sessions for every
   target class. Collect empty-room negatives, stationary sitting, sit-down
   transitions, walking, and hand waving as distinct labels.
3. Split by complete people and sessions. Keep a final held-out set from people
   and sessions never used for training or model selection.
4. Use WiFall only for classes with reliable semantic overlap (currently
   walking; potentially other actions after reviewing protocol/labels). Treat
   it as optional motion-class pretraining, not as empty-room training data.
5. Compare native-only against WiFall-augmented training on the same native
   holdout. Report macro-F1, balanced accuracy, per-class recall, confusion
   matrices, and group-level uncertainty. Reject augmentation if it harms
   native held-out performance.
6. Consider domain adaptation only after a larger native training set exists;
   fit all alignment/scaling steps on training data only and re-test on unseen
   native people/rooms.

## Reproducibility

Generate the analysis and PDF from the repository root:

```powershell
python tools/generate_wifall_similarity_report.py --download-wifall
```

The downloaded archive and intermediate outputs stay under ignored data/
and outputs/ paths. The source dataset is [RS2002/WiFall on Hugging Face]
(https://huggingface.co/datasets/RS2002/WiFall), which cites Zhao et al.,
[KNN-MMD: Cross Domain Wireless Sensing via Local Distribution Alignment]
(https://arxiv.org/abs/2412.04783).

## Detailed effect-size table

| Feature | Signed SMD | Absolute SMD | Wasserstein / pooled SD |
|---|---:|---:|---:|
| delta_p90 | 2.5096 | 2.5096 | 2.5096 |
| cv_p90 | 2.0270 | 2.0270 | 2.0270 |
| subcarrier_correlation | -1.9315 | 1.9315 | 1.9315 |
| cv_p10 | 1.7022 | 1.7022 | 1.7022 |
| cv_p50 | 1.3998 | 1.3998 | 1.3998 |
| delta_p50 | 1.2927 | 1.2927 | 1.2927 |
| delta_p10 | 1.2895 | 1.2895 | 1.2895 |
| band_0p2_1 | 1.0982 | 1.0982 | 1.0982 |
| band_3_6 | 0.8823 | 0.8823 | 1.0092 |
| band_12_25 | -0.7904 | 0.7904 | 0.8690 |
| temporal_std | 0.6016 | 0.6016 | 0.6016 |
| temporal_delta | 0.4788 | 0.4788 | 0.7089 |
| band_1_3 | 0.3784 | 0.3784 | 0.4274 |
| band_6_12 | 0.0492 | 0.0492 | 0.5426 |
