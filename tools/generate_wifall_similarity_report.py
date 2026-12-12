"""Generate a data-backed PDF comparing WiFall and in-house ESP32 CSI."""
from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from fpdf import FPDF
from scipy.stats import wasserstein_distance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from wifall_transfer import (
    FEATURE_NAMES,
    _ensure_wifall,
    _load_native_records,
    _load_wifall_records,
    build_feature_table,
)


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "outputs" / "wifall_similarity"
MARKDOWN_PATH = ROOT / "docs" / "wifall_similarity_report.md"
PDF_PATH = ROOT / "docs" / "wifall_similarity_report.pdf"


class SimilarityPDF(FPDF):
    def header(self) -> None:
        if self.page_no() == 1:
            return
        self.set_font("helvetica", "B", 8)
        self.set_text_color(90, 105, 125)
        self.cell(0, 7, "WI-FI CSI DATASET SIMILARITY STUDY", align="R")
        self.ln(8)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_draw_color(220, 226, 234)
        self.line(15, self.get_y(), 195, self.get_y())
        self.set_y(-11)
        self.set_font("helvetica", "", 8)
        self.set_text_color(100, 116, 139)
        self.cell(0, 6, f"Wi-Sense AI | 10 December 2026 | Page {self.page_no()}", align="C")

    def add_document_title(self, text: str) -> None:
        self.set_font("helvetica", "B", 18)
        self.set_text_color(15, 23, 42)
        self.multi_cell(0, 9, text)
        self.ln(2)

    def section(self, text: str) -> None:
        self.set_font("helvetica", "B", 13)
        self.set_text_color(30, 64, 125)
        self.multi_cell(0, 7, text)
        y = self.get_y()
        self.set_draw_color(191, 219, 254)
        self.set_line_width(0.5)
        self.line(15, y, 195, y)
        self.ln(3)

    def subsection(self, text: str) -> None:
        self.set_font("helvetica", "B", 10)
        self.set_text_color(15, 23, 42)
        self.multi_cell(0, 6, text)
        self.ln(1)

    def paragraph(self, text: str, size: float = 9) -> None:
        self.set_font("helvetica", "", size)
        self.set_text_color(51, 65, 85)
        self.multi_cell(0, 4.8, text)
        self.ln(2)

    def bullet(self, text: str) -> None:
        self.set_font("helvetica", "", 9)
        self.set_text_color(51, 65, 85)
        self.multi_cell(0, 4.8, f"- {text}")
        self.ln(1)

    def table(self, headers: list[str], rows: list[list[str]], widths: list[float]) -> None:
        self.set_font("helvetica", "B", 8)
        self.set_fill_color(230, 239, 251)
        self.set_text_color(30, 58, 95)
        for header, width in zip(headers, widths):
            self.cell(width, 7, header, border=1, fill=True)
        self.ln()
        self.set_font("helvetica", "", 8)
        self.set_text_color(45, 55, 72)
        for row in rows:
            for value, width in zip(row, widths):
                self.cell(width, 6.5, str(value)[:45], border=1)
            self.ln()
        self.ln(3)


def _activity_summary(metadata: pd.DataFrame) -> pd.DataFrame:
    return (
        metadata.groupby(["source", "activity", "label"])
        .agg(windows=("activity", "size"), recordings=("recording", "nunique"),
             groups=("group", "nunique"))
        .reset_index()
        .sort_values(["source", "activity"])
    )


