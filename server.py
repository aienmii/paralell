#!/usr/bin/env python3
"""Parallel: a local, dependency-free, streaming model comparison server."""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import select
import socket
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union
from urllib.parse import parse_qs, urlsplit

import evaluation

__version__ = "2.0.0"
WEB = Path(__file__).parent / "web"
MAX_BODY = 2 * 1024 * 1024
MAX_CONNECTIONS = 64          # simultaneously served connections (all kinds of request)
REQUEST_TIMEOUT = 30          # seconds to receive a request before the connection is dropped
DEMO_MODELS = ["demo/concise", "demo/detailed", "demo/practical"]
THINK_LEVELS = {"low", "medium", "high"}


class ProviderError(Exception):
    pass


def ollama_address():
    address = urlsplit(os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"))
    if (address.scheme != "http" or address.hostname not in {"localhost", "127.0.0.1", "::1"}
            or address.username or address.password or address.path not in {"", "/"}
            or address.query or address.fragment):
        raise ProviderError("OLLAMA_HOST must be a local HTTP address, for example http://127.0.0.1:11434.")
    return address.hostname, address.port or 11434


def connection(provider, timeout=15):
    if provider == "ollama":
        host, port = ollama_address()
        return http.client.HTTPConnection(host, port, timeout=timeout), {}
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        raise ProviderError("Set GROQ_API_KEY in your terminal and restart Parallel to use Groq.")
    return http.client.HTTPSConnection("api.groq.com", timeout=timeout), {"Authorization": "Bearer " + key}


def provider_failure(status):
    if status in {401, 403}:
        return "Provider access denied. Check your API key and model permissions."
    if status == 404:
        return "Model or endpoint not found. Refresh the model list and check that the model is installed."
    if status == 429:
        return "Provider rate limit reached. Wait a moment, then try again."
    return f"Provider returned HTTP {status}. Check the model server and try again."


def list_models(provider):
    conn, headers = connection(provider, timeout=8)
    try:
        path = "/api/tags" if provider == "ollama" else "/openai/v1/models"
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ProviderError(provider_failure(response.status))
        data = json.loads(response.read(MAX_BODY))
        rows = data.get("models", []) if provider == "ollama" else data.get("data", [])
        models = []
        for row in rows:
            name = row.get("name") if provider == "ollama" else row.get("id")
            # Groq also lists transcription, moderation and speech-only models.
            if not isinstance(name, str) or row.get("active") is False:
                continue
            if provider == "groq" and any(x in name.lower() for x in ("whisper", "tts", "orpheus", "guard")):
                continue
            details = row.get("details") if isinstance(row.get("details"), dict) else {}
            models.append({"id": name, "size": row.get("size", 0),
                           "parameters": details.get("parameter_size"), "quantization": details.get("quantization_level"),
                           "family": details.get("family")})
        return sorted(models, key=lambda x: x["id"])
    finally:
        conn.close()


@dataclass
class ChatRequest:
    provider: str
    model: str
    messages: List[Dict[str, str]]
    temperature: float
    think: Union[None, bool, str] = None
    num_predict: Optional[int] = None
    seed: Optional[int] = None
    num_ctx: Optional[int] = None


def _bounded_int(value: Any, low: int, high: int, name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}.")
    return value


def validate_chat(body: Any) -> ChatRequest:
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object.")
    provider = body.get("provider", "ollama")
    if provider not in {"ollama", "groq", "demo"}:
        raise ValueError("Unknown provider.")
    model = body.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/@+\-]{0,199}", model):
        raise ValueError("Choose a valid model.")
    messages = body.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 400:
        raise ValueError("Send between 1 and 400 messages. Start a new chat if the history is full.")
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"system", "user", "assistant"}:
            raise ValueError("Invalid message role.")
        if not isinstance(message.get("content"), str) or len(message["content"]) > 100_000:
            raise ValueError("Each message must be text of at most 100,000 characters.")
    if messages[-1]["role"] != "user" or not messages[-1]["content"].strip():
        raise ValueError("The last message must be a nonempty user prompt.")
    temperature = body.get("temperature", 0.7)
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
        raise ValueError("Temperature must be between 0 and 2.")
    think = body.get("think")
    if think is not None and not isinstance(think, bool) and think not in THINK_LEVELS:
        raise ValueError("think must be true, false, \"low\", \"medium\" or \"high\".")
    return ChatRequest(provider, model, [{"role": m["role"], "content": m["content"]} for m in messages], temperature, think,
                       _bounded_int(body.get("num_predict"), 1, 32768, "num_predict"),
                       _bounded_int(body.get("seed"), 0, 2 ** 31 - 1, "seed"),
                       _bounded_int(body.get("num_ctx"), 512, 131072, "num_ctx"))


