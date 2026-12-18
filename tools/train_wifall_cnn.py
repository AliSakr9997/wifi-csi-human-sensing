"""Train and evaluate a CSI CNN using only the public WiFall dataset."""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix, f1_score
from sklearn.model_selection import GroupShuffleSplit, LeaveOneGroupOut
from torch import nn
from torch.utils.data import DataLoader, TensorDataset, WeightedRandomSampler

from wifall_transfer import (
    FS,
    STRIDE_SAMPLES,
    WINDOW_SAMPLES,
    _ensure_wifall,
    _load_wifall_records,
)

ROOT = Path(__file__).resolve().parents[1]
WIFALL_DIR = ROOT / "data" / "external" / "wifall"
OUTPUT_DIR = ROOT / "outputs" / "wifall_cnn_evaluation"
REPORT_PATH = ROOT / "docs" / "wifall_cnn_evaluation.md"
LABELS = ("fall", "jump", "sit", "stand", "walk")
SEED = 42
MAX_EPOCHS = 60
PATIENCE = 9
BATCH_SIZE = 128


class CSIConvNet2D(nn.Module):
    """2D CNN for local time/subcarrier amplitude patterns."""

    def __init__(self, number_of_classes: int = len(LABELS)):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Conv2d(1, 16, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(16),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),
            nn.Conv2d(16, 32, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),
            nn.Conv2d(32, 64, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(64),
            nn.ReLU(inplace=True),
            nn.AdaptiveAvgPool2d((1, 1)),
        )
        self.classifier = nn.Sequential(
            nn.Flatten(),
            nn.Dropout(0.35),
            nn.Linear(64, 32),
            nn.ReLU(inplace=True),
            nn.Dropout(0.2),
            nn.Linear(32, number_of_classes),
        )

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        return self.classifier(self.encoder(inputs))


class TemporalResidualBlock(nn.Module):
    def __init__(self, channels: int, dilation: int):
        super().__init__()
        padding = 2 * dilation
        self.layers = nn.Sequential(
            nn.Conv1d(channels, channels, 5, padding=padding,
                      dilation=dilation, bias=False),
            nn.BatchNorm1d(channels),
            nn.ReLU(inplace=True),
            nn.Dropout(0.15),
            nn.Conv1d(channels, channels, 1, bias=False),
            nn.BatchNorm1d(channels),
        )
        self.activation = nn.ReLU(inplace=True)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        return self.activation(inputs + self.layers(inputs))


class CSIConvNet1D(nn.Module):
    """Temporal CNN treating subcarriers as input channels."""

    def __init__(self, number_of_classes: int = len(LABELS)):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Conv1d(52, 64, 7, padding=3, bias=False),
            nn.BatchNorm1d(64),
            nn.ReLU(inplace=True),
            TemporalResidualBlock(64, dilation=1),
            TemporalResidualBlock(64, dilation=2),
            nn.MaxPool1d(2),
            nn.Conv1d(64, 128, 5, padding=2, bias=False),
            nn.BatchNorm1d(128),
            nn.ReLU(inplace=True),
            TemporalResidualBlock(128, dilation=1),
            TemporalResidualBlock(128, dilation=2),
            nn.AdaptiveAvgPool1d(1),
        )
        self.classifier = nn.Sequential(
            nn.Flatten(),
            nn.Dropout(0.35),
            nn.Linear(128, 64),
            nn.ReLU(inplace=True),
            nn.Dropout(0.2),
            nn.Linear(64, number_of_classes),
        )

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        sequences = inputs.squeeze(1).transpose(1, 2)
        return self.classifier(self.encoder(sequences))


MODEL_FACTORIES = {
    "cnn_2d": CSIConvNet2D,
    "cnn_temporal_1d": CSIConvNet1D,
}


