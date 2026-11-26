import copy
import json
import math
import unittest

from robustness_study import (ARTIFACT, CONDITIONS, observation, perturb,
                              run_study, summarize)


class RobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run_study()

    def test_known_confusion_iou_and_strict_threshold_ties(self):
        rows = [[2.0, 2, 4], [1.0, 0, 2]]
        self.assertEqual(summarize(rows, 1, True), {
            "samples": 2, "tp": 1, "fn": 1, "fp": 0, "tn": 0,
            "detection_rate": .5, "defect_mean_iou": .25})
        self.assertEqual(summarize(rows, 1, False)["fp"], 1)
        self.assertIsNone(summarize(rows, 1, False)["defect_mean_iou"])
        self.assertEqual(observation([[2, 1], [0, 3]],
                                     [[True, True], [False, False]], 1), [3, 1, 3])

    def test_invalid_metric_evidence_is_rejected(self):
        for rows in ([], [[math.nan, 0, 0]], [[1, 3, 2]], [[1, 1, 577]],
                     [[1, 1.0, 2]], [[1, 0, 0]]):
            with self.assertRaises(ValueError):
                summarize(rows, 1, True)

    def test_observation_rejects_truncated_and_ragged_masks(self):
        # A missing row used to discard two false positives, yielding IoU 1
        # instead of rejecting the incomplete evidence (full-mask IoU is 1/2).
        scores = [[2, 2], [2, 2]]
        truth = [[True, True], [False, False]]
        before = copy.deepcopy((scores, truth))
        self.assertEqual(observation(scores, truth, 1), [2, 2, 4])
        for bad_scores, bad_truth in (
                (scores, truth[:1]), (scores[:1], truth),
                (scores, [[True], [False]]),
                ([[2], [2]], truth),
                ([[2, 2], [2]], [[True, True], [False]]),
                (scores, [[True, True], [False]]),
                ([], []), ([[]], [[]]), (None, truth),
                (scores, None), ([2, 2], [True, False])):
            with self.subTest(scores=bad_scores, truth=bad_truth):
                with self.assertRaises(ValueError):
                    observation(bad_scores, bad_truth, 1)
        self.assertEqual((scores, truth), before)

    def test_observation_requires_finite_scores_and_boolean_truth(self):
        for bad in (math.nan, math.inf, -math.inf, -1, True, "2", None,
                    10**400):
            with self.subTest(score=bad):
                with self.assertRaises(ValueError):
                    observation([[0, bad]], [[False, True]], 1)
            with self.subTest(threshold=bad):
                with self.assertRaises(ValueError):
                    observation([[0, 2]], [[False, True]], bad)
        for bad in (0, 1, "false", None, math.nan):
            with self.subTest(truth=bad):
                with self.assertRaises(ValueError):
                    observation([[0, 2]], [[False, bad]], 1)
        # Include exact ties, empty unions, singleton and rectangular grids.
        for scores, truth, threshold, expected in (
                ([[0]], [[False]], 0, [0, 0, 0]),
                ([[1]], [[True]], 1, [1, 0, 1]),
                (((2., 0.),), ((True, False),), 1., [2., 1, 1]),
                ([[2, 1, 0]], [[True, True, False]], 1, [2, 1, 2])):
            self.assertEqual(observation(scores, truth, threshold), expected)

    def test_observation_matches_independent_pixel_set_oracle(self):
        for height in (1, 2, 7, 24):
            for width in (1, 3, 24):
                scores = [[((y*width+x)*7 % 13)/4 for x in range(width)]
                          for y in range(height)]
                truth = [[(y*width+x) % 3 == 0 for x in range(width)]
                         for y in range(height)]
                for threshold in (0, .5, 1, 3):
                    predicted = {(y, x) for y in range(height) for x in range(width)
                                 if scores[y][x] > threshold}
                    target = {(y, x) for y in range(height) for x in range(width)
                              if truth[y][x]}
                    expected = [max(map(max, scores)), len(predicted & target),
                                len(predicted | target)]
                    self.assertEqual(observation(scores, truth, threshold), expected)

    def test_perturbation_known_region_and_no_mutation(self):
        base = [[.5]*24 for _ in range(24)]
        before = copy.deepcopy(base)
        image, mask = perturb(base, .04, 0, 4)
        self.assertEqual(sum(map(sum, mask)), 16)
        self.assertEqual(image[8][4], .54)
        self.assertEqual(image[0][0], .5)
        self.assertEqual(base, before)
        shifted, mask = perturb(base, 0, .08, 4)
        self.assertFalse(any(map(any, mask)))
        self.assertEqual(shifted[0][0], .58)
        for strength, brightness, x in ((math.nan, 0, 4), (.6, 0, 4), (0, .2, 4), (0, 0, 5)):
            with self.assertRaises(ValueError):
                perturb(base, strength, brightness, x)

    def test_all_seed_sets_disjoint_and_protocol_frozen(self):
        seen = set()
        for run in self.report["runs"]:
            for name, count in (("train_seeds", 48), ("calibration_seeds", 32), ("test_seeds", 32)):
                seeds = run[name]
                self.assertEqual(len(seeds), count)
                self.assertEqual(len(set(seeds)), count)
                self.assertFalse(seen.intersection(seeds))
                seen.update(seeds)
            self.assertEqual([c["name"] for c in run["conditions"]], [c[0] for c in CONDITIONS])
            for condition in run["conditions"]:
                for variant, value in condition["variants"].items():
                    rows, summary = value["observations"], value["summary"]
                    self.assertEqual(len(rows), 32)
                    # Independent count and overlap calculations, not summarize().
                    detections = len([r for r in rows if r[0] > run["thresholds"][variant]])
                    positive = condition["strength"] != 0
                    self.assertEqual(summary["tp"]+summary["fp"], detections)
                    self.assertEqual(summary["tp"]+summary["tn"]+summary["fp"]+summary["fn"], 32)
                    if positive:
                        self.assertAlmostEqual(summary["defect_mean_iou"],
                                               sum(r[1]/r[2] for r in rows)/32)
                    else:
                        self.assertIsNone(summary["defect_mean_iou"])

    def test_committed_artifact_and_aggregate_statistics(self):
        canonical = json.dumps(self.report, sort_keys=True, separators=(",", ":"), allow_nan=False)+"\n"
        self.assertEqual(ARTIFACT.read_text(encoding="utf-8"), canonical)
        for i, group in enumerate(self.report["aggregate"]):
            for variant, aggregate in group["variants"].items():
                rates = [r["conditions"][i]["variants"][variant]["summary"]["detection_rate"]
                         for r in self.report["runs"]]
                mean = sum(rates)/3
                variance = sum((r-mean)**2 for r in rates)/2
                self.assertAlmostEqual(aggregate["detection_rate_mean"], mean)
                self.assertAlmostEqual(aggregate["detection_rate_sample_stddev"], math.sqrt(variance))


if __name__ == "__main__":
    unittest.main()
