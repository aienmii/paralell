"""Start Parallel on port 8081 (handy for an IDE Run button when 8080 is taken).

    python3 tools/serve.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402

if __name__ == "__main__":
    sys.argv = [sys.argv[0], "--port", "8081"]
    server.main()