def build_windows(records: list[dict]) -> tuple[np.ndarray, np.ndarray, np.ndarray, pd.DataFrame]:
    windows, labels, people, metadata = [], [], [], []
    skipped_windows = 0
    widths = {int(record["subcarriers"]) for record in records}
    if widths != {52}:
        raise ValueError(f"Expected 52 WiFall subcarriers, found {sorted(widths)}")

    label_to_index = {label: index for index, label in enumerate(LABELS)}
    for record in records:
        activity = str(record["activity"])
        if activity not in label_to_index:
            continue
        amplitudes = np.asarray(record["amplitudes"], dtype=np.float32)
        if amplitudes.ndim != 2 or amplitudes.shape[1] != 52:
            raise ValueError(f"Unexpected CSI amplitude shape: {amplitudes.shape}")
        for start in range(0, len(amplitudes) - WINDOW_SAMPLES + 1, STRIDE_SAMPLES):
            window = amplitudes[start : start + WINDOW_SAMPLES]
            if not np.isfinite(window).all() or np.any(window < 0):
                skipped_windows += 1
                continue
            if np.all(window == 0) or not np.isfinite(np.log1p(window)).all():
                skipped_windows += 1
                continue
            windows.append(window)
            labels.append(label_to_index[activity])
            people.append(str(record["group"]))
            metadata.append({
                "person": str(record["group"]),
                "activity": activity,
                "recording": str(record["recording"]),
                "window_start_sample": start,
            })

    if not windows:
        raise ValueError("No valid WiFall windows were produced")
    return (
        np.stack(windows).astype(np.float32),
        np.asarray(labels, dtype=np.int64),
        np.asarray(people, dtype=str),
        pd.DataFrame(metadata).assign(rejected_windows=skipped_windows),
    )


def _group_class_weights(labels: np.ndarray, people: np.ndarray) -> np.ndarray:
    metadata = pd.DataFrame({"person": people, "label": labels})
    counts = metadata.groupby(["person", "label"])["label"].transform("size")
    weights = (1.0 / counts.to_numpy(dtype=np.float64))
    return weights / weights.sum()


def normalize_windows(
    windows: np.ndarray,
    fit_indices: np.ndarray,
    labels: np.ndarray,
    people: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Log, remove each window's static subcarrier baseline, then fit train-only scale."""
    logged = np.log1p(np.maximum(windows, 0.0))
    centered = logged - np.median(logged, axis=1, keepdims=True)
    train_weights = _group_class_weights(labels[fit_indices], people[fit_indices])
    fit_windows = centered[fit_indices]
    means = np.average(fit_windows.mean(axis=1), axis=0, weights=train_weights)
    variances = np.average(
        ((fit_windows - means[None, None, :]) ** 2).mean(axis=1),
        axis=0,
        weights=train_weights,
    )
    scales = np.sqrt(np.maximum(variances, 1e-6)).astype(np.float32)
    normalized = ((centered - means[None, None, :]) / scales[None, None, :])
    normalized = np.clip(normalized, -8.0, 8.0).astype(np.float32)
    return normalized[:, None, :, :], means.astype(np.float32), scales


def _validation_split(
    labels: np.ndarray, people: np.ndarray, train_indices: np.ndarray, seed: int,
) -> tuple[np.ndarray, np.ndarray, str]:
    groups = people[train_indices]
    local_labels = labels[train_indices]
    expected = set(np.unique(labels))
    splitter = GroupShuffleSplit(
        n_splits=100, test_size=1 / len(np.unique(groups)), random_state=seed
    )
    for fit_local, val_local in splitter.split(
        np.zeros(len(train_indices)), local_labels, groups
    ):
        if (
            set(local_labels[fit_local]) == expected
            and set(local_labels[val_local]) == expected
        ):
            fit_indices = train_indices[fit_local]
            val_indices = train_indices[val_local]
            if set(people[fit_indices]).isdisjoint(people[val_indices]):
                return fit_indices, val_indices, str(people[val_indices][0])
    raise ValueError("Could not reserve a person-disjoint validation group with all actions")


def _scores(true: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    labels = np.arange(len(LABELS))
    return {
        "accuracy": float(accuracy_score(true, predicted)),
        "balanced_accuracy": float(
            balanced_accuracy_score(true, predicted)
        ),
        "macro_f1": float(
            f1_score(true, predicted, labels=labels, average="macro", zero_division=0)
        ),
    }


def _outer_splits(
    windows: np.ndarray, labels: np.ndarray, people: np.ndarray,
) -> list[tuple[np.ndarray, np.ndarray]]:
    folds = list(LeaveOneGroupOut().split(windows, labels, people))
    expected = set(range(len(LABELS)))
    if len(folds) != len(np.unique(people)):
        raise ValueError("Expected exactly one held-out fold per WiFall participant")
    for train, test in folds:
        if set(labels[train]) != expected or set(labels[test]) != expected:
            raise ValueError("A WiFall participant fold is missing one or more actions")
        if not set(people[train]).isdisjoint(people[test]):
            raise ValueError("Participant leakage detected in outer evaluation")
    return folds


def _loader(
    windows: np.ndarray,
    labels: np.ndarray,
    indices: np.ndarray,
    people: np.ndarray,
    shuffle_weighted: bool,
) -> DataLoader:
    inputs = torch.from_numpy(windows[indices])
    targets = torch.from_numpy(labels[indices])
    dataset = TensorDataset(inputs, targets)
    if shuffle_weighted:
        sample_weights = torch.as_tensor(
            _group_class_weights(labels[indices], people[indices]),
            dtype=torch.double,
        )
        sampler = WeightedRandomSampler(
            sample_weights, num_samples=len(indices), replacement=True
        )
        return DataLoader(dataset, batch_size=BATCH_SIZE, sampler=sampler)
    return DataLoader(dataset, batch_size=BATCH_SIZE, shuffle=False)


def _train_fold(
    normalized: np.ndarray,
    labels: np.ndarray,
    people: np.ndarray,
    fit_indices: np.ndarray,
    validation_indices: np.ndarray,
    model_name: str,
    seed: int,
    device: torch.device,
) -> tuple[nn.Module, int, float]:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    model = MODEL_FACTORIES[model_name]().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=8e-4, weight_decay=1e-4)
    criterion = nn.CrossEntropyLoss()
    train_loader = _loader(normalized, labels, fit_indices, people, True)
    validation_loader = _loader(normalized, labels, validation_indices, people, False)
    best_state = None
    best_score = -1.0
    best_epoch = 0
    stale_epochs = 0

    for epoch in range(1, MAX_EPOCHS + 1):
        model.train()
        for inputs, targets in train_loader:
            inputs, targets = inputs.to(device), targets.to(device)
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(model(inputs), targets)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), max_norm=2.0)
            optimizer.step()

        model.eval()
        val_true, val_pred = [], []
        with torch.no_grad():
            for inputs, targets in validation_loader:
                logits = model(inputs.to(device))
                val_pred.extend(logits.argmax(dim=1).cpu().numpy())
                val_true.extend(targets.numpy())
        validation_score = _scores(np.asarray(val_true), np.asarray(val_pred))
        score = validation_score["macro_f1"]
        if score > best_score:
            best_score = score
            best_epoch = epoch
            best_state = {
                name: value.detach().cpu().clone()
                for name, value in model.state_dict().items()
            }
            stale_epochs = 0
        else:
            stale_epochs += 1
            if stale_epochs >= PATIENCE:
                break

    if best_state is None:
        raise RuntimeError("CNN training did not produce a validation checkpoint")
    model.load_state_dict(best_state)
    return model, best_epoch, best_score


