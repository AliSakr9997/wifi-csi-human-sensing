# WiFall-only deep-learning evaluation

This experiment reads only the public WiFall dataset. It does not open
in-house recordings or mixed-source feature tables.

## Result

| Metric | WiFall-only CNN |
|---|---:|
| Pooled leave-one-person-out accuracy | 56.8% |
| Pooled leave-one-person-out balanced accuracy | 47.9% |
| Balanced chance | 20.0% |
| Majority-class accuracy reference | 50.1% |
| Pooled macro-F1 | 0.486 |
| Mean per-person balanced accuracy | 47.3% |
| Mean per-person macro-F1 | 0.453 |
| OOF windows / participants | 1740 / 10 |

## Per-action performance

| Activity | Windows | Participants | Pooled recall | Mean participant recall |
|---|---:|---:|---:|---:|
| fall | 871 | 10 | 71.3% | 66.5% |
| jump | 218 | 10 | 45.9% | 40.5% |
| sit | 218 | 10 | 17.4% | 28.0% |
| stand | 210 | 10 | 41.0% | 37.3% |
| walk | 223 | 10 | 64.1% | 64.4% |

## Preprocessing and evaluation

- Only labeled WiFall recordings are loaded from `data/external/wifall/`.
  Malformed IQ rows, invalid first-word payloads, packet-loss markers,
  timestamp resets, and long packet gaps are handled by the shared WiFall
  reader; continuous segments are resampled to 50 Hz.
- CSI magnitude is converted with `log1p`, each window's per-subcarrier
  temporal median is removed, and per-subcarrier scaling is fit on the
  training people only. 2-second windows use a 1-second stride.
- 8 raw recording files were skipped by the reader; 0 invalid windows were rejected by the window cleaner.
- Input is a 2D tensor of 100 time samples by 52 subcarriers. A 2D CNN
  and a temporal residual 1D CNN are compared using training-only
  participant validation.
- Each outer fold selects one architecture using validation macro-F1;
  the untouched test participant is evaluated only after selection.
- Outer evaluation is leave-one-person-out across all ten participants.
  Overlapping windows from a person never cross train/test; each person
  serves as the held-out test participant once.

## Interpretation and dataset decision

The CNN is considered a useful WiFall research model only if its per-action
and per-person metrics are acceptable for the intended purpose; overall
accuracy alone is insufficient. WiFall contains fall, jump, sit, stand,
and walk, but no empty-room label. Its transmitter/receiver setup is not
the project's planned consumer-router-to-ESP32-S3 radio link.

Therefore WiFall is the best available public dataset for experimenting
with those five motion actions, but it is not the final dataset for the
project. Use labeled captures from the actual router-emitter/ESP32-S3-
receiver setup as the primary project dataset and final evaluation.
Do not treat this WiFall-only result as proof of performance on that link.

## Reproduction

```powershell
python tools/train_wifall_cnn.py
python tools/test_wifall_cnn.py
```
