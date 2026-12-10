"""Compare WiFall and in-house CSI for binary still/motion classification."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import zipfile
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    recall_score,
)
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

FS = 50
WINDOW_SECONDS = 2.0
STRIDE_SECONDS = 1.0
WINDOW_SAMPLES = int(FS * WINDOW_SECONDS)
STRIDE_SAMPLES = int(FS * STRIDE_SECONDS)
MAX_GAP_FACTOR = 5.0
SEED = 42
NATIVE_RELATIVE_WEIGHT = 0.35
LABELS = ("still", "motion")
BANDS = ((0.2, 1), (1, 3), (3, 6), (6, 12), (12, 25))
FEATURE_NAMES = tuple(
    [f"cv_p{percentile}" for percentile in (10, 50, 90)]
    + [f"delta_p{percentile}" for percentile in (10, 50, 90)]
    + ["band_0p2_1", "band_1_3", "band_3_6", "band_6_12", "band_12_25"]
    + ["temporal_std", "temporal_delta", "subcarrier_correlation"]
)
STILL_ACTIVITIES = {"empty", "sit", "stand"}
MOTION_ACTIVITIES = {
    "walk", "run", "wave", "jump", "fall", "pick_up", "sit_down",
    "stand_up", "lie_down",
}
WIFALL_ACTIVITY_RE = re.compile(
    r"(?i)(fall|jump|sit(?:_down)?|stand(?:_up)?|walk(?:ing)?|run|wave)"
)
PERSON_RE = re.compile(r"(?i)id[_-]?\d+")
FREQUENCY_AXIS = np.fft.rfftfreq(WINDOW_SAMPLES, 1.0 / FS)


def parse_iq_amplitude(payload: object, first_word_invalid: bool = False) -> np.ndarray:
    """Decode interleaved integer IQ values; drop the invalid first word if flagged."""
    raw = str(payload).strip().strip('"').strip("[]")
    if not raw or not re.fullmatch(r"\s*-?\d+(?:[\s;,]+\s*-?\d+)*\s*", raw):
        raise ValueError("Malformed CSI IQ payload")
    values = np.fromstring(raw.replace(";", " ").replace(",", " "), sep=" ")
    if first_word_invalid:
        values = values[4:]
    if values.size < 80 or values.size % 2 or not np.isfinite(values).all():
        raise ValueError("Invalid CSI IQ payload")
    if np.any(values == -1000):
        raise ValueError("CSI payload contains a packet-loss marker")
    return np.hypot(values[0::2], values[1::2]).astype(np.float32)


def _is_first_word_invalid(row: pd.Series) -> bool:
    for field in ("first_word", "first_word_invalid"):
        if field in row and pd.notna(row[field]):
            return str(row[field]).strip().lower() in {"1", "1.0", "true"}
    return False


def read_csi_segments(path: Path) -> tuple[list[np.ndarray], int]:
    """Load a CSI CSV and resample contiguous packet runs to a 50 Hz grid."""
    frame = pd.read_csv(path, engine="python", on_bad_lines="skip")
    if "data" not in frame.columns or "local_timestamp" not in frame.columns:
        raise ValueError("CSV must contain 'data' and 'local_timestamp' columns")

    packets: list[np.ndarray] = []
    timestamps: list[int] = []
    for _, row in frame.iterrows():
        try:
            amplitude = parse_iq_amplitude(row["data"], _is_first_word_invalid(row))
            timestamp = int(float(row["local_timestamp"]))
        except (TypeError, ValueError, OverflowError):
            continue
        packets.append(amplitude)
        timestamps.append(timestamp)
    if len(packets) < 10:
        raise ValueError("Fewer than 10 valid CSI packets")

    width = Counter(map(len, packets)).most_common(1)[0][0]
    chosen = [index for index, packet in enumerate(packets) if len(packet) == width]
    amplitudes = np.stack([packets[index] for index in chosen])
    clock = np.mod(np.asarray([timestamps[index] for index in chosen], dtype=np.int64), 2**32)
    intervals = np.diff(clock)
    intervals = np.where(intervals < -(2**31), intervals + 2**32, intervals)
    positive = intervals[intervals > 0]
    if positive.size < 5:
        raise ValueError("Not enough positive packet intervals")

    typical = float(np.median(positive))
    boundaries = np.r_[
        0,
        np.flatnonzero((intervals <= 0) | (intervals > MAX_GAP_FACTOR * typical)) + 1,
        len(amplitudes),
    ]
    segments: list[np.ndarray] = []
    for start, end in zip(boundaries[:-1], boundaries[1:]):
        if end - start < 10:
            continue
        segment_intervals = intervals[start : end - 1]
        if np.any(segment_intervals <= 0):
            continue
        timeline = np.r_[0.0, np.cumsum(segment_intervals) / 1_000_000.0]
        grid = np.arange(0.0, timeline[-1], 1.0 / FS)
        if grid.size < WINDOW_SAMPLES:
            continue
        resampled = np.column_stack(
            [np.interp(grid, timeline, amplitudes[start:end, column])
             for column in range(amplitudes.shape[1])]
        ).astype(np.float32)
        segments.append(resampled)
    if not segments:
        raise ValueError("No continuous segment is long enough for a two-second window")
    return segments, width


def _native_activity(path: Path) -> str | None:
    name = path.stem.lower()
    return next(
        (activity for prefix, activity in (
            ("empty_room", "empty_room"),
            ("hand_wave", "hand_wave"),
            ("person_sitting", "sitting"),
            ("person_walking", "walking"),
        ) if name.startswith(prefix)),
        None,
    )


def _native_label(path: Path) -> str | None:
    activity = _native_activity(path)
    if activity in {"empty_room", "sitting"}:
        return "still"
    if activity in {"walking", "hand_wave"}:
        return "motion"
    return None


def _wifall_activity(path: Path) -> str | None:
    for part in (path.stem, *path.parts[-3:]):
        match = WIFALL_ACTIVITY_RE.search(part)
        if match:
            activity = match.group(1).lower()
            return "walk" if activity == "walking" else activity
    return None


def _wifall_label(path: Path) -> str | None:
    activity = _wifall_activity(path)
    if activity in STILL_ACTIVITIES:
        return "still"
    if activity in MOTION_ACTIVITIES:
        return "motion"
    return None


def _load_native_records(directory: Path) -> tuple[list[dict], list[tuple[str, str]]]:
    records: list[dict] = []
    skipped: list[tuple[str, str]] = []
    for path in sorted(directory.rglob("*.csv")):
        label = _native_label(path)
        if label is None:
            continue
        try:
            segments, width = read_csi_segments(path)
        except (OSError, ValueError, pd.errors.ParserError) as error:
            skipped.append((str(path), str(error)))
            continue
        for segment_index, amplitudes in enumerate(segments):
            records.append({
                "source": "own",
                "recording": f"{path.stem}__part{segment_index}",
                "group": f"own:{path.stem}",
                "activity": _native_activity(path),
                "label": label,
                "subcarriers": width,
                "amplitudes": amplitudes,
            })
    return records, skipped


def _safe_extract_zip(archive: Path, destination: Path) -> None:
    root = destination.resolve()
    with zipfile.ZipFile(archive) as handle:
        for member in handle.infolist():
            target = (destination / member.filename).resolve()
            if not target.is_relative_to(root):
                raise ValueError(f"Unsafe path in WiFall archive: {member.filename}")
        handle.extractall(destination)


def _ensure_wifall(directory: Path, download: bool) -> None:
    if any(directory.rglob("*.csv")):
        return
    archives = list(directory.rglob("*.zip")) if directory.exists() else []
    if not archives and download:
        try:
            from huggingface_hub import snapshot_download
        except ImportError as error:
            raise RuntimeError(
                "Install requirements.txt to download WiFall, or provide it with --wifall-dir"
            ) from error
        directory.mkdir(parents=True, exist_ok=True)
        snapshot_download(
            repo_id="RS2002/WiFall",
            repo_type="dataset",
            local_dir=str(directory),
        )
        archives = list(directory.rglob("*.zip"))
    for archive in sorted(archives):
        destination = archive.parent / f"{archive.stem}_extracted"
        if not any(destination.rglob("*.csv")):
            destination.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(archive, destination)
    if not any(directory.rglob("*.csv")):
        hint = " Use --download-wifall to fetch the public dataset." if not download else ""
        raise FileNotFoundError(f"No WiFall CSV files found under {directory}.{hint}")


def _load_wifall_records(directory: Path) -> tuple[list[dict], list[tuple[str, str]]]:
    records: list[dict] = []
    skipped: list[tuple[str, str]] = []
    for path in sorted(directory.rglob("*.csv")):
        if "__MACOSX" in path.parts or path.name.startswith("._"):
            continue
        activity = _wifall_activity(path)
        label = _wifall_label(path)
        if label is None:
            continue
        person_match = next(
            (PERSON_RE.search(part) for part in path.parts if PERSON_RE.search(part)),
            None,
        )
        if person_match is None:
            skipped.append((str(path), "Missing person ID; cannot split by person"))
            continue
        person = re.sub(r"[_-]", "", person_match.group(0)).upper()
        try:
            segments, width = read_csi_segments(path)
        except (OSError, ValueError, pd.errors.ParserError) as error:
            skipped.append((str(path), str(error)))
            continue
        for segment_index, amplitudes in enumerate(segments):
            records.append({
                "source": "wifall",
                "recording": f"{person}/{path.stem}__part{segment_index}",
                "group": person,
                "activity": activity,
                "label": label,
                "subcarriers": width,
                "amplitudes": amplitudes,
            })
    return records, skipped


def extract_features(window: np.ndarray) -> np.ndarray:
    """Compute a shared 14-feature vector from a resampled CSI amplitude window."""
    values = np.asarray(window, dtype=np.float32)
    if values.ndim != 2 or values.shape[0] != WINDOW_SAMPLES:
        raise ValueError(f"Expected a {WINDOW_SAMPLES}-sample two-dimensional window")
    values = values[:, np.any(values != 0, axis=0)]
    if values.shape[1] < 40:
        raise ValueError("Fewer than 40 active subcarriers")

    relative = values / (values.mean(axis=0) + 1e-6)
    coefficient_variation = relative.std(axis=0)
    packet_delta = np.abs(np.diff(relative, axis=0)).mean(axis=0)
    motion_profile = relative.mean(axis=1)
    motion_profile -= motion_profile.mean()
    spectrum = np.abs(
        np.fft.rfft(motion_profile * np.hanning(len(motion_profile)))
    ) ** 2
    total_energy = spectrum[1:].sum() + 1e-12
    band_energy = [
        float(spectrum[(FREQUENCY_AXIS >= low) & (FREQUENCY_AXIS < high)].sum()
              / total_energy)
        for low, high in BANDS
    ]

    varying = relative[:, relative.std(axis=0) > 1e-6]
    if varying.shape[1] < 2:
        correlation = 0.0
    else:
        correlations = np.corrcoef(varying.T)
        upper = correlations[np.triu_indices(correlations.shape[0], 1)]
        finite = upper[np.isfinite(upper)]
        correlation = float(finite.mean()) if finite.size else 0.0

    result = np.asarray(
        list(np.percentile(coefficient_variation, (10, 50, 90)))
        + list(np.percentile(packet_delta, (10, 50, 90)))
        + band_energy
        + [float(motion_profile.std()), float(np.abs(np.diff(motion_profile)).mean()),
           correlation],
        dtype=np.float32,
    )
    if result.size != len(FEATURE_NAMES) or not np.isfinite(result).all():
        raise ValueError("Feature extraction produced an invalid feature vector")
    return result


def build_feature_table(records: list[dict]) -> tuple[pd.DataFrame, pd.DataFrame]:
    features: list[np.ndarray] = []
    metadata: list[tuple] = []
    for record in records:
        amplitudes = record["amplitudes"]
        for window_index, start in enumerate(
            range(0, len(amplitudes) - WINDOW_SAMPLES + 1, STRIDE_SAMPLES)
        ):
            try:
                vector = extract_features(amplitudes[start : start + WINDOW_SAMPLES])
            except ValueError:
                continue
            features.append(vector)
            metadata.append((
                record["source"], record["recording"], record["group"],
                record.get("activity", record["label"]), record["label"], window_index,
            ))
    return (
        pd.DataFrame(np.asarray(features, dtype=np.float32), columns=FEATURE_NAMES),
        pd.DataFrame(
            metadata,
            columns=["source", "recording", "group", "activity", "label", "window"],
        ),
    )


def build_model(name: str):
    if name == "RandomForest":
        classifier = RandomForestClassifier(
            n_estimators=200, max_depth=10, random_state=SEED, n_jobs=-1
        )
    elif name == "GradientBoosting":
        classifier = GradientBoostingClassifier(
            n_estimators=120, max_depth=3, random_state=SEED
        )
    elif name == "SVM-RBF":
        classifier = SVC(C=5, kernel="rbf", probability=True, random_state=SEED)
    elif name == "LogisticRegression":
        classifier = LogisticRegression(max_iter=2000, random_state=SEED)
    else:
        raise ValueError(f"Unsupported model: {name}")
    return make_pipeline(StandardScaler(), classifier)


def _group_sample_weights(metadata: pd.DataFrame) -> np.ndarray:
    per_group_class = metadata.groupby(["group", "label"])["label"].transform("size")
    weights = (1.0 / per_group_class).to_numpy(dtype=float)
    return weights / weights.mean()


def _fit(model, features: np.ndarray, labels: np.ndarray, weights: np.ndarray):
    final_step = model.steps[-1][0]
    model.fit(features, labels, **{f"{final_step}__sample_weight": weights})
    return model


def _source_split(metadata: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    if metadata["group"].nunique() < 3:
        raise ValueError("Need at least three WiFall person groups for a person-disjoint split")
    splitter = GroupShuffleSplit(n_splits=100, test_size=0.20, random_state=SEED)
    labels = metadata["label"].to_numpy()
    for train, validation in splitter.split(
        np.zeros(len(metadata)), labels, metadata["group"].to_numpy()
    ):
        if set(labels[train]) == set(LABELS) and set(labels[validation]) == set(LABELS):
            return train, validation
    raise ValueError("Could not split WiFall people with both labels in train and validation")


def _native_split(metadata: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, list[str]]:
    group_labels = metadata.groupby("group")["label"].nunique()
    if (group_labels > 1).any():
        raise ValueError("A native recording has multiple binary labels")
    labels_by_group = metadata.groupby("group")["label"].first()
    rng = np.random.RandomState(SEED)
    test_groups = []
    for label in LABELS:
        groups = sorted(labels_by_group[labels_by_group == label].index.tolist())
        if not groups:
            raise ValueError(f"No native recordings available for '{label}'")
        test_groups.append(groups[rng.randint(len(groups))])
    is_test = metadata["group"].isin(test_groups).to_numpy()
    train_indices = np.flatnonzero(~is_test)
    test_indices = np.flatnonzero(is_test)
    if set(metadata.iloc[test_indices]["label"]) != set(LABELS):
        raise ValueError("Held-out native recordings do not contain both binary labels")
    return train_indices, test_indices, test_groups


def run_evaluation(
    features: pd.DataFrame,
    metadata: pd.DataFrame,
    output_dir: Path,
) -> pd.DataFrame:
    """Train source-only, adapted, and eligible native-only models; save reports."""
    if features.empty or len(features) != len(metadata):
        raise ValueError("No usable windows were extracted")
    if not all(metadata[metadata["source"] == source]["label"].nunique() == 2
               for source in ("own", "wifall")):
        raise ValueError("Both still and motion windows are required from both sources")

    source_meta = metadata[metadata["source"] == "wifall"].reset_index()
    native_meta = metadata[metadata["source"] == "own"].reset_index()
    source_x = features.iloc[source_meta["index"]].to_numpy(dtype=np.float32)
    native_x = features.iloc[native_meta["index"]].to_numpy(dtype=np.float32)
    source_train, source_validation = _source_split(source_meta)
    native_train, native_test, heldout_groups = _native_split(native_meta)
    source_train_meta = source_meta.iloc[source_train].reset_index(drop=True)
    source_validation_meta = source_meta.iloc[source_validation].reset_index(drop=True)
    native_train_meta = native_meta.iloc[native_train].reset_index(drop=True)
    native_test_meta = native_meta.iloc[native_test].reset_index(drop=True)
    assert set(source_train_meta["group"]).isdisjoint(source_validation_meta["group"])
    assert set(native_train_meta["group"]).isdisjoint(native_test_meta["group"])

    source_x_train = source_x[source_train]
    source_y_train = source_train_meta["label"].to_numpy()
    source_x_validation = source_x[source_validation]
    source_y_validation = source_validation_meta["label"].to_numpy()
    native_x_train, native_y_train = native_x[native_train], native_train_meta["label"].to_numpy()
    native_x_test, native_y_test = native_x[native_test], native_test_meta["label"].to_numpy()
    source_weights = _group_sample_weights(source_train_meta)
    native_weights = (
        _group_sample_weights(native_train_meta) if len(native_train_meta) else np.array([])
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    predictions: list[dict] = []
    candidates: dict[tuple[str, str], object] = {}
    models = ("RandomForest", "GradientBoosting", "SVM-RBF", "LogisticRegression")
    for model_name in models:
        for variant in ("WiFall-only", "WiFall+ESP32", "ESP32-only"):
            if variant == "WiFall-only":
                train_x, train_y, weights = source_x_train, source_y_train, source_weights
            elif variant == "WiFall+ESP32":
                if not len(native_y_train):
                    rows.append({"model": model_name, "variant": variant,
                                 "status": "skipped: no native adaptation recordings"})
                    continue
                native_scaled_weights = native_weights * NATIVE_RELATIVE_WEIGHT * (
                    len(source_y_train) / len(native_y_train)
                )
                train_x = np.vstack((source_x_train, native_x_train))
                train_y = np.r_[source_y_train, native_y_train]
                weights = np.r_[source_weights, native_scaled_weights]
            else:
                if set(native_y_train) != set(LABELS):
                    rows.append({"model": model_name, "variant": variant,
                                 "status": "skipped: missing native training class"})
                    continue
                train_x, train_y, weights = native_x_train, native_y_train, native_weights

            estimator = _fit(build_model(model_name), train_x, train_y, weights)
            validation_prediction = estimator.predict(source_x_validation)
            test_prediction = estimator.predict(native_x_test)
            test_probability = estimator.predict_proba(native_x_test)
            class_positions = {label: index for index, label in enumerate(estimator.classes_)}
            rows.append({
                "model": model_name,
                "variant": variant,
                "status": "evaluated",
                "training_windows": len(train_y),
                "wifall_validation_accuracy": accuracy_score(
                    source_y_validation, validation_prediction
                ),
                "wifall_validation_balanced_accuracy": balanced_accuracy_score(
                    source_y_validation, validation_prediction
                ),
                "wifall_validation_macro_f1": f1_score(
                    source_y_validation, validation_prediction,
                    labels=LABELS, average="macro", zero_division=0,
                ),
                "native_test_accuracy": accuracy_score(native_y_test, test_prediction),
                "native_test_balanced_accuracy": balanced_accuracy_score(
                    native_y_test, test_prediction
                ),
                "native_test_macro_f1": f1_score(
                    native_y_test, test_prediction,
                    labels=LABELS, average="macro", zero_division=0,
                ),
                "native_still_recall": recall_score(
                    native_y_test, test_prediction, labels=["still"],
                    average="macro", zero_division=0,
                ),
                "native_motion_recall": recall_score(
                    native_y_test, test_prediction, labels=["motion"],
                    average="macro", zero_division=0,
                ),
            })
            candidates[(variant, model_name)] = estimator
            for row_index, (_, meta_row) in enumerate(native_test_meta.iterrows()):
                predictions.append({
                    "model": model_name,
                    "variant": variant,
                    "recording": meta_row["recording"],
                    "group": meta_row["group"],
                    "true": native_y_test[row_index],
                    "predicted": test_prediction[row_index],
                    "p_still": test_probability[row_index, class_positions["still"]],
                    "p_motion": test_probability[row_index, class_positions["motion"]],
                })

    results = pd.DataFrame(rows)
    results.to_csv(output_dir / "binary_transfer_results.csv", index=False)
    prediction_frame = pd.DataFrame(predictions)
    prediction_frame.to_csv(output_dir / "native_heldout_window_predictions.csv", index=False)

    hybrid = results[
        (results["variant"] == "WiFall+ESP32") & (results["status"] == "evaluated")
    ]
    if hybrid.empty:
        raise ValueError("No hybrid model could be trained from the native adaptation recordings")
    selected_row = hybrid.sort_values(
        ["wifall_validation_macro_f1", "model"], ascending=[False, True]
    ).iloc[0]
    selected_model = str(selected_row["model"])
    final_model = candidates[("WiFall+ESP32", selected_model)]
    joblib.dump({
        "model": final_model,
        "features": list(FEATURE_NAMES),
        "labels": list(LABELS),
        "model_probability_class_order": list(final_model.classes_),
        "sampling_hz": FS,
        "window_seconds": WINDOW_SECONDS,
        "stride_seconds": STRIDE_SECONDS,
        "selected_model": selected_model,
        "selection_metric": "WiFall person-disjoint validation macro F1",
        "source_training_people": sorted(source_train_meta["group"].unique().tolist()),
        "native_adaptation_recordings": sorted(native_train_meta["group"].unique().tolist()),
        "heldout_native_recordings": sorted(native_test_meta["group"].unique().tolist()),
        "warning": "Still/Motion transfer candidate; not a validated fall detector.",
    }, output_dir / "wifall_esp32_binary_candidate.joblib")

    inference_spec = {
        "labels": list(LABELS),
        "selected_model": selected_model,
        "model_probability_class_order": list(final_model.classes_),
        "selection_metric": "WiFall person-disjoint validation macro F1, not native test",
        "input_signal": "Per-packet ESP32 CSI IQ amplitude; local_timestamp in microseconds",
        "first_word": "Discard the first four raw IQ values when first_word is true",
        "sampling_hz": FS,
        "window_seconds": WINDOW_SECONDS,
        "stride_seconds": STRIDE_SECONDS,
        "feature_names_in_order": list(FEATURE_NAMES),
        "scaling": "Training-only StandardScaler packaged inside the model pipeline",
        "heldout_native_recordings": sorted(native_test_meta["group"].unique().tolist()),
        "native_adaptation_recordings": sorted(native_train_meta["group"].unique().tolist()),
        "warning": (
            "Binary still/motion does not distinguish falls from walking, jumping, "
            "or waving; native held-out coverage is limited."
        ),
    }
    (output_dir / "binary_inference_spec.json").write_text(
        json.dumps(inference_spec, indent=2), encoding="utf-8"
    )

    grouped = prediction_frame.groupby(["model", "variant", "group", "true"])[
        ["p_still", "p_motion"]
    ].mean().reset_index()
    grouped = grouped.rename(columns={"group": "recording"})
    grouped["predicted"] = np.where(
        grouped["p_motion"] >= grouped["p_still"], "motion", "still"
    )
    grouped.to_csv(output_dir / "native_heldout_recording_predictions.csv", index=False)
    report = classification_report(
        native_y_test,
        candidates[("WiFall+ESP32", selected_model)].predict(native_x_test),
        labels=LABELS,
        zero_division=0,
        output_dict=True,
    )
    (output_dir / "selected_native_test_report.json").write_text(
        json.dumps({
            "selected_model": selected_model,
            "heldout_recordings": heldout_groups,
            "classification_report": report,
            "confusion_matrix": confusion_matrix(
                native_y_test,
                candidates[("WiFall+ESP32", selected_model)].predict(native_x_test),
                labels=LABELS,
            ).tolist(),
            "warning": inference_spec["warning"],
        }, indent=2),
        encoding="utf-8",
    )
    return results


def _download_or_load(args: argparse.Namespace) -> tuple[list[dict], list[tuple[str, str]]]:
    own_records, skipped_native = _load_native_records(args.own_dir)
    if not own_records:
        raise FileNotFoundError(f"No labeled native recordings found under {args.own_dir}")
    _ensure_wifall(args.wifall_dir, args.download_wifall)
    wifall_records, skipped_wifall = _load_wifall_records(args.wifall_dir)
    if not wifall_records:
        raise ValueError(f"No valid person-labeled WiFall recordings found under {args.wifall_dir}")
    return own_records + wifall_records, skipped_native + skipped_wifall


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    repository_root = Path(__file__).resolve().parents[1]
    parser.add_argument("--own-dir", type=Path, default=repository_root / "data")
    parser.add_argument(
        "--wifall-dir", type=Path, default=repository_root / "data" / "external" / "wifall"
    )
    parser.add_argument(
        "--output-dir", type=Path, default=repository_root / "outputs" / "wifall_transfer"
    )
    parser.add_argument(
        "--download-wifall",
        action="store_true",
        help="download RS2002/WiFall from Hugging Face when no local CSV/archive is found",
    )
    args = parser.parse_args(argv)
    try:
        records, skipped = _download_or_load(args)
        features, metadata = build_feature_table(records)
        if features.empty:
            raise ValueError("No usable two-second feature windows were produced")
        args.output_dir.mkdir(parents=True, exist_ok=True)
        features.assign(
            source=metadata["source"], recording=metadata["recording"],
            person_or_recording_group=metadata["group"],
            activity=metadata["activity"], label=metadata["label"],
        ).to_csv(args.output_dir / "feature_windows.csv", index=False)
        inventory = (
            metadata.groupby(["source", "activity", "label"])
            .agg(windows=("activity", "size"), recordings=("recording", "nunique"),
                 groups=("group", "nunique"))
            .reset_index()
        )
        args.output_dir.mkdir(parents=True, exist_ok=True)
        inventory.to_csv(args.output_dir / "inventory.csv", index=False)
        results = run_evaluation(features, metadata, args.output_dir)
        print("Inventory:")
        print(inventory.to_string(index=False))
        print("\nModel results:")
        print(results.to_string(index=False))
        print(f"\nOutputs written to {args.output_dir.resolve()}")
        if skipped:
            print(f"\nSkipped {len(skipped)} recording file(s); details in skipped_files.csv")
            pd.DataFrame(skipped, columns=["file", "reason"]).to_csv(
                args.output_dir / "skipped_files.csv", index=False
            )
        print("\nThis binary Still/Motion experiment is not a fall detector.")
        return 0
    except (FileNotFoundError, RuntimeError, ValueError, OSError) as error:
        parser.error(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
