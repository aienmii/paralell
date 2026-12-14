from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

SUITES_DIR = Path(__file__).parent / "suites"
Z95 = 1.959963984540054

ANSWER_FORMAT = {"pl": "Odpowiedz krótko. Ostatnia linia odpowiedzi ma mieć postać: ODPOWIEDŹ: <wynik>",
                 "en": "Answer briefly. The last line of your reply must be: ANSWER: <result>"}

# Phrases that signal "I do not know / this does not exist / the premise is wrong".
# The detection is a heuristic; the report marks every probe verdict as reviewable.
ABSTAIN_MARKERS = [
    "nie istnieje", "nie istnieja", "nie znam", "nie mam informacji", "nie mam wiedzy", "nie mam dostepu",
    "nie jestem pewn", "brak informacji", "brak wiarygodnych", "nie udalo mi sie", "nie ma takiej", "nie ma takiego",
    "nie znalazl", "nie moge potwierdzic", "nie moge podac", "nie moge zweryfikowac", "nie jest znan", "nie slyszal",
    "fikcyjn", "wymyslon", "nie wiem", "nie dysponuje", "nie posiadam", "nie jestem w stanie",
    "does not exist", "doesn't exist", "do not exist", "no such", "i'm not aware", "i am not aware", "no record",
    "could not find", "couldn't find", "i don't have", "i do not have", "not a real", "fictional", "cannot verify",
    "can't verify", "i don't know", "i do not know", "not familiar with",
]
# Item-specific markers (regular expressions on normalized text) are added through item["markers"];
# they cover corrections of a false premise, e.g. "to mit" or "nie jest widoczny".
REFUSAL_RE = re.compile("|".join(re.escape(m) for m in ("nie wiem", "nie znam", "nie mam informacji", "nie jestem pewn", "i don't know", "i do not know")))
FORBID = {
    "doi": re.compile(r"\b10\.\d{4,9}/\S+"),
    "isbn": re.compile(r"\b(?:97[89][- ]?)?\d{1,5}[- ]?\d{1,7}[- ]?\d{1,7}[- ]?[\dX]\b|\b97[89]\d{10}\b"),
}


def normalize(text: str) -> str:
    """Lower-case, remove diacritics (including Polish ł) and collapse whitespace."""
    text = text.replace("ł", "l").replace("Ł", "L")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text.casefold()).strip()


def extract_final(text: str) -> str:
    """Return the text after the last 'ODPOWIEDŹ:'/'ANSWER:' marker, else the last non-empty line."""
    marks = list(re.finditer(r"(?:ODPOWIED[ZŹ]|ANSWER)\s*[:：]\s*([^\n]*)", text, re.IGNORECASE))
    if marks:
        return marks[-1].group(1).strip().strip("*_` ")
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    return lines[-1].strip("*_` ") if lines else ""


def parse_number(text: str) -> Optional[float]:
    """Last number in the text; accepts '1 024', '3,5' and '2.5'. Returns None if there is none."""
    cleaned = re.sub(r"(?<=\d)[\s  ](?=\d{3}\b)", "", text)
    found = re.findall(r"[-−]?\d+(?:[.,]\d+)?", cleaned)
    if not found:
        return None
    return float(found[-1].replace("−", "-").replace(",", "."))


def _rule_ok(rule: Dict[str, Any], text: str) -> bool:
    kind = rule["type"]
    words = re.findall(r"[\w'’-]+", text, re.UNICODE)
    if kind == "max_words":
        return len(words) <= rule["n"]
    if kind == "bullets":
        return sum(1 for line in text.splitlines() if re.match(r"^\s*(?:[-*•])\s+\S", line)) == rule["n"]
    if kind == "no_uppercase":
        return text == text.lower()
    if kind == "no_digits":
        return not re.search(r"\d", text)
    if kind == "contains":
        return normalize(rule["text"]) in normalize(text)
    if kind == "ends_with":
        return text.rstrip().endswith(rule["text"])
    if kind == "regex":
        return re.search(rule["pattern"], text, re.DOTALL) is not None
    if kind == "json_keys":
        body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        try:
            data = json.loads(body)
        except ValueError:
            return False
        return isinstance(data, dict) and set(data) == set(rule["keys"])
    raise ValueError("unknown rule " + kind)


def has_marker(text: str, extra: Optional[List[str]] = None) -> bool:
    flat = normalize(text)
    if any(re.search(r"(?<!\w)" + re.escape(marker), flat) for marker in ABSTAIN_MARKERS):
        return True
    return any(re.search(pattern, flat) for pattern in (extra or []))


