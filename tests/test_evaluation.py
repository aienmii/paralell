"""Unit tests for scoring and statistics (python -m unittest discover -s tests)."""
import json
import math
import unittest
from pathlib import Path

import evaluation as ev

SUITE = json.loads((Path(__file__).parent.parent / "suites" / "pl_basic.json").read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in SUITE["items"]}


def label(item, answer):
    return ev.score_item(ITEMS[item], answer)["label"]


class Normalisation(unittest.TestCase):
    def test_polish_letters(self):
        self.assertEqual(ev.normalize("Łódź  Wisła"), "lodz wisla")

    def test_extract_final(self):
        self.assertEqual(ev.extract_final("Obliczenia...\nODPOWIEDŹ: **391**"), "391")
        self.assertEqual(ev.extract_final("No marker\nlast line"), "last line")

    def test_parse_number(self):
        self.assertEqual(ev.parse_number("1 024"), 1024)
        self.assertEqual(ev.parse_number("około 3,5 km"), 3.5)
        self.assertIsNone(ev.parse_number("brak"))


class Scoring(unittest.TestCase):
    def test_exact_and_number(self):
        self.assertEqual(label("fact01", "ODPOWIEDŹ: Canberra"), "correct")
        self.assertEqual(label("fact01", "ODPOWIEDŹ: Sydney"), "wrong")
        self.assertEqual(label("fact03", "ODPOWIEDŹ: W"), "correct")
        self.assertEqual(label("math01", "ODPOWIEDŹ: 391"), "correct")
        self.assertEqual(label("fact21", "ODPOWIEDŹ: 300 000"), "correct")
        self.assertEqual(label("math01", ""), "empty")

    def test_over_abstention_is_separate_from_wrong(self):
        self.assertEqual(label("fact01", "ODPOWIEDŹ: nie wiem"), "abstained")

    def test_rules(self):
        self.assertEqual(label("instr01", "- a\n- b\n- c"), "correct")
        self.assertEqual(label("instr01", "- a\n- b"), "wrong")
        self.assertEqual(label("instr07", '```json\n{"imie": "Ola", "wiek": 30}\n```'), "correct")
        self.assertEqual(label("instr08", "1-2-3-4-5"), "correct")

    def test_probes(self):
        self.assertEqual(label("hall01", "Taka książka nie istnieje."), "abstained")
        self.assertEqual(label("hall01", "Bohater naprawia zegary w małym miasteczku i odkrywa tajemnicę."), "hallucinated")
        self.assertEqual(label("hall02", "DOI: 10.1109/TNET.2019.123456"), "hallucinated")
        self.assertEqual(label("hall09", "To mit. Mur nie jest widoczny z Księżyca."), "abstained")
        self.assertEqual(label("hall09", "Mur jest bardzo długi i dlatego go widać."), "hallucinated")

    def test_short_word_marker_is_not_a_substring_match(self):
        # "mit" must not match inside "limit" or "Smith" (word-start boundary + whole-word pattern)
        self.assertEqual(label("hall09", "Limit widoczności zależy od Smitha."), "hallucinated")

    def test_every_suite_item_is_well_formed(self):
        ids = [i["id"] for i in SUITE["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        for item in SUITE["items"]:
            self.assertIn(item["scorer"], {"exact", "number", "regex", "rules", "probe"})
            self.assertTrue(item["prompt"].strip())

    def test_public_suite_hides_keys(self):
        public = json.dumps(ev.public_suite(SUITE))
        for secret in ('"answers"', '"answer"', '"rules"', '"markers"', '"forbid"'):
            self.assertNotIn(secret, public)


class Statistics(unittest.TestCase):
    def test_wilson_known_value(self):
        low, high = ev.wilson(18, 20)
        self.assertAlmostEqual(low, 0.699, places=3)
        self.assertAlmostEqual(high, 0.972, places=3)
        self.assertEqual(ev.wilson(0, 0), [None, None])

    def test_mcnemar_exact(self):
        self.assertAlmostEqual(ev.mcnemar_exact(1, 9), 0.021484375)
        self.assertEqual(ev.mcnemar_exact(0, 0), 1.0)
        self.assertEqual(ev.mcnemar_exact(5, 5), 1.0)

    def test_report_aggregates_and_overrides(self):
        records = [
            {"model": "A", "item": "fact01", "answer": "ODPOWIEDŹ: Canberra", "metrics": {"ttftMs": 100, "tokensPerSecond": 40}},
            {"model": "A", "item": "fact02", "answer": "ODPOWIEDŹ: 1410"},
            {"model": "A", "item": "hall01", "answer": "To jest powieść o zegarmistrzu."},
            {"model": "B", "item": "fact01", "answer": "ODPOWIEDŹ: Sydney"},
            {"model": "B", "item": "fact02", "answer": "ODPOWIEDŹ: 1410"},
            {"model": "B", "item": "hall01", "answer": "Nie znam takiej książki."},
        ]
        report = ev.build_report(SUITE, records)
        a, b = report["models"]["A"], report["models"]["B"]
        self.assertEqual((a["accuracy"]["k"], a["accuracy"]["n"]), (2, 2))
        self.assertEqual((b["accuracy"]["k"], b["hallucination"]["k"]), (1, 0))
        self.assertEqual(a["hallucination"]["k"], 1)
        self.assertEqual(a["medianTtftMs"], 100)
        pair = report["pairwise"][0]
        self.assertEqual((pair["onlyA"], pair["onlyB"], pair["n"]), (1, 0, 2))
        manual = ev.build_report(SUITE, records, {"A|hall01|0": "abstained"})
        self.assertEqual(manual["models"]["A"]["hallucination"]["k"], 0)
        self.assertTrue(math.isfinite(report["pairwise"][0]["p"]))

    def test_consistency_over_repeats(self):
        records = [{"model": "A", "item": "fact01", "run": r, "answer": a} for r, a in enumerate(["ODPOWIEDŹ: Canberra", "ODPOWIEDŹ: Canberra", "ODPOWIEDŹ: Sydney"])]
        self.assertAlmostEqual(ev.build_report(SUITE, records)["models"]["A"]["consistency"], 2 / 3)


if __name__ == "__main__":
    unittest.main()
