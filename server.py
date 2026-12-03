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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

WEB = Path(__file__).parent / "web"
MAX_BODY = 2 * 1024 * 1024
DEMO_MODELS = ["demo/concise", "demo/detailed", "demo/practical"]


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
            models.append({"id": name, "size": row.get("size", 0)})
        return sorted(models, key=lambda x: x["id"])
    finally:
        conn.close()


def validate_chat(body):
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
    return provider, model, [{"role": m["role"], "content": m["content"]} for m in messages], temperature


def demo_stream(model, messages):
    if model not in DEMO_MODELS:
        raise ProviderError("Choose a demo model.")
    prompt = messages[-1]["content"]
    turn = sum(m["role"] == "user" for m in messages)
    intro = f"This is a **simulated response** for testing the interface. No AI model was called.\n\n"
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


def stream_provider(provider, model, messages, temperature, cancel=None, on_socket=None):
    """Translate Ollama NDJSON and Groq SSE to the same event protocol."""
    conn, headers = connection(provider, timeout=15)
    try:
        conn.connect()
        conn.sock.settimeout(300)
        if on_socket:
            on_socket(conn.sock)
        if cancel and cancel.is_set():
            return
        payload = {"model": model, "messages": messages, "stream": True}
        if provider == "ollama":
            payload["options"] = {"temperature": temperature}
            path = "/api/chat"
        else:
            payload["temperature"] = temperature
            payload["max_completion_tokens"] = 4096
            path = "/openai/v1/chat/completions"
        headers["Content-Type"] = "application/json"
        conn.request("POST", path, json.dumps(payload).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ProviderError(provider_failure(response.status))
        finished = False
        while not (cancel and cancel.is_set()):
            raw = response.readline(MAX_BODY)
            if not raw:
                break
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            if provider == "groq":
                if not line.startswith("data:"):
                    continue
                line = line[5:].strip()
                if line == "[DONE]":
                    if not finished:
                        yield {"type": "done", "tokens": None}
                    return
            data = json.loads(line)
            if data.get("error"):
                raise ProviderError("The provider could not generate this response. Check its logs or try another model.")
            if provider == "ollama":
                delta = data.get("message", {}).get("content", "")
                if delta:
                    yield {"type": "delta", "text": delta}
                if data.get("done"):
                    yield {"type": "done", "tokens": data.get("eval_count"), "reason": data.get("done_reason")}
                    return
            else:
                choices = data.get("choices", [])
                if not choices:
                    continue
                delta = choices[0].get("delta", {}).get("content")
                if delta:
                    yield {"type": "delta", "text": delta}
                reason = choices[0].get("finish_reason")
                if reason is not None:
                    finished = True
                    yield {"type": "done", "tokens": data.get("x_groq", {}).get("usage", {}).get("completion_tokens"), "reason": reason}
                    return
        if not (cancel and cancel.is_set()) and not finished:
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


class Handler(BaseHTTPRequestHandler):
    server_version = "Parallel/1.0"

    def log_message(self, format, *args):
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
            return self.reply(200, {"demo": self.server.demo, "defaultProvider": "demo" if self.server.demo else "ollama", "groqConfigured": bool(os.getenv("GROQ_API_KEY"))})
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
        files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"), "/favicon.svg": ("favicon.svg", "image/svg+xml")}
        if url.path not in files:
            return self.reply(404, {"error": "Not found."})
        name, mime = files[url.path]
        body = (WEB / name).read_bytes()
        self.headers_for(200, mime + "; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_POST(self):
        if not self.allowed_request():
            return
        if self.path != "/api/chat":
            return self.reply(404, {"error": "Not found."})
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.reply(415, {"error": "Use application/json."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY:
                return self.reply(413, {"error": "The conversation is too large. Start a new chat."})
            provider, model, messages, temperature = validate_chat(json.loads(self.rfile.read(size)))
            if provider == "demo" and not self.server.demo:
                raise ValueError("Demo mode is not enabled.")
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
        stream = demo_stream(model, messages) if provider == "demo" else stream_provider(provider, model, messages, temperature, cancel, register_socket)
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