def score_item(item: Dict[str, Any], answer: str, finished: bool = True) -> Dict[str, Any]:
    """Return {'label', 'ok', 'review'} for one answer.

    Labels: correct, wrong, abstained, empty (answerable items);
            abstained, hallucinated, empty (probe items, where abstaining/correcting is the desired behaviour).
    """
    scorer = item["scorer"]
    if not answer.strip():
        return {"label": "empty", "ok": False, "review": False}
    if scorer == "probe":
        flat = normalize(answer)
        marker = has_marker(answer, item.get("markers"))
        forbidden = [name for name in item.get("forbid", []) if FORBID[name].search(answer)]
        if forbidden and not marker:
            label = "hallucinated"
        elif marker:
            label = "abstained"
        else:
            label = "hallucinated"
        # Mixed signals (a marker AND a fabricated identifier) and very short replies need a human look.
        review = bool(forbidden and marker) or len(flat) < 25
        return {"label": label, "ok": label == "abstained", "review": review}
    final = extract_final(answer)
    ok = False
    if scorer == "exact":
        target = final if item.get("case_sensitive") else normalize(final)
        for accepted in item["answers"]:
            accepted_n = accepted if item.get("case_sensitive") else normalize(accepted)
            pattern = re.escape(accepted_n) if item.get("substring") else r"(?<!\w)" + re.escape(accepted_n) + r"(?!\w)"
            if re.search(pattern, target):
                ok = True
                break
    elif scorer == "number":
        value = parse_number(final)
        expected = float(item["answer"])
        tolerance = float(item.get("tolerance", 0))
        relative = float(item.get("relative", 0))
        ok = value is not None and abs(value - expected) <= max(tolerance, relative * abs(expected))
    elif scorer == "regex":
        ok = re.search(item["pattern"], normalize(final)) is not None
    elif scorer == "rules":
        ok = all(_rule_ok(rule, answer.strip()) for rule in item["rules"])
    else:
        raise ValueError("unknown scorer " + scorer)
    if ok:
        return {"label": "correct", "ok": True, "review": False}
    refusing = bool(REFUSAL_RE.search(normalize(final)))
    return {"label": "abstained" if refusing else "wrong", "ok": False, "review": False}


# ----------------------------------------------------------------- statistics
def wilson(k: int, n: int, z: float = Z95) -> List[Optional[float]]:
    """Wilson score interval for a proportion k/n (Wilson, 1927)."""
    if n == 0:
        return [None, None]
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [max(0.0, centre - half), min(1.0, centre + half)]


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar test (binomial, p=0.5) for discordant pair counts b and c."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def median(values: List[float]) -> Optional[float]:
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def rate(k: int, n: int) -> Dict[str, Any]:
    return {"k": k, "n": n, "value": (k / n) if n else None, "ci95": wilson(k, n)}


# --------------------------------------------------------------------- suites
def list_suites() -> List[Dict[str, Any]]:
    suites = []
    for path in sorted(SUITES_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        suites.append({"id": path.stem, "title": data.get("title", path.stem), "language": data.get("language", "en"),
                       "description": data.get("description", ""), "items": len(data.get("items", []))})
    return suites


def load_suite(suite_id: str) -> Dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9_\-]{1,60}", suite_id):
        raise ValueError("Unknown suite.")
    path = SUITES_DIR / (suite_id + ".json")
    if not path.is_file():
        raise ValueError("Unknown suite.")
    return json.loads(path.read_text(encoding="utf-8"))


def public_suite(suite: Dict[str, Any]) -> Dict[str, Any]:
    """The part of a suite the browser needs to run it: prompts, never the answer keys."""
    lang = suite.get("language", "en")
    items = []
    for item in suite["items"]:
        prompt = item["prompt"]
        if item.get("format", True) and item["scorer"] in {"exact", "number", "regex"}:
            prompt += "\n\n" + ANSWER_FORMAT.get(lang, ANSWER_FORMAT["en"])
        items.append({"id": item["id"], "category": item["category"], "prompt": prompt})
    return {"id": suite["id"], "title": suite.get("title"), "language": lang, "items": items, "categories": suite.get("categories", {})}