def evaluate(
    raw_windows: np.ndarray,
    labels: np.ndarray,
    people: np.ndarray,
    device: torch.device,
) -> tuple[pd.DataFrame, pd.DataFrame, dict, dict]:
    folds = _outer_splits(raw_windows, labels, people)

    predictions = np.full(labels.shape, -1, dtype=np.int64)
    rows = []
    normalization = []
    for fold_number, (train, test) in enumerate(folds, start=1):
        fit, validation, validation_person = _validation_split(
            labels, people, train, SEED + fold_number
        )
        normalized, mean, scale = normalize_windows(raw_windows, fit, labels, people)
        candidates = []
        for model_name in MODEL_FACTORIES:
            candidate_model, best_epoch, val_macro_f1 = _train_fold(
                normalized, labels, people, fit, validation, model_name,
                SEED + fold_number, device,
            )
            candidates.append((val_macro_f1, model_name, best_epoch, candidate_model))
        val_macro_f1, model_name, best_epoch, model = max(
            candidates, key=lambda item: (item[0], item[1])
        )
        test_loader = _loader(normalized, labels, test, people, False)
        model.eval()
        test_predictions = []
        with torch.no_grad():
            for inputs, _ in test_loader:
                logits = model(inputs.to(device))
                test_predictions.extend(logits.argmax(dim=1).cpu().numpy())
        predictions[test] = np.asarray(test_predictions, dtype=np.int64)
        fold_scores = _scores(labels[test], predictions[test])
        rows.append({
            "fold": fold_number,
            "test_person": str(people[test][0]),
            "validation_person": validation_person,
            "train_people": len(np.unique(people[train])),
            "test_windows": len(test),
            "selected_architecture": model_name,
            "best_epoch": best_epoch,
            "validation_macro_f1": val_macro_f1,
            **fold_scores,
        })
        normalization.append((mean, scale, best_epoch))

    if np.any(predictions < 0):
        raise RuntimeError("Some WiFall windows did not receive an out-of-fold prediction")

    class_rows = []
    for class_index, label in enumerate(LABELS):
        class_mask = labels == class_index
        group_recalls = [
            float(np.mean(predictions[(people == person) & class_mask] == class_index))
            for person in np.unique(people[class_mask])
        ]
        class_rows.append({
            "activity": label,
            "windows": int(class_mask.sum()),
            "people": int(np.unique(people[class_mask]).size),
            "pooled_recall": float(np.mean(predictions[class_mask] == class_index)),
            "mean_person_recall": float(np.mean(group_recalls)),
        })

    summary = {
        "dataset": "RS2002/WiFall only",
        "windows": int(len(labels)),
        "people": int(np.unique(people).size),
        "classes": list(LABELS),
        "window_seconds": WINDOW_SAMPLES / FS,
        "stride_seconds": STRIDE_SAMPLES / FS,
        "sampling_hz": FS,
        "subcarriers": int(raw_windows.shape[-1]),
        "pooled_out_of_fold": _scores(labels, predictions),
        "mean_person_accuracy": float(pd.DataFrame(rows)["accuracy"].mean()),
        "std_person_accuracy": float(pd.DataFrame(rows)["accuracy"].std(ddof=1)),
        "mean_person_balanced_accuracy": float(
            pd.DataFrame(rows)["balanced_accuracy"].mean()
        ),
        "mean_person_macro_f1": float(pd.DataFrame(rows)["macro_f1"].mean()),
        "balanced_chance": 1.0 / len(LABELS),
        "majority_accuracy_baseline": float(
            pd.Series(labels).value_counts(normalize=True).max()
        ),
        "architecture_selection_counts": pd.DataFrame(rows)[
            "selected_architecture"
        ].value_counts().to_dict(),
        "non_overlapping_people": True,
        "model_selection": (
            "2D CNN vs temporal residual 1D CNN; chosen per fold by "
            "person-disjoint validation macro-F1"
        ),
        "median_best_epoch": int(np.median([item[2] for item in normalization])),
    }
    confusion = confusion_matrix(labels, predictions, labels=np.arange(len(LABELS)))
    artifacts = {
        "predictions": predictions,
        "normalization": normalization,
        "confusion_matrix": confusion,
    }
    return pd.DataFrame(rows), pd.DataFrame(class_rows), summary, artifacts