def _walking_similarity(features: pd.DataFrame, metadata: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    is_walking = (
        ((metadata["source"] == "own") & (metadata["activity"] == "walking"))
        | ((metadata["source"] == "wifall") & (metadata["activity"] == "walk"))
    )
    walking_features = features.loc[is_walking].reset_index(drop=True)
    walking_meta = metadata.loc[is_walking].reset_index(drop=True)
    source_group_counts = {
        source: int(walking_meta.loc[walking_meta.source == source, "group"].nunique())
        for source in ("own", "wifall")
    }
    if any(count < 3 for count in source_group_counts.values()):
        raise ValueError(
            "Matched walking comparison needs at least three independent groups per source; "
            f"found {source_group_counts}"
        )

    # Treat a person / recording, not its overlapping windows, as the unit for
    # descriptive feature-distance estimates.
    group_means = walking_features.copy()
    group_means["source"] = walking_meta["source"]
    group_means["group"] = walking_meta["group"]
    group_means = group_means.groupby(["source", "group"])[list(FEATURE_NAMES)].mean()
    own = group_means.xs("own", level="source").to_numpy(dtype=float)
    wifall = group_means.xs("wifall", level="source").to_numpy(dtype=float)
    own_mean, wifall_mean = own.mean(axis=0), wifall.mean(axis=0)
    own_var, wifall_var = own.var(axis=0, ddof=1), wifall.var(axis=0, ddof=1)
    pooled_scale = np.sqrt((own_var + wifall_var) / 2.0)
    pooled_scale = np.where(pooled_scale > 1e-12, pooled_scale, 1.0)
    smd = (wifall_mean - own_mean) / pooled_scale
    normalized_wasserstein = np.asarray([
        wasserstein_distance(own[:, index], wifall[:, index]) / pooled_scale[index]
        for index in range(len(FEATURE_NAMES))
    ])
    distances = pd.DataFrame({
        "feature": FEATURE_NAMES,
        "standardized_mean_difference_wifall_minus_own": smd,
        "absolute_standardized_mean_difference": np.abs(smd),
        "group_mean_wasserstein_over_pooled_sd": normalized_wasserstein,
    }).sort_values("absolute_standardized_mean_difference", ascending=False)

    # Domain classification tests whether the common walking windows are
    # distinguishable by source. Splits keep each complete person/recording out.
    groups = walking_meta["source"] + ":" + walking_meta["group"].astype(str)
    domain_target = (walking_meta["source"] == "wifall").astype(int).to_numpy()
    matrix = walking_features.to_numpy(dtype=np.float32)
    splitter = GroupKFold(n_splits=3)
    group_fold: dict[str, int] = {}
    for source in ("own", "wifall"):
        source_groups = sorted(walking_meta.loc[
            walking_meta["source"] == source, "group"
        ].unique())
        for fold_index, (_, heldout) in enumerate(
            splitter.split(np.zeros(len(source_groups)), groups=source_groups)
        ):
            for group_index in heldout:
                group_fold[f"{source}:{source_groups[group_index]}"] = fold_index
    fold_ids = groups.map(group_fold).to_numpy()
    fold_scores = []
    for fold_index in range(3):
        test_indices = np.flatnonzero(fold_ids == fold_index)
        train_indices = np.flatnonzero(fold_ids != fold_index)
        if np.unique(domain_target[train_indices]).size != 2:
            raise ValueError("A domain-classifier training fold is missing one dataset source")
        if np.unique(domain_target[test_indices]).size != 2:
            raise ValueError("A domain-classifier test fold is missing one dataset source")
        model = make_pipeline(
            StandardScaler(),
            LogisticRegression(max_iter=2000, class_weight="balanced", random_state=42),
        )
        train_meta = walking_meta.iloc[train_indices]
        group_sizes = train_meta.groupby(["source", "group"])["source"].transform("size")
        group_counts = train_meta.groupby("source")["group"].transform("nunique")
        weights = (1.0 / (group_sizes * group_counts)).to_numpy()
        weights = weights / weights.mean()
        model.fit(
            matrix[train_indices],
            domain_target[train_indices],
            logisticregression__sample_weight=weights,
        )
        prediction = model.predict(matrix[test_indices])
        fold_scores.append(float(
            balanced_accuracy_score(domain_target[test_indices], prediction)
        ))

    summary = {
        "own_walking_groups": source_group_counts["own"],
        "wifall_walking_groups": source_group_counts["wifall"],
        "own_walking_windows": int((walking_meta.source == "own").sum()),
        "wifall_walking_windows": int((walking_meta.source == "wifall").sum()),
        "grouped_domain_balanced_accuracy_folds": fold_scores,
        "grouped_domain_balanced_accuracy_mean": float(np.mean(fold_scores)),
        "mean_absolute_standardized_mean_difference": float(np.mean(np.abs(smd))),
        "median_absolute_standardized_mean_difference": float(np.median(np.abs(smd))),
        "features_with_absolute_smd_over_one": int(np.sum(np.abs(smd) > 1.0)),
        "mean_group_wasserstein_over_pooled_sd": float(np.mean(normalized_wasserstein)),
    }
    return summary, distances


def _write_charts(summary: pd.DataFrame, distances: pd.DataFrame, out_dir: Path) -> tuple[Path, Path]:
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "axes.spines.top": False,
        "axes.spines.right": False,
    })
    counts_path = out_dir / "activity_windows.png"
    pivot = summary.pivot(index="activity", columns="source", values="windows").fillna(0)
    pivot = pivot.rename(columns={"own": "ESP32-WROOM-32", "wifall": "WiFall ESP32-S3"})
    pivot.plot.bar(figsize=(9, 4.2), color=["#2563eb", "#f97316"], width=0.72)
    plt.ylabel("Two-second windows")
    plt.xlabel("Dataset activity label")
    plt.title("Window inventory by original activity label")
    plt.xticks(rotation=0)
    plt.legend(frameon=False)
    plt.tight_layout()
    plt.savefig(counts_path, dpi=170, bbox_inches="tight")
    plt.close()

    distance_path = out_dir / "walking_feature_differences.png"
    top = distances.head(10).sort_values(
        "standardized_mean_difference_wifall_minus_own"
    )
    colors = [
        "#dc2626" if value > 0 else "#2563eb"
        for value in top["standardized_mean_difference_wifall_minus_own"]
    ]
    plt.figure(figsize=(9, 4.7))
    plt.barh(
        top["feature"],
        top["standardized_mean_difference_wifall_minus_own"],
        color=colors,
    )
    plt.axvline(0, color="#475569", linewidth=0.8)
    plt.axvline(-1, color="#cbd5e1", linewidth=0.7, linestyle="--")
    plt.axvline(1, color="#cbd5e1", linewidth=0.7, linestyle="--")
    plt.xlabel("Standardized difference in group-level feature means")
    plt.title("Largest walking-feature differences (WiFall minus in-house)")
    plt.tight_layout()
    plt.savefig(distance_path, dpi=170, bbox_inches="tight")
    plt.close()
    return counts_path, distance_path