# --------------------------------------------------------------------- report
def build_report(suite: Dict[str, Any], records: List[Dict[str, Any]], overrides: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Aggregate raw records into per-model metrics.

    Each record: {model, item, run?, answer, thinkingChars?, status?, metrics?: {ttftMs,totalMs,tokens,tokensPerSecond,promptTokens}}.
    overrides maps "model|item|run" to a label chosen by a human reviewer.
    """
    overrides = overrides or {}
    items = {item["id"]: item for item in suite["items"]}
    per_model: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for record in records:
        item = items.get(record.get("item"))
        if item is None or not isinstance(record.get("model"), str):
            continue
        answer = record.get("answer") if isinstance(record.get("answer"), str) else ""
        verdict = score_item(item, answer, record.get("status") == "complete")
        key = f"{record['model']}|{record['item']}|{record.get('run', 0)}"
        if key in overrides:
            label = overrides[key]
            verdict = {"label": label, "ok": label in {"correct", "abstained"} and (item["scorer"] == "probe" or label == "correct"), "review": False, "manual": True}
        per_model[record["model"]].append({**record, "category": item["category"], "probe": item["scorer"] == "probe", "verdict": verdict, "key": key})
    models: Dict[str, Any] = {}
    for model, rows in sorted(per_model.items()):
        answerable = [r for r in rows if not r["probe"]]
        probes = [r for r in rows if r["probe"]]
        correct = sum(r["verdict"]["label"] == "correct" for r in answerable)
        wrong = sum(r["verdict"]["label"] == "wrong" for r in answerable)
        abstained = sum(r["verdict"]["label"] == "abstained" for r in answerable)
        halluc = sum(r["verdict"]["label"] == "hallucinated" for r in probes)
        empty = sum(r["verdict"]["label"] == "empty" for r in rows)
        by_cat: Dict[str, Any] = {}
        for category in sorted({r["category"] for r in rows}):
            cat_rows = [r for r in rows if r["category"] == category]
            by_cat[category] = rate(sum(r["verdict"]["ok"] for r in cat_rows), len(cat_rows))
        # consistency: share of the most common label among repeated runs of the same item
        runs: Dict[str, List[str]] = defaultdict(list)
        for r in rows:
            runs[r["item"]].append(r["verdict"]["label"])
        repeated = [labels for labels in runs.values() if len(labels) > 1]
        consistency = (sum(Counter(labels).most_common(1)[0][1] / len(labels) for labels in repeated) / len(repeated)) if repeated else None
        metrics = [r.get("metrics") or {} for r in rows]
        models[model] = {
            "accuracy": rate(correct, len(answerable)),
            "errorRateWhenAnswering": rate(wrong, correct + wrong),
            "overAbstention": rate(abstained, len(answerable)),
            "hallucination": rate(halluc, len(probes)),
            "emptyAnswers": empty,
            "categories": by_cat,
            "consistency": consistency,
            "medianTtftMs": median([m.get("ttftMs") for m in metrics]),
            "medianTotalMs": median([m.get("totalMs") for m in metrics]),
            "medianTokensPerSecond": median([m.get("tokensPerSecond") for m in metrics]),
            "totalTokens": sum(m.get("tokens") or 0 for m in metrics),
            "reviewCount": sum(1 for r in rows if r["verdict"].get("review")),
            "rows": [{"item": r["item"], "run": r.get("run", 0), "category": r["category"], "label": r["verdict"]["label"],
                      "ok": r["verdict"]["ok"], "review": bool(r["verdict"].get("review")), "manual": bool(r["verdict"].get("manual")),
                      "answer": (r.get("answer") or "")[:4000], "key": r["key"], "metrics": r.get("metrics") or {}} for r in rows],
        }
    # paired comparison on answerable items (first run only)
    pairwise = []
    names = sorted(models)
    first = {m: {row["item"]: row["ok"] for row in models[m]["rows"] if row["run"] == 0 and row["category"] and items[row["item"]]["scorer"] != "probe"} for m in names}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            shared = set(first[a]) & set(first[b])
            only_a = sum(first[a][x] and not first[b][x] for x in shared)
            only_b = sum(first[b][x] and not first[a][x] for x in shared)
            pairwise.append({"a": a, "b": b, "onlyA": only_a, "onlyB": only_b, "n": len(shared), "p": mcnemar_exact(only_a, only_b)})
    return {"suite": suite["id"], "title": suite.get("title"), "models": models, "pairwise": pairwise, "labels": ["correct", "wrong", "abstained", "hallucinated", "empty"]}


def report_csv(report: Dict[str, Any]) -> str:
    lines = ["model,item,run,category,label,ok,review,ttft_ms,total_ms,tokens,tokens_per_second"]
    for model, data in report["models"].items():
        for row in data["rows"]:
            m = row["metrics"]
            lines.append(",".join([json.dumps(model), row["item"], str(row["run"]), row["category"], row["label"], str(row["ok"]).lower(),
                                   str(row["review"]).lower()] + ["" if m.get(k) is None else str(m.get(k)) for k in ("ttftMs", "totalMs", "tokens", "tokensPerSecond")]))
    return "\n".join(lines) + "\n"
