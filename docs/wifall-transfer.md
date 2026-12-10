# WiFall-to-ESP32 transfer experiment

This repository includes a reproducible binary **Still / Motion** comparison
between the public WiFall ESP32-S3 recordings and the project's in-house
ESP32-WROOM-32 captures. It follows the supplied continued notebook's corrected
evaluation design; it does not merge incompatible raw CSI files into one
unqualified training set.

## Run it

Install the project's Python dependencies, including `huggingface_hub`, then run
from the repository root:

```powershell
python tools/wifall_transfer.py --download-wifall
```

By default, native captures are read from `data/`, WiFall is kept outside Git at
`data/external/wifall/`, and generated reports/models go to
`outputs/wifall_transfer/`. Existing local WiFall files can be used without a
download:

```powershell
python tools/wifall_transfer.py --wifall-dir D:\datasets\WiFall
```

Use `--own-dir` and `--output-dir` to select other locations. The public dataset
is downloaded only when `--download-wifall` is supplied.

Run the focused checks with:

```powershell
python tools/test_wifall_transfer.py
```

## Method

- Both sources use the same CSV/IQ decoder. If `first_word` is set, the first
  four IQ integers (two complex pairs) are removed. Signed 32-bit ESP32
  microsecond timestamps are unwrapped, discontinuities above five times the
  median interval split recordings, and each continuous segment is interpolated
  to 50 Hz.
- Two-second windows with a one-second stride are converted to the same 14
  amplitude-derived features: subcarrier coefficient-of-variation percentiles,
  packet-delta percentiles, five Doppler-band energy ratios, temporal standard
  deviation and delta, and average spatial correlation.
- The features aggregate over the active tones in each device's recording; they
  do not assert that a WiFall tone index maps to the same physical frequency as
  an in-house ESP32 tone.
- `empty`, `sit`, and `stand` map to `still`. `walk`, `run`, `wave`, `jump`,
  `fall`, and other movement labels map to `motion`. This label definition
  deliberately treats a fall as ordinary motion; it cannot detect or identify
  falls.
- WiFall is split by person; native CSI is split by entire recording. The same
  held-out native recordings are evaluated for all model variants. The scaler is
  part of each training pipeline, so it only fits on training data.
- Random Forest, Gradient Boosting, RBF SVM, and Logistic Regression are
  compared for WiFall-only, WiFall-plus-native adaptation, and native-only
  training when both native classes remain in the adaptation set. The exported
  hybrid candidate is selected by person-disjoint WiFall validation macro F1,
  not by held-out native test performance.

The loader uses the [`RS2002/WiFall` Hugging Face dataset repository](https://huggingface.co/datasets/RS2002/WiFall)
when the explicit download option is enabled. It safely extracts ZIP paths and skips
files without recognizable activity labels/person identifiers or valid CSI and
timestamps. The output's `skipped_files.csv` records those exclusions.
For research attribution, the dataset page cites Zhao et al., [KNN-MMD: Cross
Domain Wireless Sensing via Local Distribution Alignment](https://arxiv.org/abs/2412.04783).

## Outputs and interpretation

The output directory contains the window-level feature table and inventory,
model comparison, native held-out window and recording predictions, selected
model (`wifall_esp32_binary_candidate.joblib`), inference contract
(`binary_inference_spec.json`), and a selected-model native test report. These
are generated artifacts and are excluded from Git along with the downloaded
dataset.

The attached final report quotes 93.1% in-domain accuracy and 46.3% cross-domain
similarity from an earlier experiment. Those values are not copied as results
of this implementation: the continued notebook uses person-/recording-disjoint
splits and different features, so fresh outputs must be generated and inspected
before reporting metrics. In particular, a small held-out set of native
recordings cannot establish generalization across subjects, rooms, or hardware.
Do not claim fall-detection accuracy from this binary experiment.

### Results from the first full run

On 2026-12-10, the 928-file public archive yielded 1,740 usable WiFall windows
(1,312 motion, 428 still); 8 short/discontinuous files were skipped. The
repository's native recordings yielded 308 windows (157 motion, 151 still).
The deterministic native holdout was one empty-room recording and one walking
recording, 59 windows each.

The selected hybrid was Logistic Regression, chosen by WiFall-person validation
macro F1 (0.545; tied with RBF SVM). On the two held-out native recordings it
scored 42.4% accuracy / balanced accuracy and 0.298 macro F1. It detected 50
of 59 still windows but **0 of 59 motion windows** (motion recall 0). This is
evidence that the exported model is a research artifact, not ready for
dashboard deployment; the native sample is also too small for a general claim.
The best selected metric does not imply useful performance after transfer.

The classifier artifact's input begins after CSI parsing and 50 Hz resampling;
the JSON spec records its feature order and window contract. Integrating it into
the live dashboard still requires a runtime buffer that applies the exact same
IQ parsing, resampling, zero-tone handling, and feature calculation before
calling the packaged model.

## Re-benchmark against the earlier report

To reproduce the earlier report's in-domain and bidirectional transfer accuracy
measures under the shared 14-feature preprocessing and group-disjoint splits,
run:

```powershell
python tools/generate_wifall_rebenchmark.py
```

This writes `docs/wifall_rebenchmark_report.pdf` and its Markdown source, along
with fold-level CSVs and a JSON summary under `outputs/wifall_rebenchmark/`.
The report includes the earlier headline figures (93.1% own and 70.9% WiFall
in-domain mean accuracy; 44.5% and 48.1% directional transfer accuracy; 46.3%
raw-accuracy harmonic mean) next to the new evaluation. The current run's raw
harmonic transfer accuracy is 55.4%, but its balanced-accuracy harmonic mean is
47.3%; the raw increase is not evidence that transfer improved because WiFall's
windows are motion-heavy. The current run also uses different feature and split
methodology, so neither the in-domain nor transfer values are a controlled
apples-to-apples comparison.
