import tempfile
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orientation_profiles import remember_orientation, select_orientation

class ProfileTests(unittest.TestCase):
    def test_exact_mesh_orientation_is_remembered(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "profiles.json"
            remember_orientation("a" * 64, 0, "+x", profile_file=file)
            self.assertEqual(select_orientation("a" * 64, 0, profile_file=file), ("+x", "remembered"))
            self.assertEqual(select_orientation("a" * 64, 360, profile_file=file), ("+x", "remembered"))

    def test_other_mesh_or_yaw_does_not_inherit_wrong_orientation(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "profiles.json"
            remember_orientation("a" * 64, 0, "+x", profile_file=file)
            self.assertEqual(select_orientation("b" * 64, 0, profile_file=file), (None, "unassigned"))
            self.assertEqual(select_orientation("a" * 64, 90, profile_file=file), (None, "unassigned"))

    def test_explicit_axis_overrides_remembered_choice(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "profiles.json"
            remember_orientation("a" * 64, 0, "+x", profile_file=file)
            self.assertEqual(select_orientation("a" * 64, 0, "-y", profile_file=file), ("-y", "explicit"))

if __name__ == "__main__":
    unittest.main()