def demo_stream(model, messages):
    if model not in DEMO_MODELS:
        raise ProviderError("Choose a demo model.")
    prompt = messages[-1]["content"]
    turn = sum(m["role"] == "user" for m in messages)
    intro = "This is a **simulated response** for testing the interface. No AI model was called.\n\n"
    answers = {
        "demo/concise": "### A concise approach\nStart with the main goal, choose the smallest useful next step, and check the result.\n\nYour prompt:\n> " + prompt.replace("\n", "\n> "),
        "demo/detailed": "### Break it down\n1. Clarify the outcome you want.\n2. List the constraints that matter.\n3. Compare a few possible approaches.\n4. Test the strongest option and improve it.\n\nThis panel keeps its own conversation history.",
        "demo/practical": "### Try this next\n- Make a small first version.\n- Test it with a real example.\n- Record what worked and what needs changing.\n\n```python\nsteps = ['build', 'test', 'improve']\nfor step in steps:\n    print(step)\n```",
    }
    text = intro + answers[model] + f"\n\n*Conversation turn {turn} · demo only*"
    for word in re.findall(r"\S+\s*", text):
        time.sleep(0.018)
        yield {"type": "delta", "text": word}
    yield {"type": "done", "tokens": None}


def ollama_stats(data: Dict[str, Any]) -> Dict[str, Any]:
    """Timing and token counts from the final Ollama object (durations are nanoseconds)."""
    ms = lambda key: round(data[key] / 1e6, 1) if isinstance(data.get(key), (int, float)) else None  # noqa: E731
    tokens, eval_ns = data.get("eval_count"), data.get("eval_duration")
    speed = round(tokens / (eval_ns / 1e9), 2) if isinstance(tokens, int) and isinstance(eval_ns, (int, float)) and eval_ns > 0 else None
    return {"promptTokens": data.get("prompt_eval_count"), "tokens": tokens, "loadMs": ms("load_duration"),
            "promptMs": ms("prompt_eval_duration"), "evalMs": ms("eval_duration"), "totalMs": ms("total_duration"),
            "tokensPerSecond": speed}


def request_payload(req: ChatRequest) -> Tuple[str, Dict[str, Any]]:
    """Path and JSON body for the chosen provider."""
    payload: Dict[str, Any] = {"model": req.model, "messages": req.messages, "stream": True}
    if req.provider == "ollama":
        options: Dict[str, Any] = {"temperature": req.temperature}
        for name in ("num_predict", "seed", "num_ctx"):
            if getattr(req, name) is not None:
                options[name] = getattr(req, name)
        payload["options"] = options
        if req.think is not None:
            payload["think"] = req.think
        return "/api/chat", payload
    payload["temperature"] = req.temperature
    payload["max_completion_tokens"] = req.num_predict or 4096
    if req.seed is not None:
        payload["seed"] = req.seed
    return "/openai/v1/chat/completions", payload


