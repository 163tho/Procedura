from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openai_client import OpenAIChat, parse_chat_response, parse_structured_result

class Response(BytesIO):
    def __init__(self, data, content_type):
        super().__init__(data)
        self.headers = {"Content-Type": content_type}

def sse(*chunks):
    data = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
    return Response(data.encode(), "text/event-stream; charset=utf-8")

class TransportTests(unittest.TestCase):
    def test_streamed_text_and_trailing_usage(self):
        response = parse_chat_response(sse(
            {"choices": [{"delta": {"content": "hello "}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "world"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}))
        self.assertEqual(response["choices"][0]["message"]["content"], "hello world")
        self.assertEqual(response["usage"]["completion_tokens"], 2)

    def test_streamed_function_arguments_are_reassembled(self):
        response = parse_chat_response(sse(
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-a", "function": {"name": "review_part", "arguments": '{"verdict":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"accept"}'}}]}, "finish_reason": "tool_calls"}]}))
        result = parse_structured_result(response["choices"][0]["message"], "review_part")
        self.assertEqual(result["verdict"], "accept")

    def test_incomplete_stream_is_not_accepted(self):
        response = sse({"choices": [{"delta": {"content": "partial"}}]})
        with self.assertRaisesRegex(RuntimeError, "without a finish"):
            parse_chat_response(response)

    def test_nonstreaming_gateway_response(self):
        data = {"choices": [{"message": {"content": "done"}, "finish_reason": "stop"}]}
        self.assertEqual(parse_chat_response(Response(json.dumps(data).encode(), "application/json")), data)

    def test_endpoint_bearer_auth_and_compatibility_options(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": "offline-test-key", "OPENAI_BASE_URL": "https://gateway.example/v1",
            "PROCEDURA_REASONING_EFFORT": "high", "LLM_NO_STREAM_USAGE": "1"}, clear=True):
            response = Response(json.dumps({"choices": [{"message": {"content": "done"}, "finish_reason": "stop"}]}).encode(), "application/json")
            with patch("openai_client.urlrequest.urlopen", return_value=response) as mocked:
                client = OpenAIChat("configured-model", directory)
                client.generate([{"role": "user", "content": "test"}])
                request = mocked.call_args.args[0]
                self.assertEqual(request.full_url, "https://gateway.example/v1/chat/completions")
                self.assertEqual(request.get_header("Authorization"), "Bearer offline-test-key")
                body = json.loads(request.data)
                self.assertEqual(body["reasoning_effort"], "high")
                self.assertNotIn("stream_options", body)

    def test_auth_error_does_not_expose_key_or_provider_body(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"OPENAI_API_KEY": "offline-test-key"}, clear=True):
            failure = HTTPError("https://gateway.example", 401, "Unauthorized", {}, BytesIO(b"private provider data"))
            with patch("openai_client.urlrequest.urlopen", side_effect=failure):
                client = OpenAIChat("configured-model", directory)
                with self.assertRaises(RuntimeError) as caught:
                    client.generate([{"role": "user", "content": "test"}])
                self.assertIn("OPENAI_API_KEY", str(caught.exception))
                self.assertNotIn("offline-test-key", str(caught.exception))
                self.assertNotIn("private provider data", str(caught.exception))

if __name__ == "__main__":
    unittest.main()
