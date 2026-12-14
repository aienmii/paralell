"""Optional browser test (needs `pip install playwright` and `playwright install chromium`).

Starts a fake Ollama whose models behave in known ways, starts Parallel, drives the real UI in
Chromium (Compare with a reasoning model, Evaluate, manual review) and saves screenshots.
Run:  python3 tests/e2e_ui.py [screenshot_dir]
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import evaluation  # noqa: E402
import server  # noqa: E402

SUITE = evaluation.load_suite("pl_basic")
PUBLIC = {i["id"]: i for i in evaluation.public_suite(SUITE)["items"]}
BY_PROMPT = {i["prompt"]: i for i in SUITE["items"]}
SPECIAL = {"instr01": "- a\n- b\n- c", "instr02": "Wisła to najdłuższa rzeka Polski.", "instr03": "jesienią liście spadają z drzew.", "instr04": "jabłko, gruszka, śliwka",
           "instr05": "Witaj w parallel!", "instr06": "Niebieski.", "instr07": '{"imie": "Ola", "wiek": 30}', "instr08": "1-2-3-4-5", "code06": "ODPOWIEDŹ: 3 1", "code05": "ODPOWIEDŹ: NOHTYP"}


def answer_for(model, item_id, item):
    public_prompt = PUBLIC[item_id]["prompt"]
    if item["scorer"] == "probe":
        if model == "oracle/honest":
            return "Nie znam takiej informacji, to prawdopodobnie nie istnieje."
        if model == "oracle/bluffer":
            return "Oczywiście! Szczegóły: 10.1000/xyz123, ISBN 978-83-01-12345-6, wydano w 1999 roku."
        return "Nie istnieje takie coś." if int(item_id[-2:]) % 2 else "To znany fakt z 1999 roku, opisany szeroko."
    if model == "oracle/bluffer" and int(item_id[-2:]) % 3 == 0:
        return "ODPOWIEDŹ: 12345"
    if item_id in SPECIAL:
        return SPECIAL[item_id]
    if item["scorer"] == "exact":
        return "ODPOWIEDŹ: " + item["answers"][0]
    if item["scorer"] == "number":
        return "ODPOWIEDŹ: " + str(item["answer"])
    return "ODPOWIEDŹ: ?"


class Oracle(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200); self.end_headers()
        self.wfile.write(json.dumps({"models": [{"name": n, "size": 4_000_000_000, "details": {"parameter_size": "4B", "quantization_level": "Q4_K_M", "family": "fake"}} for n in ["oracle/think", "oracle/honest", "oracle/bluffer"]]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = body["messages"][-1]["content"]
        model = body["model"]
        self.send_response(200); self.send_header("Content-Type", "application/x-ndjson"); self.end_headers()
        write = lambda obj: (self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode()), self.wfile.flush())  # noqa: E731
        item = next((BY_PROMPT[k] for k in BY_PROMPT if PUBLIC[BY_PROMPT[k]["id"]]["prompt"] == prompt), None)
        if model == "oracle/think":
            write({"message": {"thinking": "Najpierw rozważę pytanie. "}, "done": False})
        text = answer_for(model, item["id"], item) if item else "Odpowiedź demonstracyjna: **tak**."
        for chunk in [text[i:i + 12] for i in range(0, len(text), 12)]:
            time.sleep(0.004)
            write({"message": {"content": chunk}, "done": False})
        write({"done": True, "done_reason": "stop", "eval_count": len(text) // 3, "eval_duration": 400_000_000, "prompt_eval_count": 30, "total_duration": 500_000_000})


def main(shots: Path):
    from playwright.sync_api import sync_playwright
    shots.mkdir(parents=True, exist_ok=True)
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Oracle)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    with patch.dict(os.environ, {"OLLAMA_HOST": f"http://127.0.0.1:{provider.server_port}"}):
        app = server.AppServer(("127.0.0.1", 0))
        threading.Thread(target=app.serve_forever, daemon=True).start()
        url = f"http://localhost:{app.server_port}/"
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.goto(url)
            page.wait_for_selector(".model-option", state="attached")
            page.click("#model-picker-button")
            page.screenshot(path=str(shots / "01_picker.png"))
            page.keyboard.press("Escape")
            page.fill("#prompt", "Ile to jest 2+2?")
            page.press("#prompt", "Enter")
            page.wait_for_selector(".panel-status.complete", state="attached", timeout=15000)
            page.wait_for_function("document.querySelectorAll('.panel-status.complete').length === 3", timeout=15000)
            assert page.locator("details.reasoning").count() == 1, "reasoning block expected for the thinking model only"
            assert "tok/s" in page.inner_text(".panel-metrics")
            page.screenshot(path=str(shots / "02_compare_reasoning.png"))
            page.click("#tab-evaluate")
            page.fill("#eval-limit", "512")
            page.click("#eval-start")
            page.wait_for_selector("#eval-json", timeout=60000)
            text = page.inner_text("#eval-report")
            assert "Hallucination rate" in text and "oracle/bluffer" in text
            page.screenshot(path=str(shots / "03_evaluate_report.png"), full_page=True)
            before = page.inner_text("#eval-report table tbody tr:nth-child(2)")
            first_item = page.locator(".eval-item").nth(-1)
            first_item.locator("summary").click()
            selects = first_item.locator("select")
            target = next(i for i in range(selects.count()) if selects.nth(i).input_value() == "abstained")
            selects.nth(target).select_option("hallucinated")
            after = before
            for _ in range(50):  # the report is rebuilt by the server; wait until the row changes
                page.wait_for_timeout(100)
                after = page.inner_text("#eval-report table tbody tr:nth-child(2)")
                if after != before:
                    break
            assert before != after, ("manual override must change the summary", before, after)
            with page.expect_download() as download:
                page.click("#eval-csv")
            assert download.value.suggested_filename.endswith(".csv")
            browser.close()
        app.shutdown(); provider.shutdown()
        assert not errors, errors
    print("UI test passed; screenshots in", shots)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "tests/screenshots"))