def train_final_model(
    raw_windows: np.ndarray,
    labels: np.ndarray,
    people: np.ndarray,
    epochs: int,
    model_name: str,
    device: torch.device,
) -> dict:
    """Fit a research checkpoint on all WiFall people after cross-validation."""
    indices = np.arange(len(labels))
    normalized, mean, scale = normalize_windows(raw_windows, indices, labels, people)
    random.seed(SEED)
    np.random.seed(SEED)
    torch.manual_seed(SEED)
    model = MODEL_FACTORIES[model_name]().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=8e-4, weight_decay=1e-4)
    criterion = nn.CrossEntropyLoss()
    loader = _loader(normalized, labels, indices, people, True)
    for _ in range(epochs):
        model.train()
        for inputs, targets in loader:
            inputs, targets = inputs.to(device), targets.to(device)
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(model(inputs), targets)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), max_norm=2.0)
            optimizer.step()
    return {
        "state_dict": {
            name: value.detach().cpu()
            for name, value in model.state_dict().items()
        },
        "normalization_mean": mean,
        "normalization_scale": scale,
        "labels": list(LABELS),
        "sampling_hz": FS,
        "window_samples": WINDOW_SAMPLES,
        "stride_samples": STRIDE_SAMPLES,
        "input_shape": [1, WINDOW_SAMPLES, raw_windows.shape[-1]],
        "architecture": model_name,
        "training_dataset": "RS2002/WiFall",
        "training_people": sorted(np.unique(people).tolist()),
        "epochs": epochs,
        "warning": "Research checkpoint only; not validated on router-to-ESP32-S3 CSI.",
    }


