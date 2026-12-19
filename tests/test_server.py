"""HTTP-level tests for the OpenAI-compatible server, with a fake backend."""

import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from gemini_web import server
from gemini_web.client import AuthError, GeminiError


class FakeBackend:
    def __init__(self, answer="Bonjour"):
        self.lock = threading.RLock()
        self.answer = answer
        self.error = None
        self.calls = []

    def ensure(self):
        pass

    def health(self):
        return {"ready": True, "conversation_reused": True, "error": self.error}

    def plan_turn(self, messages):
        return False, messages

    def ask(self, prompt, on_delta=None, new_conversation=False):
        self.calls.append(prompt)
        if self.error is not None:
            raise self.error
        if on_delta:
            middle = max(1, len(self.answer) // 2)
            on_delta(self.answer[:middle])
            on_delta(self.answer[middle:])
        return self.answer


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self._old = (
            server.BACKEND,
            server.API_KEY,
            server.BIND_HOST,
            server.MAX_BODY_BYTES,
        )
        self.backend = FakeBackend()
        server.BACKEND = self.backend
        server.API_KEY = None
        server.BIND_HOST = "127.0.0.1"
        server.MAX_BODY_BYTES = 10 * 1024 * 1024
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True
        )
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        (
            server.BACKEND,
            server.API_KEY,
            server.BIND_HOST,
            server.MAX_BODY_BYTES,
        ) = self._old

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5
        )
        data = None
        if body is not None:
            if isinstance(body, bytes):
                data = body
            else:
                data = json.dumps(body).encode("utf-8")
        sent = {"Content-Type": "application/json"}
        if data is not None:
            sent["Content-Length"] = str(len(data))
        if headers:
            sent.update(headers)
        connection.request(method, path, body=data, headers=sent)
        response = connection.getresponse()
        raw = response.read()
        result = (
            response.status,
            raw,
            {key.lower(): value for key, value in response.getheaders()},
        )
        connection.close()
        return result

    @staticmethod
    def chat_payload(**extra):
        payload = {
            "model": "gemini-web",
            "messages": [{"role": "user", "content": "Hi"}],
        }
        payload.update(extra)
        return payload


class EndpointsTest(ServerTestCase):
    def test_health_reports_status_and_session(self):
        status, raw, _ = self.request("GET", "/health")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["status"], "ok")
        self.assertTrue(data["session"]["ready"])

    def test_models_lists_gemini_web(self):
        status, raw, _ = self.request("GET", "/v1/models")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["data"][0]["id"], "gemini-web")

    def test_chat_completion(self):
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", self.chat_payload()
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        choice = data["choices"][0]
        self.assertEqual(choice["message"]["content"], "Bonjour")
        self.assertEqual(choice["finish_reason"], "stop")
        self.assertEqual(data["usage"]["total_tokens"],
                         data["usage"]["prompt_tokens"]
                         + data["usage"]["completion_tokens"])

    def test_streaming_completion(self):
        status, raw, headers = self.request(
            "POST", "/v1/chat/completions", self.chat_payload(stream=True)
        )
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["content-type"])
        text = raw.decode("utf-8")
        self.assertIn("data: [DONE]", text)
        contents = []
        for line in text.splitlines():
            if not line.startswith("data: {"):
                continue
            frame = json.loads(line[len("data: "):])
            delta = frame["choices"][0]["delta"]
            if delta.get("content"):
                contents.append(delta["content"])
        self.assertEqual("".join(contents), "Bonjour")

    def test_tool_call(self):
        self.backend.answer = (
            '{"tool_calls":[{"name":"read","arguments":{"path":"a.txt"}}]}'
        )
        payload = self.chat_payload(
            tools=[
                {
                    "type": "function",
                    "function": {"name": "read", "parameters": {"type": "object"}},
                }
            ]
        )
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", payload
        )
        self.assertEqual(status, 200)
        choice = json.loads(raw)["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        call = choice["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "read")
        self.assertEqual(json.loads(call["function"]["arguments"]),
                         {"path": "a.txt"})

    def test_unknown_route_is_404(self):
        status, raw, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(raw))

    def test_backend_errors_are_mapped(self):
        self.backend.error = AuthError("expired")
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", self.chat_payload()
        )
        self.assertEqual(status, 401)
        self.backend.error = GeminiError("upstream down")
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", self.chat_payload()
        )
        self.assertEqual(status, 502)