def _markdown(
    summary: pd.DataFrame,
    distances: pd.DataFrame,
    similarity: dict,
    old_results: pd.DataFrame | None,
    skipped_count: int,
    wifall_file_count: int,
) -> str:
    native_window_count = int(summary.loc[summary.source == "own", "windows"].sum())
    wifall_window_count = int(summary.loc[summary.source == "wifall", "windows"].sum())
    lines = [
        "# WiFall and in-house ESP32 CSI similarity report",
        "",
        "**Prepared:** 10 December 2026  ",
        "**Purpose:** assess whether public WiFall ESP32-S3 CSI is suitable to augment",
        "the in-house ESP32-WROOM-32 motion/activity dataset.",
        "",
        "## Executive conclusion",
        "",
        "There is no scientifically defensible single similarity percentage for these",
        "datasets. They share a CSI representation and a walking label, but they do",
        "not share a complete activity taxonomy, sensing hardware, room, antenna setup,",
        "or collection protocol. The only exact common action used here is walking.",
        "",
        f"On group-aggregated walking features, mean absolute standardized difference is "
        f"{similarity['mean_absolute_standardized_mean_difference']:.2f} pooled standard "
        f"deviations; {similarity['features_with_absolute_smd_over_one']} of 14 features "
        "exceed |SMD| = 1. A logistic domain classifier held out complete people/recordings "
        f"and achieved {similarity['grouped_domain_balanced_accuracy_mean']:.1%} mean "
        "balanced accuracy over three folds (50% is chance). With only "
        f"{similarity['own_walking_groups']} in-house walking sessions, this is a small, "
        "descriptive comparison, not a population-level estimate.",
        "",
        "The earlier Still/Motion transfer test scored 42.4% on two in-house recordings",
        "and missed all 59 walking windows. Its WiFall mapping treats `sit` and `stand`",
        "action files as `still`, although WiFall has no empty-room class and these",
        "action labels are not demonstrated to represent stationary presence. That",
        "score is a warning about the current mapping/model, not a clean universal",
        "similarity percentage.",
        "",
        "## Dataset and label inventory",
        "",
        "| Source | Original action | Binary mapping in current experiment | Windows | Groups |",
        "|---|---|---:|---:|---:|",
    ]
    for _, row in summary.iterrows():
        lines.append(
            f"| {row.source} | {row.activity} | {row.label} | "
            f"{int(row.windows)} | {int(row.groups)} |"
        )
    lines.extend([
        "",
        f"The shared preprocessing produced {native_window_count} in-house and "
        f"{wifall_window_count} WiFall feature windows. {skipped_count} of "
        f"{wifall_file_count} WiFall CSV files were excluded as too short or "
        "discontinuous for a two-second window.",
        "",
        "In-house recordings include empty room, stationary sitting, walking, and",
        "hand waving. WiFall includes fall, jump, sit, stand, and walk. Only walking",
        "is an unambiguous exact activity overlap in the supplied capture descriptions.",
        "WiFall cannot directly provide the in-house empty-room/no-motion negative class.",
        "",
        "## Matched walking comparison",
        "",
        f"- In-house: {similarity['own_walking_windows']} windows from "
        f"{similarity['own_walking_groups']} walking recordings.",
        f"- WiFall: {similarity['wifall_walking_windows']} windows from "
        f"{similarity['wifall_walking_groups']} participant groups.",
        "- Same IQ parsing, invalid-first-word handling, clock unwrapping, 50 Hz",
        "  resampling, 2 s windows, 1 s stride, and 14 amplitude-derived features.",
        "- The comparison does not assume WiFall and WROOM subcarrier indices map to",
        "  identical RF frequencies.",
        "",
        f"Mean absolute SMD: {similarity['mean_absolute_standardized_mean_difference']:.3f}; "
        f"median absolute SMD: {similarity['median_absolute_standardized_mean_difference']:.3f}; "
        f"features with |SMD| > 1: {similarity['features_with_absolute_smd_over_one']}/14.",
        "Group-held-out domain balanced-accuracy folds: "
        + ", ".join(
            f"{score:.1%}"
            for score in similarity["grouped_domain_balanced_accuracy_folds"]
        )
        + ".",
        f"Mean per-feature Wasserstein distance divided by pooled group-level SD: "
        f"{similarity['mean_group_wasserstein_over_pooled_sd']:.3f}.",
        "These are descriptive feature-space distances. They are not percentages of",
        "physical equivalence and have no universal pass/fail threshold.",
        "",
        "| Feature | Signed SMD (WiFall - in-house) | Group-mean Wasserstein / pooled SD |",
        "|---|---:|---:|",
    ])
    for _, row in distances.head(10).iterrows():
        lines.append(
            f"| {row.feature} | "
            f"{row.standardized_mean_difference_wifall_minus_own:.3f} | "
            f"{row.group_mean_wasserstein_over_pooled_sd:.3f} |"
        )
    lines.extend([
        "",
        "## What the previous transfer run says",
        "",
        "The selected Logistic Regression hybrid had 42.4% accuracy and balanced",
        "accuracy on two held-out in-house recordings (one empty-room and one walking",
        "session). Still recall was 84.7%; motion recall was 0.0%. The held-out sample",
        "was only 118 windows from two sessions, so it cannot estimate generalization",
        "across people, rooms, or hardware. Do not deploy this candidate.",
        "",
        "The prior report's 93.1% in-domain and 46.3% similarity figures came from a",
        "different analysis. They are not the result of this matched-label/group-aware",
        "analysis and are not restated as verified findings here.",
        "",
        "## Recommended path for the project's actual goal",
        "",
        "1. Keep the primary target as hierarchical sensing: first detect presence/motion",
        "   versus empty/still, then classify supported activities (sitting, walking,",
        "   hand wave, and later other motions). Do not collapse a transition into a",
        "   stationary class without an explicit labeling rule.",
        "2. Expand native recordings across multiple people and sessions for every",
        "   target class. Collect empty-room negatives, stationary sitting, sit-down",
        "   transitions, walking, and hand waving as distinct labels.",
        "3. Split by complete people and sessions. Keep a final held-out set from people",
        "   and sessions never used for training or model selection.",
        "4. Use WiFall only for classes with reliable semantic overlap (currently",
        "   walking; potentially other actions after reviewing protocol/labels). Treat",
        "   it as optional motion-class pretraining, not as empty-room training data.",
        "5. Compare native-only against WiFall-augmented training on the same native",
        "   holdout. Report macro-F1, balanced accuracy, per-class recall, confusion",
        "   matrices, and group-level uncertainty. Reject augmentation if it harms",
        "   native held-out performance.",
        "6. Consider domain adaptation only after a larger native training set exists;",
        "   fit all alignment/scaling steps on training data only and re-test on unseen",
        "   native people/rooms.",
        "",
        "## Reproducibility",
        "",
        "Generate the analysis and PDF from the repository root:",
        "",
        "```powershell",
        "python tools/generate_wifall_similarity_report.py --download-wifall",
        "```",
        "",
        "The downloaded archive and intermediate outputs stay under ignored data/",
        "and outputs/ paths. The source dataset is [RS2002/WiFall on Hugging Face]",
        "(https://huggingface.co/datasets/RS2002/WiFall), which cites Zhao et al.,",
        "[KNN-MMD: Cross Domain Wireless Sensing via Local Distribution Alignment]",
        "(https://arxiv.org/abs/2412.04783).",
        "",
        "## Detailed effect-size table",
        "",
        "| Feature | Signed SMD | Absolute SMD | Wasserstein / pooled SD |",
        "|---|---:|---:|---:|",
    ])
    for _, row in distances.iterrows():
        lines.append(
            f"| {row.feature} | "
            f"{row.standardized_mean_difference_wifall_minus_own:.4f} | "
            f"{row.absolute_standardized_mean_difference:.4f} | "
            f"{row.group_mean_wasserstein_over_pooled_sd:.4f} |"
        )
    return "\n".join(lines) + "\n"