def _write_report(
    summary: dict, class_results: pd.DataFrame,
    skipped: list[tuple[str, str]], rejected_windows: int,
) -> str:
    pooled = summary["pooled_out_of_fold"]
    lines = [
        "# WiFall-only deep-learning evaluation",
        "",
        "This experiment reads only the public WiFall dataset. It does not open",
        "in-house recordings or mixed-source feature tables.",
        "",
        "## Result",
        "",
        "| Metric | WiFall-only CNN |",
        "|---|---:|",
        f"| Pooled leave-one-person-out accuracy | {pooled['accuracy']:.1%} |",
        f"| Pooled leave-one-person-out balanced accuracy | {pooled['balanced_accuracy']:.1%} |",
        f"| Balanced chance | {summary['balanced_chance']:.1%} |",
        f"| Majority-class accuracy reference | {summary['majority_accuracy_baseline']:.1%} |",
        f"| Pooled macro-F1 | {pooled['macro_f1']:.3f} |",
        f"| Mean per-person balanced accuracy | {summary['mean_person_balanced_accuracy']:.1%} |",
        f"| Mean per-person macro-F1 | {summary['mean_person_macro_f1']:.3f} |",
        f"| OOF windows / participants | {summary['windows']} / {summary['people']} |",
        "",
        "## Per-action performance",
        "",
        "| Activity | Windows | Participants | Pooled recall | Mean participant recall |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in class_results.itertuples():
        lines.append(
            f"| {row.activity} | {row.windows} | {row.people} | "
            f"{row.pooled_recall:.1%} | {row.mean_person_recall:.1%} |"
        )
    lines.extend([
        "",
        "## Preprocessing and evaluation",
        "",
        "- Only labeled WiFall recordings are loaded from `data/external/wifall/`.",
        "  Malformed IQ rows, invalid first-word payloads, packet-loss markers,",
        "  timestamp resets, and long packet gaps are handled by the shared WiFall",
        "  reader; continuous segments are resampled to 50 Hz.",
        "- CSI magnitude is converted with `log1p`, each window's per-subcarrier",
        "  temporal median is removed, and per-subcarrier scaling is fit on the",
        "  training people only. 2-second windows use a 1-second stride.",
        f"- {len(skipped)} raw recording files were skipped by the reader; "
        f"{rejected_windows} invalid windows were rejected by the window cleaner.",
        "- Input is a 2D tensor of 100 time samples by 52 subcarriers. A 2D CNN",
        "  and a temporal residual 1D CNN are compared using training-only",
        "  participant validation.",
        "- Each outer fold selects one architecture using validation macro-F1;",
        "  the untouched test participant is evaluated only after selection.",
        "- Outer evaluation is leave-one-person-out across all ten participants.",
        "  Overlapping windows from a person never cross train/test; each person",
        "  serves as the held-out test participant once.",
        "",
        "## Interpretation and dataset decision",
        "",
        "The CNN is considered a useful WiFall research model only if its per-action",
        "and per-person metrics are acceptable for the intended purpose; overall",
        "accuracy alone is insufficient. WiFall contains fall, jump, sit, stand,",
        "and walk, but no empty-room label. Its transmitter/receiver setup is not",
        "the project's planned consumer-router-to-ESP32-S3 radio link.",
        "",
        "Therefore WiFall is the best available public dataset for experimenting",
        "with those five motion actions, but it is not the final dataset for the",
        "project. Use labeled captures from the actual router-emitter/ESP32-S3-",
        "receiver setup as the primary project dataset and final evaluation.",
        "Do not treat this WiFall-only result as proof of performance on that link.",
        "",
        "## Reproduction",
        "",
        "```powershell",
        "python tools/train_wifall_cnn.py",
        "python tools/test_wifall_cnn.py",
        "```",
        "",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args(argv)
    torch.set_num_threads(min(4, torch.get_num_threads()))
    _ensure_wifall(WIFALL_DIR, download=False)
    records, skipped = _load_wifall_records(WIFALL_DIR)
    if not records:
        parser.error(f"No valid labeled WiFall records found in {args.wifall_dir}")
    raw_windows, labels, people, metadata = build_windows(records)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    fold_results, class_results, summary, artifacts = evaluate(
        raw_windows, labels, people, device
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    metadata.to_csv(args.output_dir / "window_manifest.csv", index=False)
    pd.DataFrame(skipped, columns=["file", "reason"]).to_csv(
        args.output_dir / "skipped_recordings.csv", index=False
    )
    class_results.to_csv(args.output_dir / "class_metrics.csv", index=False)
    fold_results.to_csv(args.output_dir / "participant_metrics.csv", index=False)
    np.savez_compressed(
        args.output_dir / "out_of_fold_predictions.npz",
        labels=labels,
        predictions=artifacts["predictions"],
        people=people,
        confusion_matrix=artifacts["confusion_matrix"],
    )
    summary["device"] = str(device)
    summary["skipped_recordings"] = len(skipped)
    summary["rejected_windows"] = int(metadata["rejected_windows"].iloc[0])
    selected_architecture = max(
        summary["architecture_selection_counts"],
        key=summary["architecture_selection_counts"].get,
    )
    checkpoint = train_final_model(
        raw_windows, labels, people, summary["median_best_epoch"],
        selected_architecture, device,
    )
    torch.save(checkpoint, args.output_dir / "wifall_cnn_research_model.pt")
    (args.output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    REPORT_PATH.write_text(
        _write_report(
            summary, class_results, skipped,
            summary["rejected_windows"],
        ),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2))
    print(f"Report: {REPORT_PATH}")
    print(f"Research checkpoint: {args.output_dir / 'wifall_cnn_research_model.pt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