class ValidationTest(ServerTestCase):
    def test_invalid_json_is_400(self):
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", b"{not json"
        )
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(raw))

    def test_non_object_body_is_400(self):
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", [1, 2, 3]
        )
        self.assertEqual(status, 400)

    def test_messages_must_be_objects_with_role(self):
        for messages in ("hello", ["hello"], [{"content": "no role"}]):
            status, raw, _ = self.request(
                "POST",
                "/v1/chat/completions",
                {"model": "gemini-web", "messages": messages},
            )
            self.assertEqual(status, 400, messages)
            self.assertIn("error", json.loads(raw))

    def test_tools_must_be_a_list(self):
        status, raw, _ = self.request(
            "POST",
            "/v1/chat/completions",
            self.chat_payload(tools={"type": "function"}),
        )
        self.assertEqual(status, 400)

    def test_oversized_body_is_413(self):
        server.MAX_BODY_BYTES = 16
        status, raw, _ = self.request(
            "POST", "/v1/chat/completions", self.chat_payload()
        )
        self.assertEqual(status, 413)
        self.assertIn("too large", json.loads(raw)["error"]["message"])

    def test_bad_content_length_is_400(self):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5
        )
        connection.putrequest("POST", "/v1/chat/completions")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", "abc")
        connection.endheaders()
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, 400)
        self.assertIn("error", json.loads(raw))


class SecurityTest(ServerTestCase):
    def test_api_key_when_configured(self):
        server.API_KEY = "secret-key"
        status, _, _ = self.request("GET", "/health")
        self.assertEqual(status, 401)

        status, _, _ = self.request(
            "GET", "/health", headers={"Authorization": "Bearer wrong"}
        )
        self.assertEqual(status, 401)

        status, _, _ = self.request(
            "GET", "/health", headers={"Authorization": "Bearer secret-key"}
        )
        self.assertEqual(status, 200)

        status, _, _ = self.request(
            "GET", "/health", headers={"X-API-Key": "secret-key"}
        )
        self.assertEqual(status, 200)

        status, _, _ = self.request(
            "POST",
            "/v1/chat/completions",
            self.chat_payload(),
            headers={"Authorization": "Bearer secret-key"},
        )
        self.assertEqual(status, 200)

    def test_preflight_does_not_require_key(self):
        server.API_KEY = "secret-key"
        status, _, headers = self.request(
            "OPTIONS",
            "/v1/chat/completions",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
            },
        )
        self.assertEqual(status, 204)
        self.assertEqual(
            headers.get("access-control-allow-origin"), "http://localhost:3000"
        )
        allowed = headers.get("access-control-allow-headers", "")
        self.assertIn("Authorization", allowed)
        self.assertNotEqual(allowed.strip(), "*")

    def test_foreign_host_header_is_rejected(self):
        status, raw, _ = self.request(
            "GET", "/health", headers={"Host": "evil.example:8765"}
        )
        self.assertEqual(status, 403)
        self.assertIn("error", json.loads(raw))

    def test_local_host_headers_are_accepted(self):
        for host in (
            f"127.0.0.1:{self.port}",
            f"localhost:{self.port}",
            "localhost",
            f"[::1]:{self.port}",
        ):
            status, _, _ = self.request(
                "GET", "/health", headers={"Host": host}
            )
            self.assertEqual(status, 200, host)

    def test_cors_allows_only_local_origins(self):
        status, _, headers = self.request(
            "GET", "/v1/models", headers={"Origin": "http://localhost:5173"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers.get("access-control-allow-origin"),
            "http://localhost:5173",
        )
        status, _, headers = self.request(
            "GET", "/v1/models", headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)

    def test_non_loopback_bind_skips_host_restriction(self):
        server.BIND_HOST = "0.0.0.0"
        status, _, _ = self.request(
            "GET", "/health", headers={"Host": "my-machine.lan:8765"}
        )
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