def ollama_events(data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    """Events for one Ollama NDJSON object and whether the answer is finished."""
    events: List[Dict[str, Any]] = []
    message = data.get("message") or {}
    if message.get("thinking"):
        events.append({"type": "thinking", "text": message["thinking"]})
    if message.get("content"):
        events.append({"type": "delta", "text": message["content"]})
    if not data.get("done"):
        return events, False
    stats = ollama_stats(data)
    events.append({"type": "done", "tokens": stats["tokens"], "reason": data.get("done_reason"), "stats": stats})
    return events, True


def groq_events(data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    """Events for one Groq SSE payload and whether the answer is finished."""
    choices = data.get("choices", [])
    if not choices:
        return [], False
    events: List[Dict[str, Any]] = []
    delta = choices[0].get("delta", {}).get("content")
    if delta:
        events.append({"type": "delta", "text": delta})
    reason = choices[0].get("finish_reason")
    if reason is None:
        return events, False
    usage = (data.get("x_groq") or {}).get("usage") or {}
    speed = round(usage["completion_tokens"] / usage["completion_time"], 2) if usage.get("completion_tokens") and usage.get("completion_time") else None
    events.append({"type": "done", "tokens": usage.get("completion_tokens"), "reason": reason,
                   "stats": {"promptTokens": usage.get("prompt_tokens"), "tokens": usage.get("completion_tokens"), "tokensPerSecond": speed}})
    return events, True


def provider_lines(response, provider: str, cancel=None) -> Iterator[str]:
    """Payload text of each non-empty line (Groq: only `data:` lines), until the stream ends or is cancelled."""
    while not (cancel and cancel.is_set()):
        raw = response.readline(MAX_BODY)
        if not raw:
            return
        line = raw.decode("utf-8").strip()
        if not line:
            continue
        if provider == "groq":
            if not line.startswith("data:"):
                continue
            line = line[5:].strip()
        yield line


def stream_provider(req: ChatRequest, cancel=None, on_socket=None) -> Iterator[Dict[str, Any]]:
    """Translate Ollama NDJSON and Groq SSE to the same event protocol."""
    provider = req.provider
    conn, headers = connection(provider, timeout=15)
    try:
        conn.connect()
        conn.sock.settimeout(300)
        if on_socket:
            on_socket(conn.sock)
        if cancel and cancel.is_set():
            return
        path, payload = request_payload(req)
        headers["Content-Type"] = "application/json"
        conn.request("POST", path, json.dumps(payload).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ProviderError(provider_failure(response.status))
        parse = ollama_events if provider == "ollama" else groq_events
        for line in provider_lines(response, provider, cancel):
            if provider == "groq" and line == "[DONE]":
                yield {"type": "done", "tokens": None}
                return
            data = json.loads(line)
            if data.get("error"):
                raise ProviderError("The provider could not generate this response. Check its logs or try another model.")
            events, finished = parse(data)
            yield from events
            if finished:
                return
        if not (cancel and cancel.is_set()):
            raise ProviderError("The connection ended before the model finished. Try again.")
    finally:
        conn.close()


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, demo=False):
        super().__init__(address, Handler)
        self.demo = demo
        self.slots = threading.BoundedSemaphore(3)
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        # Bound the number of threads: refuse extra connections instead of starting more threads.
        if not self.connections.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "Parallel"
    sys_version = ""
    timeout = REQUEST_TIMEOUT

    def version_string(self):
        return "Parallel"  # no interpreter version in the Server header

    def log_message(self, format, *args):
        # Never log prompts, conversation histories or API keys.
        pass

    def allowed_request(self):
        host = self.headers.get("Host", "")
        allowed = {f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}"}
        if host not in allowed:
            self.reply(403, {"error": "Open this app through its localhost address."})
            return False
        origin = self.headers.get("Origin")
        if origin and origin != "http://" + host:
            self.reply(403, {"error": "Cross-origin requests are not allowed."})
            return False
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.reply(403, {"error": "Cross-site requests are not allowed."})
            return False
        return True

    def headers_for(self, status, content_type, size=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.headers_for(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed_request():
            return
        url = urlsplit(self.path)
        if url.path == "/api/config":
            return self.reply(200, {"demo": self.server.demo, "defaultProvider": "demo" if self.server.demo else "ollama", "groqConfigured": bool(os.getenv("GROQ_API_KEY")), "version": __version__})
        if url.path == "/api/eval/suites":
            return self.reply(200, {"suites": evaluation.list_suites()})
        if url.path == "/api/eval/suite":
            try:
                suite = evaluation.load_suite(parse_qs(url.query).get("id", [""])[0])
            except (ValueError, OSError):
                return self.reply(404, {"error": "Unknown suite."})
            return self.reply(200, evaluation.public_suite(suite))
        if url.path == "/api/runtime":
            try:
                return self.reply(200, {"loaded": ollama_loaded()})
            except (ProviderError, OSError, ValueError, http.client.HTTPException):
                return self.reply(503, {"error": "Cannot reach Ollama."})
        if url.path == "/api/models":
            provider = parse_qs(url.query).get("provider", ["ollama"])[0]
            if provider not in {"ollama", "groq", "demo"}:
                return self.reply(400, {"error": "Unknown provider."})
            if provider == "demo":
                if not self.server.demo:
                    return self.reply(400, {"error": "Demo mode is not enabled."})
                return self.reply(200, {"models": [{"id": m, "size": 0} for m in DEMO_MODELS]})
            try:
                return self.reply(200, {"models": list_models(provider)})
            except ProviderError as exc:
                return self.reply(503, {"error": str(exc)})
            except (OSError, ValueError, http.client.HTTPException):
                message = "Cannot reach Ollama. Start Ollama, install a model, then refresh." if provider == "ollama" else "Cannot reach Groq. Check your internet connection and try again."
                return self.reply(503, {"error": message})
        files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"), "/favicon.svg": ("favicon.svg", "image/svg+xml"), "/evaluate.js": ("evaluate.js", "text/javascript")}
        if url.path not in files:
            return self.reply(404, {"error": "Not found."})
        name, mime = files[url.path]
        try:
            body = (WEB / name).read_bytes()
        except OSError:
            return self.reply(404, {"error": "Not found."})
        self.headers_for(200, mime + "; charset=utf-8", len(body))
        self.wfile.write(body)

    def eval_report(self, body: Any) -> None:
        if not isinstance(body, dict) or not isinstance(body.get("records"), list) or len(body["records"]) > 20000:
            raise HttpError(400, "Send a suite id and a list of records.")
        try:
            suite = evaluation.load_suite(str(body.get("suite", "")))
        except (ValueError, OSError):
            raise HttpError(404, "Unknown suite.") from None
        overrides = body.get("overrides") if isinstance(body.get("overrides"), dict) else {}
        overrides = {k: v for k, v in overrides.items() if isinstance(k, str) and v in {"correct", "wrong", "abstained", "hallucinated"}}
        self.reply(200, evaluation.build_report(suite, body["records"], overrides))

    def read_json(self) -> Any:
        """Read a JSON request body; every failure is reported with a fixed message (no parser details)."""
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise HttpError(415, "Use application/json.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise HttpError(400, "Invalid Content-Length.") from None
        if not 0 < size <= MAX_BODY:
            raise HttpError(413, "The conversation is too large. Start a new chat.")
        try:
            return json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError):
            raise HttpError(400, "Invalid JSON.") from None

    def do_POST(self):
        if not self.allowed_request():
            return
        if self.path not in {"/api/chat", "/api/eval/report"}:
            return self.reply(404, {"error": "Not found."})
        try:
            body = self.read_json()
            if self.path == "/api/eval/report":
                return self.eval_report(body)
            req = validate_chat(body)
            if req.provider == "demo" and not self.server.demo:
                raise ValueError("Demo mode is not enabled.")
        except HttpError as exc:
            return self.reply(exc.status, {"error": exc.message})
        except (ValueError, UnicodeError) as exc:
            return self.reply(400, {"error": str(exc)})
        if not self.server.slots.acquire(blocking=False):
            return self.reply(429, {"error": "Three responses are already running. Wait for them to finish."})
        cancel = threading.Event()
        try:
            self.headers_for(200, "application/x-ndjson; charset=utf-8")
        except OSError:
            self.server.slots.release()
            return
        upstream = []
        def register_socket(sock):
            upstream.append(sock)
            if cancel.is_set():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        stream = demo_stream(req.model, req.messages) if req.provider == "demo" else stream_provider(req, cancel, register_socket)
        # Detect a closed browser stream even when an upstream model is still loading.
        def watch_disconnect():
            while not cancel.is_set():
                try:
                    if not select.select([self.connection], [], [], 0.5)[0]:
                        continue
                    data = self.connection.recv(1, socket.MSG_PEEK)
                    if not data:
                        cancel.set()
                        for sock in upstream:
                            try:
                                sock.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                        return
                except socket.timeout:
                    continue
                except OSError:
                    cancel.set()
                    return
                # A pipelined request is not expected; don't busy-wait on it.
                cancel.wait(0.5)
        watcher = threading.Thread(target=watch_disconnect, daemon=True)
        watcher.start()
        try:
            for event in stream:
                if cancel.is_set():
                    break
                self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            if isinstance(exc, ProviderError):
                message = str(exc)
            elif isinstance(exc, (TimeoutError, socket.timeout)):
                message = "The model timed out. Try a smaller model or fewer models."
            else:
                message = "The model connection failed. Check the provider and try again."
            try:
                self.wfile.write((json.dumps({"type": "error", "message": message}) + "\n").encode())
                self.wfile.flush()
            except (OSError, ValueError):
                pass
        finally:
            cancel.set()
            stream.close()
            self.server.slots.release()
            self.close_connection = True


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def ollama_loaded() -> List[Dict[str, Any]]:
    """Models currently loaded by Ollama (GET /api/ps): name, memory size, memory held in GPU/unified memory."""
    conn, headers = connection("ollama", timeout=5)
    try:
        conn.request("GET", "/api/ps", headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ProviderError(provider_failure(response.status))
        rows = json.loads(response.read(MAX_BODY)).get("models", [])
        return [{"name": r.get("name"), "size": r.get("size"), "sizeVram": r.get("size_vram"), "contextLength": r.get("context_length")} for r in rows if isinstance(r, dict)]
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Parallel — compare up to three AI models locally")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--demo", action="store_true", help="Use labeled simulated replies; no AI model is called")
    args = parser.parse_args()
    try:
        server = AppServer(("127.0.0.1", args.port), demo=args.demo)
    except OSError as exc:
        parser.exit(1, f"Could not start Parallel: {exc}. Try --port 8081.\n")
    print(f"Parallel is running at http://localhost:{server.server_port}", flush=True)
    if args.demo:
        print("DEMO MODE: all demo replies are simulated, not generated by AI.", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
