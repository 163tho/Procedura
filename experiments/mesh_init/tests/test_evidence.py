"""Run: python -m unittest discover -s experiments/mesh_init/tests -v"""
import sys
from pathlib import Path
import unittest
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evidence import classify_support, mesh_signature, normalize_plan
from runtime import validate_recipe

class EvidenceTests(unittest.TestCase):
    def test_overlaps_ties_and_unobserved_abstain(self):
        support = np.zeros((4, 3, 2), dtype=bool)
        support[:, 0, 0] = True
        support[:2, 1, 0] = True
        support[2:, 1, 1] = True
        support[:, 2, :] = True  # Hidden faces cannot receive votes.
        visible = np.ones((4, 3), dtype=bool)
        visible[:, 2] = False
        out = classify_support(support, visible, np.ones((4, 2), dtype=bool))
        self.assertEqual(out["dominant_label"].tolist(), [0, -1, -1])
        self.assertEqual(out["core"].tolist(), [True, False, False])
        self.assertEqual(out["vote_counts"].tolist(), [[4, 0], [2, 2], [0, 0]])

    def test_same_view_can_support_two_parts(self):
        support = np.ones((3, 1, 2), dtype=bool)
        out = classify_support(support, np.ones((3, 1), bool), np.ones((3, 2), bool))
        self.assertEqual(out["vote_counts"].tolist(), [[3, 3]])
        self.assertEqual(int(out["dominant_label"][0]), -1)
        self.assertTrue(out["support_by_view"].all())

    def test_unavailable_prediction_is_not_negative_evidence(self):
        support = np.ones((4, 1, 1), dtype=bool)
        eligible = np.array([[1], [1], [0], [0]], bool)
        out = classify_support(support, np.ones((4, 1), bool), eligible)
        self.assertEqual(out["vote_counts"].tolist(), [[2]])
        self.assertEqual(out["eligible_view_count"].tolist(), [[2]])
        self.assertTrue(out["core"][0])

    def test_low_support_or_small_margin_not_core(self):
        support = np.zeros((4, 2, 2), bool)
        support[0, 0, 0] = True
        support[:, 1, 0] = True
        support[:3, 1, 1] = True
        out = classify_support(support, np.ones((4, 2), bool), np.ones((4, 2), bool), min_margin=.3)
        self.assertEqual(out["dominant_label"].tolist(), [0, 0])
        self.assertFalse(out["core"].any())

    def test_ids_match_sam_fallback_and_preserve_explicit(self):
        parts = normalize_plan([{"name": "wheel"}, {"id": "fender", "name": "Fender"}])
        self.assertEqual([p["id"] for p in parts], ["part_000", "fender"])
        with self.assertRaises(ValueError):
            normalize_plan([{"id": "x", "name": "A"}, {"id": "x", "name": "B"}])

    def test_face_signature_detects_reindexing(self):
        vertices = np.eye(3)
        self.assertNotEqual(mesh_signature(vertices, [[0, 1, 2]]), mesh_signature(vertices, [[1, 0, 2]]))

    def test_recipe_contract(self):
        good = {"code": "def build_part(params):\n    return []\n", "parameters": {"radius": .2}}
        self.assertEqual(validate_recipe(good)["parameters"]["radius"], .2)
        for code in ("def build_part():\n    return []", "import pathlib\ndef build_part(params):\n    return []"):
            with self.assertRaises(ValueError):
                validate_recipe({"code": code, "parameters": {}})
        with self.assertRaises(ValueError):
            validate_recipe({"code": good["code"], "parameters": {"x": float("nan")}})

if __name__ == "__main__":
    unittest.main()
