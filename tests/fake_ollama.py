"""
A tiny fake Ollama server for tests. Not part of the product.

It speaks the parts of the Ollama HTTP API that pcaid uses, including chunked
line-by-line streaming of /api/chat (text, thinking and tool calls), model
downloads (/api/pull) and deletion (/api/delete). It records every request so
tests can check exactly what was sent.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeOllama:
    def __init__(
        self,
        models=("qwen3.5:4b",),
        reply_chunks=("Hello", " there"),
        thinking_chunks=(),
        capabilities=("completion", "thinking", "tools"),
        thinking_meta=None,
        error_after_first_chunk=None,
        hold_before_done=None,
        loaded_context=8192,
        preload_error=None,
        script=None,
        pull_error=None,
        delete_error=None,
        pull_events=None,
        version="0.40.19",
    ):
        self.models = list(models)
        self.version = version
        self.invalid_tool_messages = []
        self.reply_chunks = list(reply_chunks)
        self.thinking_chunks = list(thinking_chunks)
        self.capabilities = list(capabilities)
        self.thinking_meta = (thinking_meta if thinking_meta is not None
                              else {"values": [False, True], "default": True})
        self.error_after_first_chunk = error_after_first_chunk
        self.hold_before_done = hold_before_done
        self.loaded_context = loaded_context
        self.preload_error = preload_error
        self.script = list(script or [])
        self.pull_error = pull_error
        self.delete_error = delete_error
        self.pull_events = pull_events or [
            {"status": "pulling manifest"},
            {"status": "downloading", "total": 100, "completed": 50},
            {"status": "success"},
        ]
        self.requests = []  # (method, path, json body or None)
        self._chat_index = 0

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(
            target=lambda: self._server.serve_forever(poll_interval=0.01), daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    # -- inspection helpers -------------------------------------------------

    def knows(self, model):
        """Real Ollama treats 'name' as 'name:latest'."""
        return model in self.models or (
            model is not None and ":" not in model and f"{model}:latest" in self.models)

    def chat_requests(self):
        """Real questions (requests that carry messages)."""
        return [body for method, path, body in self.requests
                if path == "/api/chat" and body and body.get("messages")]

    def preload_requests(self):
        """Requests that only load the model (a chat request with no messages)."""
        return [body for method, path, body in self.requests
                if path == "/api/chat" and body is not None and body.get("messages") == []]

    def unload_requests(self):
        return [body for method, path, body in self.requests
                if path == "/api/generate" and body and body.get("keep_alive") == 0]

    def pull_requests(self):
        return [body for method, path, body in self.requests
                if path == "/api/pull" and body]

    def delete_requests(self):
        return [body for method, path, body in self.requests
                if path == "/api/delete" and body]

    # -- handler ------------------------------------------------------------

    def _next_script(self):
        if self._chat_index < len(self.script):
            entry = self.script[self._chat_index]
            self._chat_index += 1
            return entry
        return None

    def _make_handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # needed for chunked streaming

            def log_message(self, *args):  # keep test output quiet
                pass

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                return json.loads(raw) if raw else None

            def _send_json(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _chunk(self, payload):
                data = (json.dumps(payload) + "\n").encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            def _not_found(self, model):
                self._send_json(404, {"error": f"model '{model}' not found"})

            def do_GET(self):
                fake.requests.append(("GET", self.path, None))
                if self.path == "/api/version":
                    self._send_json(200, {"version": fake.version})
                elif self.path == "/api/tags":
                    self._send_json(200, {"models": [{"name": name} for name in fake.models]})
                elif self.path == "/api/ps":
                    self._send_json(200, {"models": [
                        {"name": name, "model": name, "context_length": fake.loaded_context}
                        for name in fake.models]})
                else:
                    self._send_json(404, {"error": "unknown path"})

            def do_DELETE(self):
                body = self._body()
                fake.requests.append(("DELETE", self.path, body))
                model = (body or {}).get("model")
                if self.path != "/api/delete":
                    return self._send_json(404, {"error": "unknown path"})
                if fake.delete_error:
                    return self._send_json(500, {"error": fake.delete_error})
                if model in fake.models:
                    fake.models.remove(model)
                    self._send_json(200, {"status": "success"})
                else:
                    self._not_found(model)

            def do_POST(self):
                body = self._body()
                fake.requests.append(("POST", self.path, body))
                model = (body or {}).get("model")
                if self.path == "/api/show":
                    if not fake.knows(model):
                        return self._not_found(model)
                    info = {"capabilities": fake.capabilities}
                    if "thinking" in fake.capabilities:
                        info["thinking"] = fake.thinking_meta
                    self._send_json(200, info)
                elif self.path == "/api/generate":
                    self._send_json(200, {"model": model, "done": True})
                elif self.path == "/api/pull":
                    self._stream_pull(model)
                elif self.path == "/api/chat":
                    if not fake.knows(model):
                        return self._not_found(model)
                    # Contract check: Ollama's tool-result message carries
                    # "tool_name" (not OpenAI's "tool_call_id").
                    for message in body.get("messages") or []:
                        if message.get("role") == "tool" and not message.get("tool_name"):
                            fake.invalid_tool_messages.append(message)
                    if body.get("messages") == []:  # Ollama's "just load the model"
                        if fake.preload_error:
                            return self._send_json(500, {"error": fake.preload_error})
                        return self._send_json(200, {
                            "model": model, "message": {"role": "assistant", "content": ""},
                            "done": True, "done_reason": "load"})
                    self._stream_chat(model, body)
                else:
                    self._send_json(404, {"error": "unknown path"})

            def _stream_pull(self, model):
                if fake.pull_error:
                    self._send_json(500, {"error": fake.pull_error})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for event in fake.pull_events:
                        self._chunk(event)
                    if model not in fake.models:
                        fake.models.append(model)
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _stream_chat(self, model, body):
                entry = fake._next_script() or {}
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for piece in entry.get("thinking", fake.thinking_chunks):
                        self._chunk({"model": model, "message": {
                            "role": "assistant", "content": "", "thinking": piece},
                            "done": False})

                    content = entry.get("content")
                    chunks = entry.get("content_chunks")
                    if chunks is None:
                        if "content" in entry:
                            chunks = [content]
                        elif "tool_calls" in entry:
                            chunks = []
                        else:
                            chunks = list(fake.reply_chunks)
                    for index, piece in enumerate(chunks):
                        self._chunk({"model": model, "message": {
                            "role": "assistant", "content": piece}, "done": False})
                        if index == 0 and (entry.get("error") or fake.error_after_first_chunk):
                            message = entry.get("error") or fake.error_after_first_chunk
                            self._chunk({"error": message})
                            self.wfile.write(b"0\r\n\r\n")
                            return

                    calls = entry.get("tool_calls")
                    if calls:
                        self._chunk({"model": model, "message": {
                            "role": "assistant", "content": "", "tool_calls": [
                                {"function": {"name": call["name"],
                                              "arguments": call.get("arguments", {})}}
                                for call in calls]}, "done": False})

                    if fake.hold_before_done is not None:
                        fake.hold_before_done.wait(timeout=5)
                    self._chunk({
                        "model": model, "message": {"role": "assistant", "content": ""},
                        "done": True, "done_reason": "stop",
                        "load_duration": 1_000_000_000, "prompt_eval_count": 30,
                        "eval_count": 40, "eval_duration": 2_000_000_000,
                    })
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client hung up mid-stream, which is what some tests do

        return Handler
