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

- Python 3.9 or later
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