def _render_pdf(
    summary: pd.DataFrame,
    distances: pd.DataFrame,
    similarity: dict,
    charts: tuple[Path, Path],
    old_results: pd.DataFrame | None,
    skipped_count: int,
    wifall_file_count: int,
) -> None:
    native_window_count = int(summary.loc[summary.source == "own", "windows"].sum())
    wifall_window_count = int(summary.loc[summary.source == "wifall", "windows"].sum())
    pdf = SimilarityPDF()
    pdf.set_auto_page_break(auto=True, margin=16)

    # Page 1: executive findings.
    pdf.add_page()
    pdf.set_fill_color(219, 234, 254)
    pdf.set_text_color(30, 64, 125)
    pdf.set_font("helvetica", "B", 9)
    pdf.cell(58, 7, "DATASET COMPATIBILITY STUDY", fill=True)
    pdf.ln(13)
    pdf.add_document_title("WiFall and In-House ESP32 CSI")
    pdf.set_font("helvetica", "I", 11)
    pdf.set_text_color(71, 85, 105)
    pdf.multi_cell(0, 6, "Evidence-based similarity, transfer results, and next steps")
    pdf.ln(5)
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(203, 213, 225)
    y = pdf.get_y()
    pdf.rect(15, y, 180, 39, style="FD")
    pdf.set_xy(20, y + 4)
    pdf.set_font("helvetica", "B", 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 6, "Bottom line")
    pdf.set_xy(20, y + 12)
    pdf.set_font("helvetica", "", 9)
    pdf.set_text_color(51, 65, 85)
    pdf.multi_cell(
        168, 5,
        "The sources share CSI structure and one clearly matched activity: walking. "
        "They do not share an empty-room class, and their hardware/recording domains "
        "differ. A single similarity percentage would overstate what this small "
        "comparison can establish.",
    )
    pdf.set_y(y + 45)
    pdf.section("Executive findings")
    pdf.bullet(
        f"Matched walking: {similarity['own_walking_groups']} in-house sessions and "
        f"{similarity['wifall_walking_groups']} WiFall participant groups."
    )
    pdf.bullet(
        f"Shared preprocessing yielded {native_window_count} in-house / "
        f"{wifall_window_count} WiFall windows; {skipped_count} of "
        f"{wifall_file_count} WiFall files were too short or discontinuous."
    )
    pdf.bullet(
        f"Mean absolute feature SMD {similarity['mean_absolute_standardized_mean_difference']:.2f}; "
        f"{similarity['features_with_absolute_smd_over_one']}/14 features have |SMD| > 1."
    )
    pdf.bullet(
        f"Group-held-out domain classifier: "
        f"{similarity['grouped_domain_balanced_accuracy_mean']:.1%} balanced accuracy; "
        f"fold range {min(similarity['grouped_domain_balanced_accuracy_folds']):.1%}-"
        f"{max(similarity['grouped_domain_balanced_accuracy_folds']):.1%}; 50% is "
        "chance, but only three in-house walking sessions are available."
    )
    pdf.bullet(
        "Previous hybrid transfer: 42.4% accuracy on two held-out in-house sessions; "
        "0% recall on the walking/motion class. Not suitable for deployment."
    )
    pdf.bullet(
        "Recommendation: make native ESP32 recordings the target-domain source of "
        "truth; use WiFall only for validated overlapping movement classes."
    )
    pdf.paragraph(
        "Prepared 10 December 2026. Binary Still/Motion does not identify falls and "
        "does not replace the project's multi-class sensing objective."
    )

    # Page 2: original class coverage.
    pdf.add_page()
    pdf.section("1. What each dataset actually contains")
    pdf.paragraph(
        "WiFall contains ESP32-S3 action recordings for fall, jump, sit, stand, and "
        "walk. The in-house ESP32-WROOM-32 files cover empty room, stationary sitting, "
        "walking, and hand wave. The labels are not interchangeable just because "
        "some names sound similar."
    )
    pdf.table(
        ["Source", "Activity", "Binary mapping", "Windows", "Groups"],
        [[
            str(row.source), str(row.activity), str(row.label),
            str(int(row.windows)), str(int(row.groups)),
        ] for row in summary.itertuples()],
        [28, 38, 36, 34, 30],
    )
    pdf.image(str(charts[0]), x=19, w=172)
    pdf.ln(2)
    pdf.subsection("Semantic limitation")
    pdf.paragraph(
        "The in-house `person_sitting` capture represents a stationary person; "
        "WiFall `sit`/`stand` are action-labelled recordings, not an empty-room "
        "negative class. The available metadata does not establish that these are "
        "the same stationary state. WiFall has no empty-room recording, so it cannot "
        "supply the project's no-motion/empty class."
    )

    # Page 3: matched walking feature comparison.
    pdf.add_page()
    pdf.section("2. Matched walking: feature-space comparison")
    pdf.paragraph(
        "The only clear common class was walking. Both sources were processed with "
        "the same IQ amplitude decoder, first-word rule, timestamp unwrap, 50 Hz "
        "resampling, 2-second window, 1-second stride, and 14-feature extractor. "
        "No assumption was made that tone index k has the same RF frequency on both "
        "devices."
    )
    pdf.table(
        ["Measure", "Observed value", "Interpretation"],
        [
            ["In-house walking groups", str(similarity["own_walking_groups"]),
             "Independent recording sessions"],
            ["WiFall walking groups", str(similarity["wifall_walking_groups"]),
             "Participant groups"],
            ["Mean absolute SMD", f"{similarity['mean_absolute_standardized_mean_difference']:.3f}",
             "Descriptive group-level feature shift"],
            ["Features with |SMD| > 1", f"{similarity['features_with_absolute_smd_over_one']}/14",
             "Large standardized shifts"],
            ["Domain balanced accuracy",
             f"{similarity['grouped_domain_balanced_accuracy_mean']:.1%}",
             "Higher means sources are more separable"],
            ["Domain fold range",
             f"{min(similarity['grouped_domain_balanced_accuracy_folds']):.1%}-"
             f"{max(similarity['grouped_domain_balanced_accuracy_folds']):.1%}",
             "Three group-held-out folds; unstable with few native sessions"],
            ["Normalized Wasserstein",
             f"{similarity['mean_group_wasserstein_over_pooled_sd']:.3f}",
             "Mean feature distance / pooled group SD"],
        ],
        [43, 36, 87],
    )
    pdf.image(str(charts[1]), x=19, w=172)
    pdf.ln(2)
    pdf.paragraph(
        "These values describe 14 selected features and a small set of groups, not "
        "raw RF equivalence. There is no universal threshold that turns them into a "
        "valid percent-similarity score. The three in-house walking sessions make "
        "the estimate especially uncertain."
    )

    # Page 4: prior transfer experiment.
    pdf.add_page()
    pdf.section("3. Previous transfer experiment: diagnostic, not final")
    pdf.paragraph(
        "The earlier run mapped WiFall `sit` and `stand` into binary `still`, while "
        "fall/jump/walk were mapped to `motion`. It then tested against one empty-room "
        "and one walking in-house recording. The target set contained only 118 windows "
        "from two sessions."
    )
    if old_results is not None and not old_results.empty:
        hybrid = old_results[old_results.variant == "WiFall+ESP32"]
        rows = []
        for row in hybrid.itertuples():
            rows.append([
                str(row.model),
                f"{row.native_test_accuracy:.1%}",
                f"{row.native_test_balanced_accuracy:.1%}",
                f"{row.native_test_macro_f1:.3f}",
                f"{row.native_still_recall:.1%}",
                f"{row.native_motion_recall:.1%}",
            ])
        pdf.table(
            ["Model", "Accuracy", "Balanced acc.", "Macro-F1", "Still recall", "Motion recall"],
            rows,
            [36, 27, 32, 27, 29, 29],
        )
    pdf.subsection("Interpretation")
    pdf.paragraph(
        "The selected Logistic Regression hybrid predicted no motion on the held-out "
        "walking session: still recall 84.7%, motion recall 0.0%, overall accuracy "
        "42.4%. This exposes a major failure on the current split. It does not show "
        "that every WiFall class is useless, nor does it quantify a universal dataset "
        "similarity percentage. Label semantics, hardware, room, and recording setup "
        "are confounded."
    )
    pdf.paragraph(
        "Earlier headline values (93.1% in-domain accuracy and 46.3% compatibility) "
        "came from another pipeline and are not validated by this group-aware run."
    )

    # Page 5: action plan and references.
    pdf.add_page()
    pdf.section("4. Recommended plan for multi-class motion sensing")
    pdf.subsection("A. Define labels before training")
    pdf.bullet(
        "Use a hierarchy: empty/still vs movement first, then classify supported "
        "actions. Define stationary sitting separately from sit-down transitions."
    )
    pdf.bullet(
        "Keep original action labels and source IDs. Do not relabel WiFall `sit` or "
        "`stand` as still unless its capture protocol confirms stationary examples."
    )
    pdf.subsection("B. Expand the target ESP32 dataset")
    pdf.bullet(
        "Record multiple people and separate sessions for empty room, stationary "
        "sitting, walking, hand wave, and other intended classes."
    )
    pdf.bullet(
        "Split by complete person/session; reserve unseen people and sessions for "
        "the final test. Do not randomly split overlapping windows."
    )
    pdf.subsection("C. Use WiFall cautiously")
    pdf.bullet(
        "Start with walking-only cross-domain pretraining/augmentation. Include other "
        "actions only after verifying label definitions."
    )
    pdf.bullet(
        "Compare native-only and augmented models on exactly the same untouched "
        "in-house test sessions; report macro-F1, balanced accuracy, class recall, "
        "and confidence intervals across groups."
    )
    pdf.bullet(
        "Keep WiFall out of empty-room/no-motion training. Investigate domain "
        "adaptation only after collecting more native data, fitting transforms on "
        "training data only."
    )
    pdf.section("Sources and reproducibility")
    pdf.paragraph(
        "Dataset: RS2002/WiFall, Hugging Face datasets repository. Citation shown "
        "there: Zhao et al., KNN-MMD: Cross Domain Wireless Sensing via Local "
        "Distribution Alignment, arXiv:2412.04783. The measured files and generated "
        "outputs are local to the project and excluded from Git."
    )
    pdf.paragraph(
        "Regenerate this report from the repository root with: "
        "python tools/generate_wifall_similarity_report.py --download-wifall"
    )
    pdf.output(str(PDF_PATH))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--own-dir", type=Path, default=ROOT / "data")
    parser.add_argument(
        "--wifall-dir", type=Path, default=ROOT / "data" / "external" / "wifall"
    )
    parser.add_argument("--download-wifall", action="store_true")
    args = parser.parse_args(argv)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    MARKDOWN_PATH.parent.mkdir(parents=True, exist_ok=True)
    own_records, skipped_own = _load_native_records(args.own_dir)
    if not own_records:
        parser.error(f"No valid labeled in-house CSI recordings found under {args.own_dir}")
    try:
        _ensure_wifall(args.wifall_dir, args.download_wifall)
    except (FileNotFoundError, RuntimeError, OSError, ValueError) as error:
        parser.error(str(error))
    wifall_records, skipped_wifall = _load_wifall_records(args.wifall_dir)
    if not wifall_records:
        parser.error(f"No valid person-labeled WiFall recordings found under {args.wifall_dir}")

    features, metadata = build_feature_table(own_records + wifall_records)
    if features.empty:
        parser.error("No valid feature windows could be generated from the source recordings")
    similarity, distances = _walking_similarity(features, metadata)
    summary = _activity_summary(metadata)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    summary.to_csv(OUTPUT_DIR / "activity_inventory.csv", index=False)
    distances.to_csv(OUTPUT_DIR / "walking_feature_distances.csv", index=False)
    features.assign(
        source=metadata["source"],
        activity=metadata["activity"],
        label=metadata["label"],
        recording=metadata["recording"],
        group=metadata["group"],
    ).to_csv(OUTPUT_DIR / "feature_windows.csv", index=False)
    pd.DataFrame(skipped_own + skipped_wifall, columns=["file", "reason"]).to_csv(
        OUTPUT_DIR / "skipped_files.csv", index=False
    )
    pd.Series(similarity).to_json(OUTPUT_DIR / "walking_similarity_metrics.json", indent=2)
    old_results_path = ROOT / "outputs" / "wifall_transfer" / "binary_transfer_results.csv"
    old_results = pd.read_csv(old_results_path) if old_results_path.exists() else None
    charts = _write_charts(summary, distances, OUTPUT_DIR)
    MARKDOWN_PATH.write_text(
        _markdown(
            summary, distances, similarity, old_results,
            len(skipped_own) + len(skipped_wifall),
            len(list(args.wifall_dir.rglob("*.csv"))),
        ),
        encoding="utf-8",
    )
    _render_pdf(
        summary, distances, similarity, charts, old_results,
        len(skipped_own) + len(skipped_wifall),
        len(list(args.wifall_dir.rglob("*.csv"))),
    )

    print(f"PDF: {PDF_PATH.resolve()}")
    print(f"Markdown: {MARKDOWN_PATH.resolve()}")
    print(f"Matched walking metrics: {similarity}")
    print(f"Skipped files: {len(skipped_own) + len(skipped_wifall)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
