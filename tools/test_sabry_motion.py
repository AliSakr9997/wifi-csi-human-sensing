import unittest

import numpy as np
from sklearn.ensemble import RandomForestClassifier

from train_sabry_motion import (
    FEATURES,
    motion_targets,
    render_c_header,
)


class SabryMotionTests(unittest.TestCase):
    def test_motion_labels_merge_empty_and_still(self):
        np.testing.assert_array_equal(motion_targets([0, 1, 2, 2, 0]), [0, 0, 1, 1, 0])

    def test_unknown_dataset_label_is_rejected(self):
        with self.assertRaises(ValueError):
            motion_targets([0, 3])

    def test_exported_header_contains_one_inference_function_per_tree(self):
        features = np.array(
            [[0, 0, 0, 0], [1, 1, 1, 1], [0.2, 0.2, 0.2, 0.2], [0.8, 0.8, 0.8, 0.8]]
        )
        labels = np.array([0, 1, 0, 1])
        model = RandomForestClassifier(n_estimators=3, max_depth=2, random_state=0)
        model.fit(features, labels)

        header = render_c_header(model)

        self.assertIn("sabry_predict_motion", header)
        self.assertEqual(header.count("static inline int sabry_tree_"), 3)
        self.assertIn("features[", header)
        self.assertEqual(len(FEATURES), 4)


if __name__ == "__main__":
    unittest.main()
