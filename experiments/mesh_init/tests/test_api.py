import json
import os
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import ModelAgent, GENERATE_SCHEMA
from evidence import read_json
from openai_client import OpenAIChat

def completion(content="", tools=None, finish="stop", usage=None):
    return {"choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content,
                         "tool_calls": tools or []}}],
            "usage": usage if usage is not None else {"prompt_tokens": 100, "completion_tokens": 20}}

class ApiTests(unittest.TestCase):
    def test_generation_image_conversion_usage_logs_and_budget(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory)
            image = root / "image.png"
            Image.new("RGB", (4, 4), "white").save(image)
            requests = []
            payload = {"parameters": {}, "code": "example", "note": ""}
            def transport(body):
                requests.append(body)
                return completion(tools=[{"type": "function", "function": {"name": "submit_part", "arguments": json.dumps(payload)}}], finish="tool_calls")
            client = ModelAgent("test-model", root / "api", max_calls=1, transport=transport)
            with self.assertRaises(ValueError):
                client.ask("submit_part", "prompt", [image] * 4, GENERATE_SCHEMA)
            self.assertEqual(client.calls, 0)
            self.assertEqual(client.ask("submit_part", "prompt", [image], GENERATE_SCHEMA), payload)
            self.assertEqual(client.calls, 1)
            self.assertEqual(read_json(root / "api/usage.json")[0]["usage"]["input_tokens"], 100)
            log = read_json(root / "api/call_0001_submit_part.request.json")
            self.assertNotIn("base64", json.dumps(log))
            self.assertNotIn("Authorization", json.dumps(log))
            body = requests[0]
            self.assertEqual(body["tools"][0]["function"]["name"], "submit_part")
            self.assertEqual(body["tool_choice"], "auto")
            self.assertFalse(body["parallel_tool_calls"])
            self.assertTrue(body["stream"])
            self.assertEqual(body["messages"][1]["content"][0]["type"], "image_url")
            self.assertTrue(body["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,"))
            with self.assertRaisesRegex(RuntimeError, "budget"):
                client.ask("submit_part", "prompt", [image], GENERATE_SCHEMA)
            self.assertEqual(len(requests), 1)

    def test_segmentation_preserves_existing_tool_text_protocol(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            expected = '<tool>{"name":"localize_parts","parameters":{"parts":[]}}</tool>'
            requests = []
            def transport(body):
                requests.append(body)
                return completion(content=expected)
            client = OpenAIChat("openai:gateway-model", directory, transport=transport)
            self.assertEqual(client.generate([{"role": "user", "content": [{"type": "text", "text": "localize"}]}]), expected)
            self.assertEqual(requests[0]["model"], "gateway-model")
            self.assertNotIn("tools", requests[0])
            self.assertNotIn("temperature", requests[0])

    def test_text_json_fallback_and_truncation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            client = ModelAgent("test-model", directory, transport=lambda body: completion(content='{"parameters":{},"code":"example","note":""}'))
            self.assertEqual(client.ask("submit_part", "prompt", [], GENERATE_SCHEMA)["code"], "example")
            client.transport = lambda body: completion(content="partial", finish="length")
            with self.assertRaisesRegex(ValueError, "truncated"):
                client.generate([{"role": "user", "content": "test"}])

    def test_retries_append_logs_instead_of_overwriting(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            factory = lambda: OpenAIChat("test-model", directory, transport=lambda body: completion(content="done"))
            factory().generate([{"role": "user", "content": "first"}])
            factory().generate([{"role": "user", "content": "second"}])
            self.assertEqual(len(list(Path(directory).glob("*.request.json"))), 2)
            self.assertEqual(len(read_json(Path(directory) / "usage.json")), 2)

if __name__ == "__main__":
    unittest.main()
