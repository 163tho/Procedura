import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli import archive_failed_masks
from evidence import write_json

class RetryTests(unittest.TestCase):
    def test_failed_view_is_preserved_before_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "masks/front"
            directory.mkdir(parents=True)
            write_json(directory / "mesh_init_status.json", {"status": "failed"})
            (directory / "request.json").write_text("existing evidence")
            archived = archive_failed_masks(root, directory)
            self.assertFalse(directory.exists())
            self.assertEqual((archived / "request.json").read_text(), "existing evidence")

    def test_completed_view_is_not_moved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "masks/front"
            directory.mkdir(parents=True)
            write_json(directory / "mesh_init_status.json", {"status": "completed"})
            with self.assertRaises(ValueError):
                archive_failed_masks(root, directory)
            self.assertTrue(directory.exists())

    def test_archive_rejects_paths_outside_bundle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "bundle"
            root.mkdir()
            outside = Path(temporary) / "outside"
            outside.mkdir()
            write_json(outside / "mesh_init_status.json", {"status": "failed"})
            with self.assertRaises(ValueError):
                archive_failed_masks(root, outside)
            self.assertTrue(outside.exists())


    def test_explicit_redo_preserves_completed_view(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "masks/front"
            directory.mkdir(parents=True)
            write_json(directory / "mesh_init_status.json", {"status": "completed"})
            (directory / "masks.npz").write_bytes(b"original mask data")
            archived = archive_failed_masks(root, directory, include_completed=True)
            self.assertFalse(directory.exists())
            self.assertEqual((archived / "masks.npz").read_bytes(), b"original mask data")
            self.assertEqual(archived.parent.name, "previous_segmentation")

if __name__ == "__main__":
    unittest.main()
