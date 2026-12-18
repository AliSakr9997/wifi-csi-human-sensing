import csv
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))

from csi_dashboard import (
    parse_sabry_csi_line,
    recording_file_path,
    run_analysis_file,
)


class SabryDashboardTests(unittest.TestCase):
    def test_parses_sabry_frame_and_64_subcarrier_amplitudes(self):
        line = "SABRY_CSI,42,2100,-51," + ",".join(str(i) for i in range(64))

        sample = parse_sabry_csi_line(line)

        self.assertEqual(sample["sequence"], 42)
        self.assertEqual(sample["uptime_ms"], 2100)
        self.assertEqual(sample["rssi"], -51)
        self.assertEqual(sample["amplitudes"], list(range(64)))

    def test_rejects_malformed_or_wrong_width_frames(self):
        self.assertIsNone(parse_sabry_csi_line("SABRY_CSI,1,2,-50,3,4"))
        self.assertIsNone(parse_sabry_csi_line("SABRY_CSI,not-a-number,2,-50," + ",".join(["0"] * 64)))
        self.assertIsNone(parse_sabry_csi_line("SABRY_PRED,1,MOVING"))

    def test_analyzes_recorded_sabry_csv_without_inventing_delivery_metrics(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "sabry.csv")
            columns = ["host_time", "seq", "rssi", "channel"] + [
                f"a{i}" for i in range(64)
            ]
            with open(path, "w", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow(columns)
                for sequence in range(6):
                    writer.writerow(
                        [f"{sequence * 0.05:.2f}", sequence, -50 - sequence, 11]
                        + [sequence] * 64
                    )

            report = run_analysis_file(path)

        self.assertEqual(report["source"], "Sabry router-link CSI")
        self.assertEqual(report["packets"], 6)
        self.assertIsNone(report["delivery_pct"])
        self.assertIsNone(report["jitter_ms"])

    def test_repeat_recording_in_same_second_does_not_overwrite_prior_capture(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("csi_dashboard.DATA_DIR", temp_dir):
                first_name, first_path = recording_file_path(
                    "moving", "20261218_184538"
                )
                with open(first_path, "w", encoding="utf-8"):
                    pass
                second_name, second_path = recording_file_path(
                    "moving", "20261218_184538"
                )

        self.assertEqual(first_name, "moving_20261218_184538.csv")
        self.assertEqual(second_name, "moving_20261218_184538_1.csv")
        self.assertNotEqual(first_path, second_path)


if __name__ == "__main__":
    unittest.main()
