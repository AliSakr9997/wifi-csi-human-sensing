"""Synthetic tests for the WiFall-only CNN data path."""
import unittest

import numpy as np
import torch

from train_wifall_cnn import (
    CSIConvNet1D,
    CSIConvNet2D,
    _outer_splits,
    build_windows,
)
from wifall_transfer import STRIDE_SAMPLES, WINDOW_SAMPLES


class WiFallCNNTests(unittest.TestCase):
    def test_window_builder_keeps_action_and_person_metadata(self):
        samples = WINDOW_SAMPLES + STRIDE_SAMPLES
        time = np.arange(samples, dtype=np.float32)[:, None]
        tones = np.arange(52, dtype=np.float32)[None, :]
        amplitudes = np.ones((samples, 52), dtype=np.float32) * (1 + time * 0.01 + tones)
        records = [{
            "activity": "walk",
            "group": "ID0",
            "recording": "ID0/walk_0",
            "subcarriers": 52,
            "amplitudes": amplitudes,
        }]

        windows, labels, people, manifest = build_windows(records)

        self.assertEqual(windows.shape, (2, WINDOW_SAMPLES, 52))
        self.assertEqual(labels.tolist(), [4, 4])
        self.assertEqual(people.tolist(), ["ID0", "ID0"])
        self.assertEqual(manifest["person"].unique().tolist(), ["ID0"])

    def test_outer_folds_hold_out_exactly_one_complete_person(self):
        people = np.repeat(["ID0", "ID1", "ID2"], 10)
        labels = np.tile(np.repeat(np.arange(5), 2), 3)
        windows = np.zeros((len(labels), 1))

        folds = _outer_splits(windows, labels, people)

        self.assertEqual(len(folds), 3)
        for train, test in folds:
            self.assertEqual(len(np.unique(people[test])), 1)
            self.assertTrue(set(people[train]).isdisjoint(people[test]))
            self.assertEqual(set(labels[test]), set(range(5)))

    def test_candidate_cnns_return_one_logit_per_action(self):
        inputs = torch.zeros((2, 1, WINDOW_SAMPLES, 52))
        for model in (CSIConvNet2D(), CSIConvNet1D()):
            logits = model(inputs)
            self.assertEqual(tuple(logits.shape), (2, 5))


if __name__ == "__main__":
    unittest.main()
