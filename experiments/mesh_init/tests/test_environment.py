import os
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli import load_project_env, parser, require_credentials
from openai_client import default_model, resolve_model

class EnvironmentTests(unittest.TestCase):
    def test_loads_gateway_key_url_and_procedura_model(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / ".env"
            path.write_text('export OPENAI_API_KEY="offline-test-key" # comment\nOPENAI_BASE_URL=https://gateway.example/v1\nPROCEDURA_MODEL=claude-sonnet-5-5\nANTHROPIC_API_KEY=ignored\n')
            load_project_env(path)
            self.assertEqual(os.environ["OPENAI_API_KEY"], "offline-test-key")
            self.assertEqual(os.environ["OPENAI_BASE_URL"], "https://gateway.example/v1")
            args = parser().parse_args(["segment", "--bundle", directory])
            self.assertEqual(args.model, "claude-sonnet-5-5")
            self.assertNotIn("ANTHROPIC_API_KEY", os.environ)
            require_credentials(args.model)

    def test_project_file_and_cli_override_stale_environment(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"OPENAI_API_KEY": "process-key", "PROCEDURA_MODEL": "process-model"}, clear=True):
            path = Path(directory) / ".env"
            path.write_text("OPENAI_API_KEY=file-key\nPROCEDURA_MODEL=file-model\n")
            load_project_env(path)
            self.assertEqual(os.environ["OPENAI_API_KEY"], "file-key")
            self.assertEqual(default_model(), "file-model")
            args = parser().parse_args(["segment", "--bundle", directory, "--model", "cli-model"])
            self.assertEqual(args.model, "cli-model")

    def test_native_anthropic_key_does_not_override_gateway_key(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "wrong-for-this-transport"}, clear=True):
            with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
                require_credentials("explicit-model")

    def test_model_fallback_and_transport_prefix(self):
        with patch.dict(os.environ, {"OPENAI_MODEL": "fallback-model"}, clear=True):
            self.assertEqual(default_model(), "fallback-model")
            self.assertEqual(resolve_model("openai:my-model"), "my-model")
            with self.assertRaises(ValueError):
                resolve_model("gemini:my-model")

    def test_blank_environment_can_be_filled_and_errors_do_not_echo_values(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=True):
            path = Path(directory) / ".env"
            path.write_text("OPENAI_API_KEY=file-key\n")
            load_project_env(path)
            self.assertEqual(os.environ["OPENAI_API_KEY"], "file-key")
            del os.environ["OPENAI_API_KEY"]
            path.write_text('OPENAI_API_KEY="private-test-value\n')
            with self.assertRaises(ValueError) as caught:
                load_project_env(path)
            self.assertNotIn("private-test-value", str(caught.exception))

if __name__ == "__main__":
    unittest.main()
