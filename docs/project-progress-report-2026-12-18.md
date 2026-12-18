# Wi-Fi CSI Project Progress Report

- **Date:** December 18, 2026
- **Project:** Wi-Fi CSI Human Sensing
- **Reporting period:** December 18, 2026

## Summary

Today I moved the live sensing workflow to the router-to-Sabry link, collected and reviewed CSI recordings from the ESP32-S3, improved the dashboard's recording and live-display behavior, and removed pre-today local CSV data that came from the earlier hardware setup. The current model has **not** been retrained on today's router recordings.

## Hardware and live data path

- Sabry is an ESP32-S3 Wi-Fi station connected to the 2.4 GHz router link on channel 11, HT20.
- Sabry captures CSI from packets it receives from the router and streams data to the local dashboard over USB serial on COM4.
- Each CSI record includes 64 subcarrier amplitudes and RSSI. The firmware also sends its `MOVING` / `NO_MOTION` prediction.
- The dashboard displays the live router-to-Sabry waterfall and link status. The previous two-ESP measurements remain historical context, not the current live source.
- At the latest dashboard check, Sabry was connected and streaming at about 20 packets per second.

## Dashboard improvements

- Optimized waterfall rendering and made the recording button show immediate start/stop feedback while preventing repeat clicks during a request.
- Fixed a browser error that occurred after analysis results replaced live-status elements. Analysis output now has its own area, so status polling and the waterfall continue updating after a recording.
- Made repeat recordings safe when started within the same second by assigning a distinct filename rather than overwriting an earlier capture.
- Current activity presets are **No Motion: Empty**, **No Motion: Present**, and **Walking**. The Walking preset was restored; Other Motion remains removed.

## Recordings collected and reviewed

After cleanup, the project recording folder contains **37 CSV recordings from today**:

| Label group | Recordings |
|---|---:|
| Empty room / no motion | 28 |
| Moving | 5 |
| Walking | 4 |

The reviewed captures use the expected 64-amplitude format and average about 20 packets per second. The quality audit of the first 36 files found no malformed rows or sequence gaps. Most captures are short; nine recordings are at least 30 seconds. The longer labeled sessions are the most useful starting point for model work.

One later Walking capture contains 21,213 frames over about 1,059 seconds (17.7 minutes), as reported by the dashboard analysis. Its duration should be checked against the intended capture before treating the whole file as one labeled activity.

## Data cleanup

I removed **15 pre-today CSV files** from the project recording folder, including older hardware recordings and the derived `extracted_features.csv`. I preserved today's 37 recordings and the separately stored public WiFall and ESP32-S3 datasets.

## Model status and limitations

The current on-device motion model was trained using the public ESP32-S3 CSI presence dataset, whose access point was a laptop hotspot. Today's router-to-Sabry captures have not yet been incorporated into the training script or used to retrain the firmware model. As a result, live motion predictions on this router are experimental; today's recordings do not establish performance across other routers, people, or rooms.

## Recommended next steps

1. Continue recording separate, correctly labeled sessions from the router-to-Sabry setup: empty room, person present but still, and walking.
2. Prefer consistent 60-second sessions across multiple trials and positions; exclude very short or uncertain captures from the first training set.
3. Keep the labels truthful to the action performed. For a binary task, map empty/still sessions to `NO_MOTION` and walking/moving sessions to `MOVING`.
4. Update the training pipeline to read the dashboard CSV format, then train and evaluate using whole recordings held out by session (and, when available, by person).
5. Export the evaluated model, rebuild and flash Sabry, and compare its predictions with the recorded labels on sessions not used for training.

## Validation completed

The focused dashboard tests passed (4 tests), and the changed Python files compiled successfully. The live dashboard was verified to remain connected to Sabry and to continue advancing its CSI sequence after analysis output appeared.
