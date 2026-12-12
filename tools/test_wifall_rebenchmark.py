"""Tests for the WiFall rebenchmark's group-aware evaluation."""
import unittest

import numpy as np

from generate_wifall_rebenchmark import _stratified_group_folds


class StratifiedGroupFoldTests(unittest.TestCase):
    def test_folds_keep_groups_separate_and_include_both_classes(self):
        sizes = [14, 6, 13, 59, 59, 13, 13, 59, 13, 59]
        labels = ["still"] * 5 + ["motion"] * 5
        groups = np.concatenate([
            np.repeat(f"group-{index}", size)
            for index, size in enumerate(sizes)
        ])
        y = np.concatenate([
            np.repeat(label, size) for label, size in zip(labels, sizes)
        ])
        x = np.zeros((len(y), 1))

        used_seed, folds = _stratified_group_folds(x, y, groups, seed=13)

        self.assertGreaterEqual(used_seed, 13)
        self.assertEqual(len(folds), 5)
        for train, test in folds:
            self.assertEqual(set(y[train]), {"still", "motion"})
            self.assertEqual(set(y[test]), {"still", "motion"})
            self.assertTrue(set(groups[train]).isdisjoint(groups[test]))


if __name__ == "__main__":
    unittest.main()
