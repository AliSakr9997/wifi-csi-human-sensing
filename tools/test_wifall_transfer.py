import csv
import json
import tempfile
import unittest
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from generate_wifall_similarity_report import _walking_similarity
from wifall_transfer import (
    FEATURE_NAMES,
    _native_activity,
    _native_label,
    _source_split,
    _wifall_activity,
    _wifall_label,
    build_feature_table,
    extract_features,
    parse_iq_amplitude,
    read_csi_segments,
    run_evaluation,
)


class WiFallTransferTests(unittest.TestCase):
    def test_parser_discards_two_iq_pairs_when_first_word_is_invalid(self):
        payload = "10;0;20;0;" + ";".join(["3", "4"] * 40)
        amplitude = parse_iq_amplitude(payload, first_word_invalid=True)
        self.assertEqual(len(amplitude), 40)
        np.testing.assert_allclose(amplitude, 5.0)

    def test_parser_rejects_malformed_iq(self):
        with self.assertRaises(ValueError):
            parse_iq_amplitude("1;2;bad;4")

    def test_label_mappings_match_binary_still_motion_scope(self):
        self.assertEqual(_native_label(Path("empty_room_run.csv")), "still")
        self.assertEqual(_native_label(Path("person_sitting_run.csv")), "still")
        self.assertEqual(_native_label(Path("person_walking_run.csv")), "motion")
        self.assertEqual(_native_label(Path("hand_wave_run.csv")), "motion")
        self.assertEqual(_wifall_label(Path("id_1_fall.csv")), "motion")
        self.assertEqual(_wifall_label(Path("id_2_sit.csv")), "still")
        self.assertEqual(_wifall_label(Path("id_3_stand_up.csv")), "motion")
        self.assertEqual(_wifall_activity(Path("id_4_walk.csv")), "walk")
        self.assertEqual(_native_activity(Path("person_walking_run.csv")), "walking")
        self.assertIsNone(_native_label(Path("extracted_features.csv")))

    def test_feature_contract_is_finite_and_fixed_width(self):
        time = np.arange(100, dtype=np.float32) / 50
        carriers = np.arange(52, dtype=np.float32)
        window = (
            20 + carriers[None, :] * 0.1
            + np.sin(2 * np.pi * 1.5 * time[:, None] + carriers[None, :] * 0.03)
        )
        features = extract_features(window)
        self.assertEqual(len(FEATURE_NAMES), 14)
        self.assertEqual(features.shape, (14,))
        self.assertTrue(np.isfinite(features).all())

    def test_feature_table_exposes_the_label_column_used_by_evaluation(self):
        samples = np.arange(120, dtype=np.float32) / 50
        carriers = np.arange(48, dtype=np.float32)
        amplitudes = 20 + np.sin(
            2 * np.pi * samples[:, None] + carriers[None, :] * 0.02
        )
        records = [{
            "source": "own",
            "recording": "empty_room__part0",
            "group": "own:empty_room",
            "label": "still",
            "subcarriers": 48,
            "amplitudes": amplitudes,
        }]
        features, metadata = build_feature_table(records)
        self.assertEqual(features.shape, (1, len(FEATURE_NAMES)))
        self.assertEqual(metadata.loc[0, "label"], "still")
        self.assertEqual(metadata.loc[0, "activity"], "still")

    def test_reader_handles_signed_microsecond_clock_wrap(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "empty_room_wrap.csv"
            rows = []
            start_us = 2**32 - 700_000
            for index in range(130):
                timestamp = (start_us + index * 20_000) % (2**32)
                if timestamp >= 2**31:
                    timestamp -= 2**32
                iq = ";".join(["3", "4"] * 48)
                rows.append({
                    "local_timestamp": timestamp,
                    "first_word": 1,
                    "data": iq,
                })
            pd.DataFrame(rows).to_csv(path, index=False, quoting=csv.QUOTE_MINIMAL)
            segments, width = read_csi_segments(path)
        self.assertEqual(width, 46)
        self.assertEqual(len(segments), 1)
        self.assertGreaterEqual(len(segments[0]), 100)
        np.testing.assert_allclose(segments[0], 5.0)

    def test_source_split_keeps_person_groups_disjoint(self):
        metadata = pd.DataFrame({
            "group": ["person1"] * 4 + ["person2"] * 4 + ["person3"] * 4
                     + ["person4"] * 4,
            "label": ["still", "motion"] * 8,
        })
        train, validation = _source_split(metadata)
        self.assertTrue(
            set(metadata.iloc[train]["group"]).isdisjoint(
                metadata.iloc[validation]["group"]
            )
        )
        self.assertEqual(set(metadata.iloc[train]["label"]), {"still", "motion"})
        self.assertEqual(set(metadata.iloc[validation]["label"]), {"still", "motion"})

    def test_walking_similarity_holds_out_complete_source_groups(self):
        rng = np.random.default_rng(7)
        feature_rows = []
        metadata_rows = []
        for source, group_count, shift in (
            ("own", 3, 0.0),
            ("wifall", 6, 1.0),
        ):
            for group_index in range(group_count):
                group = (
                    f"own:session_{group_index}" if source == "own"
                    else f"ID{group_index}"
                )
                for window_index in range(4):
                    feature_rows.append(
                        rng.normal(shift, 0.3, len(FEATURE_NAMES)).astype(np.float32)
                    )
                    metadata_rows.append((
                        source,
                        f"{group}_walking",
                        group,
                        "walking" if source == "own" else "walk",
                        "motion",
                        window_index,
                    ))
        features = pd.DataFrame(feature_rows, columns=FEATURE_NAMES)
        metadata = pd.DataFrame(
            metadata_rows,
            columns=["source", "recording", "group", "activity", "label", "window"],
        )
        metrics, distances = _walking_similarity(features, metadata)
        self.assertEqual(metrics["own_walking_groups"], 3)
        self.assertEqual(metrics["wifall_walking_groups"], 6)
        self.assertEqual(len(metrics["grouped_domain_balanced_accuracy_folds"]), 3)
        self.assertTrue(np.isfinite(distances["absolute_standardized_mean_difference"]).all())
        self.assertTrue(
            all(0.0 <= value <= 1.0
                for value in metrics["grouped_domain_balanced_accuracy_folds"])
        )

    def test_grouped_model_comparison_writes_inference_artifacts(self):
        rng = np.random.default_rng(42)
        feature_rows = []
        metadata_rows = []
        for source, group_count, windows_per_group in (
            ("wifall", 8, 12),
            ("own", 8, 8),
        ):
            for group_index in range(group_count):
                group = (
                    f"id_{group_index}" if source == "wifall"
                    else f"own:recording_{group_index}"
                )
                native_label = "still" if group_index % 2 == 0 else "motion"
                for window_index in range(windows_per_group):
                    label = (
                        ("still" if window_index % 2 == 0 else "motion")
                        if source == "wifall" else native_label
                    )
                    vector = rng.normal(0, 0.2, len(FEATURE_NAMES))
                    vector[0] += -1 if label == "still" else 1
                    feature_rows.append(vector)
                    metadata_rows.append((
                        source, f"{group}_recording", group, "walking", label, window_index,
                    ))

        features = pd.DataFrame(feature_rows, columns=FEATURE_NAMES)
        metadata = pd.DataFrame(
            metadata_rows,
            columns=["source", "recording", "group", "activity", "label", "window"],
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            results = run_evaluation(features, metadata, output_dir)
            expected_files = {
                "binary_transfer_results.csv",
                "native_heldout_window_predictions.csv",
                "native_heldout_recording_predictions.csv",
                "wifall_esp32_binary_candidate.joblib",
                "binary_inference_spec.json",
                "selected_native_test_report.json",
            }
            self.assertTrue(expected_files.issubset({p.name for p in output_dir.iterdir()}))
            self.assertEqual((results["status"] == "evaluated").sum(), 12)
            bundle = joblib.load(output_dir / "wifall_esp32_binary_candidate.joblib")
            spec = json.loads((output_dir / "binary_inference_spec.json").read_text())
            self.assertEqual(bundle["features"], list(FEATURE_NAMES))
            self.assertIn("not a validated fall detector", bundle["warning"])
            self.assertEqual(spec["labels"], ["still", "motion"])


if __name__ == "__main__":
    unittest.main()
