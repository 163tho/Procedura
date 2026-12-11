from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import ModelAgent, GENERATE_SCHEMA
from cli import main
from openai_client import OpenAIChat
from test_openai_transport import Response

class NativeTransportTests(unittest.TestCase):
    def test_native_endpoint_uses_openai_setting_with_native_headers_and_body(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": "offline-key", "OPENAI_BASE_URL": "https://api.anthropic.com/v1"}, clear=True):
            image = Path(directory) / "image.png"
            Image.new("RGB", (4, 4)).save(image)
            reply = {"id": "message-1", "content": [{"type": "text", "text": "<tool>{}</tool>"}],
                     "stop_reason": "end_turn", "usage": {"input_tokens": 30, "output_tokens": 8}}
            with patch("openai_client.urlrequest.urlopen", return_value=Response(json.dumps(reply).encode(), "application/json")) as mocked:
                client = OpenAIChat("claude-haiku-5-5", Path(directory) / "api")
                value = client.generate([{"role": "system", "content": "System instructions"},
                    {"role": "user", "content": [{"type": "image", "image": str(image)}, {"type": "text", "text": "segment"}]}])
                request = mocked.call_args.args[0]
                self.assertEqual(request.full_url, "https://api.anthropic.com/v1/messages")
                self.assertEqual(request.get_header("X-api-key"), "offline-key")
                self.assertEqual(request.get_header("Anthropic-version"), "2023-06-01")
                self.assertIsNone(request.get_header("Authorization"))
                body = json.loads(request.data)
                self.assertEqual(body["system"], "System instructions")
                self.assertEqual(body["messages"][0]["content"][0]["type"], "image")
                self.assertEqual(body["messages"][0]["content"][0]["source"]["media_type"], "image/png")
                self.assertEqual(body["max_tokens"], 8192)
                self.assertFalse(body["stream"])
                self.assertNotIn("stream_options", body)
                self.assertNotIn("max_completion_tokens", body)
                self.assertEqual(value, "<tool>{}</tool>")
                self.assertEqual(client.usage[0]["usage"]["input_tokens"], 30)

    def test_native_structured_results_are_normalized(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": "offline-key", "OPENAI_BASE_URL": "https://api.anthropic.com/v1"}, clear=True):
            payload = {"code": "example", "parameters": {}, "note": ""}
            reply = {"content": [{"type": "thinking", "thinking": "not part of the answer"},
                                 {"type": "tool_use", "id": "tool-1", "name": "submit_part", "input": payload}],
                     "stop_reason": "tool_use", "usage": {"input_tokens": 12, "output_tokens": 4}}
            with patch("openai_client.urlrequest.urlopen", return_value=Response(json.dumps(reply).encode(), "application/json")) as mocked:
                client = ModelAgent("claude-haiku-5-5", directory)
                self.assertEqual(client.ask("submit_part", "build", [], GENERATE_SCHEMA), payload)
                body = json.loads(mocked.call_args.args[0].data)
                self.assertEqual(body["tools"][0]["input_schema"], GENERATE_SCHEMA)
                self.assertEqual(body["tool_choice"]["type"], "auto")

    def test_check_api_is_read_only_and_does_not_count_generation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": "offline-key", "OPENAI_BASE_URL": "https://api.anthropic.com/v1"}, clear=True):
            with patch("openai_client.urlrequest.urlopen", return_value=Response(b'{"data":[{"id":"test-model"}]}', "application/json")) as mocked:
                client = OpenAIChat("test-model", directory)
                self.assertEqual(client.check_api()["status"], "authenticated")
                self.assertEqual(client.calls, 0)
                self.assertEqual(mocked.call_args.args[0].get_method(), "GET")
                self.assertTrue(mocked.call_args.args[0].full_url.endswith("/models"))

    def test_explicit_env_file_overrides_stale_exported_values(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": "stale-key", "OPENAI_BASE_URL": "https://stale.example/v1",
            "PROCEDURA_MODEL": "stale-model"}, clear=True):
            path = Path(directory) / ".env"
            path.write_text("OPENAI_API_KEY=file-key\nOPENAI_BASE_URL=https://api.anthropic.com/v1\nPROCEDURA_MODEL=file-model\n")
            with patch("cli.OpenAIChat") as constructor, redirect_stdout(StringIO()):
                constructor.return_value.check_api.return_value = {"status": "authenticated"}
                main(["check-api", "--env-file", str(path)])
                self.assertEqual(constructor.call_args.args[0], "file-model")
                self.assertEqual(os.environ["OPENAI_API_KEY"], "file-key")
                self.assertEqual(os.environ["OPENAI_BASE_URL"], "https://api.anthropic.com/v1")

    def test_default_project_file_overrides_stale_exported_credentials(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": "stale-key", "OPENAI_BASE_URL": "https://stale.example/v1",
            "PROCEDURA_MODEL": "stale-model"}, clear=True):
            project = Path(directory)
            here = project / "experiments/mesh_init"
            here.mkdir(parents=True)
            (project / ".env").write_text("OPENAI_API_KEY=project-key\nOPENAI_BASE_URL=https://api.anthropic.com/v1\nPROCEDURA_MODEL=project-model\n")
            output = StringIO()
            with patch("cli.HERE", here), patch("cli.OpenAIChat") as constructor, redirect_stdout(output):
                constructor.return_value.check_api.return_value = {"status": "authenticated"}
                main(["check-api"])
                self.assertEqual(constructor.call_args.args[0], "project-model")
                self.assertEqual(os.environ["OPENAI_API_KEY"], "project-key")
                self.assertEqual(os.environ["OPENAI_BASE_URL"], "https://api.anthropic.com/v1")
            self.assertIn(str(project / ".env"), output.getvalue())
            self.assertNotIn("project-key", output.getvalue())

    def test_blank_project_credential_does_not_reuse_stale_export(self):
        from cli import load_project_env, require_credentials
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"OPENAI_API_KEY": "stale-key"}, clear=True):
            path = Path(directory) / ".env"
            path.write_text("OPENAI_API_KEY=\n")
            load_project_env(path)
            with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
                require_credentials("test-model")

if __name__ == "__main__":
    unittest.main()
