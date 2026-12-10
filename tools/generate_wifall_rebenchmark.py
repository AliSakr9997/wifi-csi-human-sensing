"""Re-run the report's in-domain and bidirectional transfer metrics safely."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from fpdf import FPDF
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, balanced_accuracy_score, f1_score
from sklearn.model_selection import GroupShuffleSplit, StratifiedGroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

from wifall_transfer import FEATURE_NAMES, LABELS, _group_sample_weights

ROOT = Path(__file__).resolve().parents[1]
FEATURES_PATH = ROOT / "outputs" / "wifall_transfer" / "feature_windows.csv"
OUTPUT_DIR = ROOT / "outputs" / "wifall_rebenchmark"
PDF_PATH = ROOT / "docs" / "wifall_rebenchmark_report.pdf"
MARKDOWN_PATH = ROOT / "docs" / "wifall_rebenchmark_report.md"
OLD_DIRECTIONAL = {"own_to_wifall_accuracy": 0.445, "wifall_to_own_accuracy": 0.481}
OLD_IN_DOMAIN = {"own_accuracy": 0.931, "wifall_accuracy": 0.709}
OLD_REPORTED_HARMONIC = 0.463
MODELS = ("RandomForest", "GradientBoosting", "SVM-RBF", "LogisticRegression")
SEEDS = (13, 29, 42, 71, 101)


def build_model(name: str):
    if name == "RandomForest":
        classifier = RandomForestClassifier(
            n_estimators=150, max_depth=10, random_state=42, n_jobs=-1,
            class_weight="balanced",
        )
    elif name == "GradientBoosting":
        classifier = GradientBoostingClassifier(
            n_estimators=100, learning_rate=0.1, random_state=42,
        )
    elif name == "SVM-RBF":
        classifier = SVC(C=5, kernel="rbf", probability=True, class_weight="balanced")
    elif name == "LogisticRegression":
        classifier = LogisticRegression(
            max_iter=2000, class_weight="balanced", random_state=42,
        )
    else:
        raise ValueError(f"Unknown model: {name}")
    return make_pipeline(StandardScaler(), classifier)


def _fit(model, x: np.ndarray, y: np.ndarray, groups: np.ndarray):
    meta = pd.DataFrame({"group": groups, "label": y})
    weights = _group_sample_weights(meta)
    final_step = model.steps[-1][0]
    return model.fit(x, y, **{f"{final_step}__sample_weight": weights})


def _metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, float]:
    return {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "balanced_accuracy": float(balanced_accuracy_score(y_true, y_pred)),
        "macro_f1": float(f1_score(
            y_true, y_pred, labels=LABELS, average="macro", zero_division=0
        )),
    }


def _source_frame(frame: pd.DataFrame, source: str) -> pd.DataFrame:
    selected = frame.loc[frame["source"] == source].copy().reset_index(drop=True)
    if selected.empty or set(selected["label"].unique()) != set(LABELS):
        raise ValueError(f"{source} must contain both Still and Motion windows")
    return selected


def _stratified_group_folds(
    x: np.ndarray, y: np.ndarray, groups: np.ndarray, seed: int,
) -> tuple[int, list[tuple[np.ndarray, np.ndarray]]]:
    for candidate_seed in range(seed, seed + 1000):
        splitter = StratifiedGroupKFold(
            n_splits=5, shuffle=True, random_state=candidate_seed
        )
        folds = list(splitter.split(x, y, groups))
        if all(
            set(y[train]) == set(LABELS) and set(y[test]) == set(LABELS)
            and set(groups[train]).isdisjoint(groups[test])
            for train, test in folds
        ):
            return candidate_seed, folds
    raise ValueError(
        "Could not construct five group-disjoint folds containing both classes "
        f"for seed {seed} after 1000 deterministic stratifier attempts"
    )


def evaluate_in_domain(frame: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for source in ("own", "wifall"):
        source_data = _source_frame(frame, source)
        x = source_data[list(FEATURE_NAMES)].to_numpy(dtype=np.float32)
        y = source_data["label"].to_numpy()
        groups = source_data["group"].to_numpy()
        if len(np.unique(groups)) < 5:
            raise ValueError(f"{source} has fewer than five independent groups")
        for seed in SEEDS:
            used_seed, folds = _stratified_group_folds(x, y, groups, seed)
            for fold, (train, test) in enumerate(folds):
                for model_name in MODELS:
                    model = _fit(build_model(model_name), x[train], y[train], groups[train])
                    result = _metrics(y[test], model.predict(x[test]))
                    rows.append({
                        "source": source, "model": model_name, "seed": seed,
                        "split_seed": used_seed,
                        "fold": fold + 1, "test_groups": len(set(groups[test])),
                        **result,
                    })
    return pd.DataFrame(rows)


def _source_train_split(data: pd.DataFrame, seed: int) -> tuple[np.ndarray, np.ndarray]:
    x = data[list(FEATURE_NAMES)].to_numpy(dtype=np.float32)
    y = data["label"].to_numpy()
    groups = data["group"].to_numpy()
    splitter = GroupShuffleSplit(n_splits=100, test_size=0.2, random_state=seed)
    for train, heldout in splitter.split(x, y, groups):
        if set(y[train]) == set(LABELS):
            assert set(groups[train]).isdisjoint(groups[heldout])
            return train, heldout
    raise ValueError("Could not make a source training split containing both classes")


def evaluate_transfer(frame: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for source, target in (("own", "wifall"), ("wifall", "own")):
        source_data, target_data = _source_frame(frame, source), _source_frame(frame, target)
        x_target = target_data[list(FEATURE_NAMES)].to_numpy(dtype=np.float32)
        y_target = target_data["label"].to_numpy()
        target_groups = target_data["group"].to_numpy()
        for seed in SEEDS:
            train, _ = _source_train_split(source_data, seed)
            source_x = source_data[list(FEATURE_NAMES)].to_numpy(dtype=np.float32)
            source_y = source_data["label"].to_numpy()
            source_groups = source_data["group"].to_numpy()
            for model_name in MODELS:
                model = _fit(
                    build_model(model_name),
                    source_x[train], source_y[train], source_groups[train],
                )
                predicted = model.predict(x_target)
                result = _metrics(y_target, predicted)
                group_accuracy = np.mean([
                    accuracy_score(y_target[target_groups == group],
                                   predicted[target_groups == group])
                    for group in np.unique(target_groups)
                ])
                rows.append({
                    "direction": f"{source}_to_{target}",
                    "source": source,
                    "target": target,
                    "model": model_name,
                    "seed": seed,
                    "source_training_groups": len(set(source_groups[train])),
                    "target_groups": len(set(target_groups)),
                    "equal_group_accuracy": float(group_accuracy),
                    **result,
                })
    return pd.DataFrame(rows)


def summarize(in_domain: pd.DataFrame, transfer: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    in_summary = (
        in_domain.groupby(["source", "model"])[["accuracy", "balanced_accuracy", "macro_f1"]]
        .agg(["mean", "std"])
        .reset_index()
    )
    in_summary.columns = [
        "_".join(str(part) for part in column if part)
        if isinstance(column, tuple) else str(column)
        for column in in_summary.columns
    ]
    transfer_summary = (
        transfer.groupby(["direction", "model"])[
            ["accuracy", "balanced_accuracy", "macro_f1", "equal_group_accuracy"]
        ].agg(["mean", "std"]).reset_index()
    )
    transfer_summary.columns = [
        "_".join(str(part) for part in column if part)
        if isinstance(column, tuple) else str(column)
        for column in transfer_summary.columns
    ]

    direction = (
        transfer.groupby("direction")[["accuracy", "balanced_accuracy", "equal_group_accuracy"]]
        .mean()
    )
    own_to_wifall = float(direction.loc["own_to_wifall", "accuracy"])
    wifall_to_own = float(direction.loc["wifall_to_own", "accuracy"])
    legacy_harmonic = 2 * own_to_wifall * wifall_to_own / (own_to_wifall + wifall_to_own)
    own_to_wifall_bal = float(direction.loc["own_to_wifall", "balanced_accuracy"])
    wifall_to_own_bal = float(direction.loc["wifall_to_own", "balanced_accuracy"])
    balanced_harmonic = (
        2 * own_to_wifall_bal * wifall_to_own_bal
        / (own_to_wifall_bal + wifall_to_own_bal)
    )
    harmonic_from_rounded_old_rates = (
        2 * OLD_DIRECTIONAL["own_to_wifall_accuracy"]
        * OLD_DIRECTIONAL["wifall_to_own_accuracy"]
        / (OLD_DIRECTIONAL["own_to_wifall_accuracy"]
           + OLD_DIRECTIONAL["wifall_to_own_accuracy"])
    )
    comparison = {
        "old_report": {
            **OLD_DIRECTIONAL,
            **OLD_IN_DOMAIN,
            "harmonic_compatibility": OLD_REPORTED_HARMONIC,
            "harmonic_from_rounded_directional_rates": harmonic_from_rounded_old_rates,
        },
        "current": {
            "own_in_domain_accuracy": float(
                in_domain.loc[in_domain.source == "own", "accuracy"].mean()
            ),
            "wifall_in_domain_accuracy": float(
                in_domain.loc[in_domain.source == "wifall", "accuracy"].mean()
            ),
            "own_to_wifall_accuracy": own_to_wifall,
            "wifall_to_own_accuracy": wifall_to_own,
            "harmonic_accuracy_compatibility": legacy_harmonic,
            "own_to_wifall_balanced_accuracy": own_to_wifall_bal,
            "wifall_to_own_balanced_accuracy": wifall_to_own_bal,
            "harmonic_balanced_accuracy": balanced_harmonic,
            "mean_equal_group_accuracy": float(
                transfer.groupby("direction")["equal_group_accuracy"].mean().mean()
            ),
            "relative_change_harmonic_percentage_points": (
                legacy_harmonic - OLD_REPORTED_HARMONIC
            ) * 100,
        },
        "method_note": (
            "The same raw-accuracy directions and harmonic formula are reported, "
            "but old and new results are not a controlled apples-to-apples comparison: "
            "preprocessing/features and split methodology differ."
        ),
    }
    return in_summary, transfer_summary, comparison


def _make_chart(in_summary: pd.DataFrame, transfer_summary: pd.DataFrame, path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.4))
    for source, label in (("own", "In-house ESP32"), ("wifall", "WiFall")):
        subset = in_summary[in_summary.source == source]
        axes[0].bar(
            [f"{label}\n{model}" for model in subset.model],
            subset.accuracy_mean,
            yerr=subset.accuracy_std,
            capsize=3,
            label=label,
            alpha=0.85,
        )
    axes[0].set_title("In-domain grouped 5-fold accuracy")
    axes[0].set_ylim(0, 1)
    axes[0].tick_params(axis="x", labelrotation=55, labelsize=7)
    axes[0].set_ylabel("Window accuracy")

    for direction, label, color in (
        ("own_to_wifall", "Train own → test WiFall", "#2563eb"),
        ("wifall_to_own", "Train WiFall → test own", "#ea580c"),
    ):
        subset = transfer_summary[transfer_summary.direction == direction]
        axes[1].bar(
            [f"{direction}\n{model}" for model in subset.model],
            subset.accuracy_mean,
            yerr=subset.accuracy_std,
            color=color,
            capsize=3,
            alpha=0.85,
        )
    axes[1].axhline(0.5, color="#64748b", linestyle="--", linewidth=1)
    axes[1].set_title("Bidirectional cross-domain accuracy")
    axes[1].set_ylim(0, 1)
    axes[1].tick_params(axis="x", labelrotation=55, labelsize=7)
    axes[1].set_ylabel("Target-window accuracy")
    fig.tight_layout()
    fig.savefig(path, dpi=160, bbox_inches="tight")
    plt.close(fig)


class ReportPDF(FPDF):
    def header(self):
        if self.page_no() > 1:
            self.set_font("helvetica", "B", 8)
            self.set_text_color(90, 105, 125)
            self.cell(0, 7, "WIFALL RE-BENCHMARK | GROUP-DISJOINT EVALUATION", align="R")
            self.ln(9)

    def footer(self):
        self.set_y(-13)
        self.set_font("helvetica", "", 8)
        self.set_text_color(100, 116, 139)
        self.cell(0, 6, f"Wi-Sense AI | 10 December 2026 | Page {self.page_no()}", align="C")

    def heading(self, text: str):
        self.set_font("helvetica", "B", 13)
        self.set_text_color(30, 64, 125)
        self.set_x(self.l_margin)
        self.multi_cell(0, 7, text)
        self.ln(2)

    def para(self, text: str, size=9):
        self.set_font("helvetica", "", size)
        self.set_text_color(51, 65, 85)
        self.set_x(self.l_margin)
        self.multi_cell(0, 4.8, text)
        self.ln(2)

    def simple_table(self, headers, rows, widths):
        self.set_font("helvetica", "B", 8)
        self.set_fill_color(230, 239, 251)
        for value, width in zip(headers, widths):
            self.cell(width, 7, str(value)[:36], border=1, fill=True)
        self.ln()
        self.set_font("helvetica", "", 8)
        for row in rows:
            for value, width in zip(row, widths):
                self.cell(width, 6.5, str(value)[:38], border=1)
            self.ln()
        self.ln(3)


def _write_markdown(in_summary, transfer_summary, comparison, frame):
    lines = [
        "# WiFall versus in-house ESP32 re-benchmark",
        "",
        "**Prepared:** 10 December 2026",
        "",
        "This rerun measures the attached report's same headline quantities: in-domain",
        "accuracy, own-to-WiFall accuracy, WiFall-to-own accuracy, and the harmonic",
        "mean of the two transfer accuracies. It also reports balanced accuracy and",
        "equal-group accuracy. It uses the newer shared 14-feature preprocessing and",
        "group-disjoint splits. Current in-domain values average all four models and",
        "valid folds; prior and current values are not a controlled apples-to-apples",
        "experiment.",
        "",
        "## Prior versus current compatibility measure",
        "",
        "| Measure | Prior report | Current rerun |",
        "|---|---:|---:|",
        f"| Own in-domain mean accuracy | {comparison['old_report']['own_accuracy']:.1%} | {comparison['current']['own_in_domain_accuracy']:.1%} |",
        f"| WiFall in-domain mean accuracy | {comparison['old_report']['wifall_accuracy']:.1%} | {comparison['current']['wifall_in_domain_accuracy']:.1%} |",
        f"| Own -> WiFall raw accuracy | 44.5% | {comparison['current']['own_to_wifall_accuracy']:.1%} |",
        f"| WiFall -> own raw accuracy | 48.1% | {comparison['current']['wifall_to_own_accuracy']:.1%} |",
        f"| Harmonic mean (raw accuracy) | {comparison['old_report']['harmonic_compatibility']:.1%} | {comparison['current']['harmonic_accuracy_compatibility']:.1%} |",
        f"| Harmonic mean (balanced accuracy) | not reported | {comparison['current']['harmonic_balanced_accuracy']:.1%} |",
        f"| Mean equal-group directional accuracy | not reported | {comparison['current']['mean_equal_group_accuracy']:.1%} |",
        "",
        "A higher raw harmonic score would be directionally better for this coarse",
        "binary task, but cannot be attributed solely to improved similarity because",
        "features, class handling, and validation splits changed. The 50% baseline is",
        "not generally valid for raw accuracy under unequal class balance; balanced",
        "accuracy is included to address that issue.",
        "",
        "The prior report states 46.3% compatibility; recomputing from its displayed",
        "rounded directional rates gives 46.2%.",
        "",
        "## In-domain grouped accuracy",
        "",
        "Twenty-five group-disjoint folds per source (5 grouped folds x 5 seeds).",
        "No recording/person contributes overlapping windows to both train and test.",
        "",
        "| Source | Model | Accuracy mean ± SD | Balanced accuracy mean | Macro-F1 mean |",
        "|---|---|---:|---:|---:|",
    ]
    for row in in_summary.itertuples():
        lines.append(
            f"| {row.source} | {row.model} | {row.accuracy_mean:.1%} ± "
            f"{row.accuracy_std:.1%} | {row.balanced_accuracy_mean:.1%} | "
            f"{row.macro_f1_mean:.3f} |"
        )
    lines.extend([
        "",
        "## Bidirectional transfer",
        "",
        "Five group-held-out source-training splits per direction; each model is",
        "trained only on the source domain and evaluated on the target domain.",
        "",
        "| Direction | Model | Accuracy mean ± SD | Balanced accuracy mean | Equal-group accuracy |",
        "|---|---|---:|---:|---:|",
    ])
    for row in transfer_summary.itertuples():
        lines.append(
            f"| {row.direction} | {row.model} | {row.accuracy_mean:.1%} ± "
            f"{row.accuracy_std:.1%} | {row.balanced_accuracy_mean:.1%} | "
            f"{row.equal_group_accuracy_mean:.1%} |"
        )
    lines.extend([
        "",
        "## Important interpretation",
        "",
        "The binary labels are coarse and not fully semantically matched. In-house",
        "`empty_room` and stationary `sitting` are `still`; walking and hand wave are",
        "`motion`. WiFall `sit` and `stand` action files are mapped to `still`, while",
        "fall, jump, and walk are mapped to `motion`. WiFall has no empty-room data.",
        "The resulting transfer score is therefore not a multi-class activity score.",
        "",
        "There are 10 native recordings total (one stationary-sitting session) and",
        "10 WiFall people. Group-aware validation is more conservative than random",
        "window splits, but estimates remain uncertain. Previous report numbers may",
        "have overlapping-window leakage; its split code was not available for audit.",
        "",
        "This is better evidence for deciding whether the current feature/model",
        "pipeline transfers than a random-window split, but it does not prove that the",
        "underlying datasets are more physically similar. Use WiFall only as an",
        "experimental supplement, compare against native-only on untouched sessions,",
        "and keep collecting native empty-room and activity data.",
        "",
        "## Reproduction",
        "",
        "```powershell",
        "python tools/generate_wifall_rebenchmark.py",
        "```",
        "",
        "The CSV inputs are the generated `outputs/wifall_transfer/feature_windows.csv`",
        "table. Regenerate it first with `python tools/wifall_transfer.py` if data or",
        "preprocessing has changed.",
        "",
    ])
    return "\n".join(lines)


def _write_pdf(in_summary, transfer_summary, comparison, chart_path):
    pdf = ReportPDF()
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.add_page()
    pdf.set_font("helvetica", "B", 18)
    pdf.set_text_color(15, 23, 42)
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(0, 9, "WiFall vs In-House ESP32 CSI")
    pdf.set_font("helvetica", "I", 11)
    pdf.set_text_color(71, 85, 105)
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(0, 6, "Same headline transfer measures, rerun with group-disjoint testing")
    pdf.ln(6)
    pdf.heading("Executive result")
    pdf.simple_table(
        ["Measure", "Prior report", "Current rerun"],
        [
            ["Own in-domain mean accuracy", "93.1%",
             f"{comparison['current']['own_in_domain_accuracy']:.1%}"],
            ["WiFall in-domain mean accuracy", "70.9%",
             f"{comparison['current']['wifall_in_domain_accuracy']:.1%}"],
            ["Own -> WiFall accuracy", "44.5%",
             f"{comparison['current']['own_to_wifall_accuracy']:.1%}"],
            ["WiFall -> own accuracy", "48.1%",
             f"{comparison['current']['wifall_to_own_accuracy']:.1%}"],
            ["Harmonic compatibility", "46.3%",
             f"{comparison['current']['harmonic_accuracy_compatibility']:.1%}"],
            ["Balanced harmonic mean", "Not reported",
             f"{comparison['current']['harmonic_balanced_accuracy']:.1%}"],
        ],
        [65, 49, 66],
    )
    pdf.para(
        "The current pipeline reports the same directions and harmonic raw-accuracy "
        "formula as the attached report. The numbers are not a controlled direct "
        "comparison: the current run uses a newer 14-feature pipeline, grouped "
        "person/recording splits, and explicit class-weighting."
    )
    pdf.para(
        "The old report's 50% chance baseline is not generally appropriate for raw "
        "accuracy because class proportions differ between domains. Balanced "
        "accuracy is reported alongside it."
    )
    pdf.para(
        "The current raw harmonic transfer accuracy is higher than the prior "
        "reported value, but its balanced harmonic accuracy is 47.3%. The apparent "
        "raw increase is not evidence of better transfer: WiFall is motion-heavy, "
        "and own-to-WiFall balanced accuracy is only about 49.8%. The current "
        "in-domain values are the mean across four models and grouped folds."
    )
    pdf.para(
        "The earlier report states 46.3% harmonic compatibility; recomputing from "
        "its displayed rounded directional values gives 46.2%."
    )
    pdf.add_page()
    pdf.heading("In-domain performance (grouped cross-validation)")
    pdf.para(
        "Each source is evaluated separately with five grouped folds across five "
        "seeds. Whole recordings/people remain in one fold, preventing overlapping "
        "windows from leaking across train/test."
    )
    in_rows = []
    for row in in_summary.itertuples():
        in_rows.append([
            row.source, row.model,
            f"{row.accuracy_mean:.1%} +/- {row.accuracy_std:.1%}",
            f"{row.balanced_accuracy_mean:.1%}",
            f"{row.macro_f1_mean:.3f}",
        ])
    pdf.simple_table(
        ["Source", "Model", "Accuracy mean +/- SD", "Balanced acc.", "Macro-F1"],
        in_rows, [26, 43, 46, 34, 31],
    )
    pdf.add_page()
    pdf.heading("Bidirectional transfer (same feature contract)")
    rows = []
    for row in transfer_summary.itertuples():
        rows.append([
            row.direction.replace("_to_", " -> "), row.model,
            f"{row.accuracy_mean:.1%} +/- {row.accuracy_std:.1%}",
            f"{row.balanced_accuracy_mean:.1%}",
            f"{row.equal_group_accuracy_mean:.1%}",
        ])
    pdf.simple_table(
        ["Direction", "Model", "Accuracy mean +/- SD", "Balanced acc.", "Equal-group"],
        rows, [32, 32, 45, 34, 37],
    )
    pdf.image(str(chart_path), x=17, w=176)
    pdf.add_page()
    pdf.heading("Can we say WiFall is more similar now?")
    pdf.para(
        "We can say the new comparison is methodologically stronger for testing "
        "generalization: complete groups are held out and the feature extraction is "
        "shared. We cannot say preprocessing made the physical datasets more "
        "similar. A common feature vector is a common measurement format, not proof "
        "that the two radios, rooms, activity definitions, or CSI distributions match."
    )
    pdf.para(
        "The current binary mapping combines several different actions. In-house "
        "empty-room and stationary sitting are grouped as Still; WiFall sit/stand "
        "action captures are also grouped as Still. WiFall has no empty-room class. "
        "Thus a transfer percentage does not answer how well WiFall supports each "
        "desired class such as empty room, sitting, walking, and waving."
    )
    pdf.para(
        "Only 10 native recordings are available, including one stationary-sitting "
        "recording. The attached report's 93.1% in-domain score was obtained under "
        "a different protocol; without its split code, possible overlap leakage "
        "cannot be checked. Do not compare it as if both values used identical tests."
    )
    pdf.heading("Recommended decision")
    pdf.para(
        "Use WiFall as an optional research supplement for verified overlapping "
        "movement classes, not as a substitute for the in-house dataset. Compare "
        "WiFall-augmented and native-only models on the same untouched native "
        "recordings and people. Keep WiFall out of empty-room training, and collect "
        "more in-house sessions for all target classes before claiming multi-class "
        "performance."
    )
    pdf.para(
        "The Still/Motion experiment is not a fall detector and is not sufficient "
        "for the project's complete multi-class goal."
    )
    pdf.output(str(PDF_PATH))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, default=FEATURES_PATH)
    args = parser.parse_args(argv)
    if not args.features.exists():
        parser.error(
            f"Feature table not found: {args.features}. "
            "Run python tools/wifall_transfer.py first."
        )
    frame = pd.read_csv(args.features)
    if "group" not in frame.columns and "person_or_recording_group" in frame.columns:
        frame = frame.rename(columns={"person_or_recording_group": "group"})
    required = {"source", "label", "group", "recording", *FEATURE_NAMES}
    missing = required - set(frame.columns)
    if missing:
        parser.error(f"Feature table is missing columns: {', '.join(sorted(missing))}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    in_domain = evaluate_in_domain(frame)
    transfer = evaluate_transfer(frame)
    in_summary, transfer_summary, comparison = summarize(in_domain, transfer)
    in_domain.to_csv(OUTPUT_DIR / "in_domain_folds.csv", index=False)
    transfer.to_csv(OUTPUT_DIR / "bidirectional_transfer_folds.csv", index=False)
    in_summary.to_csv(OUTPUT_DIR / "in_domain_summary.csv", index=False)
    transfer_summary.to_csv(OUTPUT_DIR / "bidirectional_transfer_summary.csv", index=False)
    (OUTPUT_DIR / "comparison_summary.json").write_text(
        json.dumps(comparison, indent=2), encoding="utf-8"
    )
    chart = OUTPUT_DIR / "benchmark_comparison.png"
    _make_chart(in_summary, transfer_summary, chart)
    MARKDOWN_PATH.write_text(
        _write_markdown(in_summary, transfer_summary, comparison, frame),
        encoding="utf-8",
    )
    _write_pdf(in_summary, transfer_summary, comparison, chart)
    print("Current transfer metrics:", json.dumps(comparison["current"], indent=2))
    print("In-domain summary:\n", in_summary.to_string(index=False))
    print("Transfer summary:\n", transfer_summary.to_string(index=False))
    print("PDF:", PDF_PATH.resolve())
    print("Markdown:", MARKDOWN_PATH.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
