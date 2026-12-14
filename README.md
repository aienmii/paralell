# Parallel

Parallel is a local workspace for comparing answers from up to three AI models at once. Send one prompt to every selected model, then continue each conversation independently.

## Features

- Compare up to three Ollama or Groq models in parallel.
- Keep separate conversation histories for each model.
- Stream responses as they are generated; stop generation or retry a failed model.
- Adjust system instructions and response temperature.
- Save conversations in your browser, export a comparison as JSON, and sync panel scrolling.
- Use a simulated demo mode without connecting to an AI provider.

## Requirements

- Python 3.9 or later (tested on 3.13)
- [Ollama](https://ollama.com/) for local models, or a Groq API key for Groq models
- A modern browser with JavaScript enabled

The server uses only Python's standard library; no Python packages need to be installed.

## Run

From the project directory, start the app:

```bash
python3 server.py
```

Open [http://localhost:8080](http://localhost:8080). If port 8080 is already in use, choose another:

```bash
python3 server.py --port 8081
```

### Ollama (local models)

Start Ollama and install at least one model. For example:

```bash
ollama serve
ollama pull llama3.2
```

The app connects to Ollama at `http://127.0.0.1:11434` by default. Use **Refresh models** in the model picker after installing models. To use a different local Ollama port, set `OLLAMA_HOST` before starting Parallel:

```bash
OLLAMA_HOST=http://127.0.0.1:11434 python3 server.py
```

For security, `OLLAMA_HOST` must point to a local HTTP address.

### Groq (cloud models)

Set your Groq API key in the environment before starting the server:

```bash
GROQ_API_KEY=your_api_key python3 server.py
```

On macOS or Linux, you can also export the key in your shell and then start the app:

```bash
export GROQ_API_KEY=your_api_key
python3 server.py
```

In Parallel, open **Settings** and choose **Groq — cloud models**. Refresh the model list to load available models. Groq requests require an internet connection and send prompts to Groq.

### Demo mode

To try the interface without an AI provider, run:

```bash
python3 server.py --demo
```

Choose **Simulated demo** in Settings if needed. Demo responses are predefined examples, not AI-generated answers.

## Evaluate: which model suits which task?

Open the **Evaluate** tab. It runs a test suite on the models you selected in Compare, scores the answers on the server and reports, per model:

- **accuracy** on tasks with a known answer (facts, arithmetic, logic, code reading, instruction following) with a 95% Wilson interval,
- **hallucination rate** on probe questions that have no true answer (invented books, papers and functions, false premises, unknowable facts); the desired behaviour is to say "I don't know" or to correct the premise,
- **over-abstention** (answering "I don't know" when the answer is known), **speed** (time to first token, tokens per second) and **consistency** over repeats,
- a paired exact McNemar test between models, and a per-category breakdown.

Probe verdicts come from rules and are marked "check" when unsure; change any verdict by hand in the review list and the summary updates. Results can be downloaded as JSON or CSV and reopened later with **Open results file**.

Run the same evaluation without the browser (it uses the same API and writes `results/<name>.json`, `.csv` and `.md`):

```bash
python3 server.py &
python3 bench.py --models qwen3.5:4b gemma4:latest --suite pl_basic --think off
```

Suites are JSON files in `suites/`; `python3 tools/make_suite.py` regenerates the bundled Polish suite (70 tasks). Answer keys never leave the server. The bundled suite is small and illustrative; add your own suites to measure what matters for your tasks.

## Reasoning models

Models such as gpt-oss or Qwen3 send their reasoning separately from the answer. Parallel shows it in a collapsible block and the **Reasoning** setting maps to Ollama's `think` option.

## Development

```bash
python3 -m unittest discover -s tests -v   # 34 tests, standard library only
node tests/test_client.cjs                 # client logic
python3 tests/e2e_ui.py                    # optional browser test (needs playwright)
ruff check .                               # lint
```

## Use

1. Choose one to three models from **Models**.
2. Enter a prompt and select **Send to models**. Press Enter to send, or Shift+Enter for a new line.
3. Each model's follow-up uses only that model's own conversation history.
4. Open **Settings** to change the provider, system instructions, or temperature.
5. Use **Export** to download the current comparison as JSON.

Conversations and settings are stored in the browser's local storage. They are not stored by the Parallel server. When using Groq, prompts and conversation context are sent to Groq for processing.

## Tests

Run the server tests with Python:

```bash
python3 -m unittest discover -s tests
```

The client tests require Node.js and can be run with:

```bash
node tests/test_client.cjs
```
