import sys
import tempfile
from pathlib import Path
import unittest
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evidence import fuse_bundle, load_bundle, load_labels, mesh_signature, normalize_plan, sha256, write_json
from cli import attach_masks

class BundleTests(unittest.TestCase):
    def make_bundle(self, root):
        vertices = np.array([[x, y, z] for z in (0, 1, 2, 3) for x, y in ((0, 0), (1, 0), (0, 1))], float)
        faces = np.arange(12).reshape(4, 3)
        np.savez_compressed(root / "source_mesh.npz", vertices=vertices, faces=faces)
        write_json(root / "cameras.json", {"views": []})
        parts = normalize_plan([{"id": "wheel", "name": "Wheel"}, {"id": "fender", "name": "Fender"}])
        views = []
        for name in ("a", "b"):
            directory = root / "views" / name
            directory.mkdir(parents=True)
            Image.new("RGB", (2, 2), "white").save(directory / "image.png")
            np.save(directory / "face_map.npy", np.array([[0, 1], [-1, -1]], dtype=np.int32))
            # Face 2 is subpixel, but its visible centroid samples pixel 0.
            # Face 3 is occluded and must not get a vote.
            np.save(directory / "face_samples.npy", np.array([0, 1, 0, -1], dtype=np.int32))
            masks_directory = root / "masks" / name
            masks_directory.mkdir(parents=True)
            masks = np.zeros((2, 2, 2), bool)
            masks[0, 0, 1] = True  # Reversed IDs: fender first.
            masks[1, 0, 0] = True
            np.savez_compressed(masks_directory / "masks.npz", masks=masks, part_ids=np.array(["fender", "wheel"]))
            write_json(masks_directory / "results.json", {"parts": [{"id": "wheel", "status": "accepted"},
                                                                   {"id": "fender", "status": "accepted"}]})
            views.append({"id": name, "image_file": f"views/{name}/image.png",
                          "face_map_file": f"views/{name}/face_map.npy",
                          "face_samples_file": f"views/{name}/face_samples.npy",
                          "masks_file": f"masks/{name}/masks.npz",
                          "image_sha256": sha256(directory / "image.png"),
                          "face_map_sha256": sha256(directory / "face_map.npy"),
                          "face_samples_sha256": sha256(directory / "face_samples.npy")})
        manifest = {"schema_version": 1, "geometry_file": "source_mesh.npz", "geometry_sha256": sha256(root / "source_mesh.npz"),
                    "face_index_signature": mesh_signature(vertices, faces), "cameras_sha256": sha256(root / "cameras.json"),
                    "views": views, "parts": parts}
        write_json(root / "manifest.json", manifest)

    def test_fusion_subpixel_visibility_and_reordered_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            report = fuse_bundle(root)
            _, manifest, _, _ = load_bundle(root)
            labels = load_labels(root, manifest)
            self.assertEqual(labels["dominant_label"].tolist(), [0, 1, 0, -1])
            self.assertEqual(labels["core"].tolist(), [True, True, True, False])
            self.assertEqual(report["unobserved_faces"], 1)
            self.assertTrue((root / "previews/a_labels.png").exists())

    def test_tampered_projection_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            np.save(root / "views/a/face_map.npy", np.zeros((2, 2), np.int32))
            with self.assertRaisesRegex(ValueError, "Face map changed"):
                fuse_bundle(root)

    def test_unreviewed_masks_abstain_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            for name in ("a", "b"):
                write_json(root / f"masks/{name}/results.json",
                           {"parts": [{"id": "wheel", "status": "needs_review"}, {"id": "fender", "status": "accepted"}]})
            fuse_bundle(root)
            _, manifest, _, _ = load_bundle(root)
            labels = load_labels(root, manifest)
            self.assertEqual(labels["vote_counts"][:, 0].tolist(), [0, 0, 0, 0])

    def test_attach_requires_exact_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            result = root / "external"
            result.mkdir()
            Image.new("RGB", (2, 2), "black").save(result / "image.png")
            with self.assertRaisesRegex(ValueError, "exact prepared view"):
                attach_masks(root, "a", result)

    def test_semantic_view_labels_do_not_change_projection(self):
        from evidence import label_views, view_label
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            before = {name: sha256(root / name) for name in ("manifest.json", "cameras.json", "source_mesh.npz", "views/a/face_map.npy")}
            result = label_views(root, {"a": "front_left", "b": "back_right"})
            _, manifest, _, _ = load_bundle(root)
            self.assertEqual(view_label(manifest, "a"), "front_left")
            self.assertEqual(result["labels"]["b"], "back_right")
            for name, digest in before.items():
                self.assertEqual(sha256(root / name), digest)
            self.assertTrue((root / "previews/named_views/front_left.png").is_file())
            self.assertTrue((root / "previews/views.png").is_file())

    def test_unassigned_view_ids_are_not_semantic_labels(self):
        from evidence import view_label
        self.assertEqual(view_label({"views": [{"id": "front_right"}]}, "front_right"),
                         "camera_000 (orientation unassigned)")

    def test_view_rename_and_swap_preserve_masks_and_votes(self):
        from view_orientation import rename_views
        from evidence import read_json
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            fuse_bundle(root)
            _, before, _, _ = load_bundle(root)
            votes = load_labels(root, before)["vote_counts"].copy()
            geometry_hash = sha256(root / "source_mesh.npz")
            original_masks = {v["id"]: sha256(root / v["masks_file"]) for v in before["views"]}
            rename_views(root, {"a": "front_left", "b": "back_right"})
            report = rename_views(root, {"front_left": "back_right", "back_right": "front_left"})
            _, after, _, _ = load_bundle(root)
            self.assertEqual([v["id"] for v in after["views"]], ["back_right", "front_left"])
            self.assertEqual(sha256(root / "source_mesh.npz"), geometry_hash)
            evidence = load_labels(root, after)
            np.testing.assert_array_equal(evidence["vote_counts"], votes)
            self.assertEqual(evidence["view_ids"].tolist(), ["back_right", "front_left"])
            self.assertEqual(sha256(root / after["views"][0]["masks_file"]), original_masks["a"])
            self.assertTrue(Path(report["backup"]).joinpath("manifest.json").is_file())
            fuse_bundle(root)
            np.testing.assert_array_equal(load_labels(root, load_bundle(root)[1])["vote_counts"], votes)

    def test_new_segmentation_requires_refusion(self):
        from evidence import read_json
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            fuse_bundle(root)
            manifest = read_json(root / "manifest.json")
            manifest["labels_stale"] = True
            write_json(root / "manifest.json", manifest)
            with self.assertRaisesRegex(ValueError, "run fuse again"):
                load_labels(root, load_bundle(root)[1])
            fuse_bundle(root)
            self.assertNotIn("labels_stale", load_bundle(root)[1])
            load_labels(root, load_bundle(root)[1])

if __name__ == "__main__":
    unittest.main()
