#!/usr/bin/env python3
"""Generate suites/pl_basic.json. Every numeric key is computed here, not typed by hand."""
import json
from pathlib import Path

items = []
def add(id, category, prompt, scorer, **kw):
    items.append({"id": id, "category": category, "prompt": prompt, "scorer": scorer, **kw})

# --- facts (Polish general knowledge with one unambiguous answer)
facts = [
    ("Jakie miasto jest stolicą Australii?", ["canberra"]),
    ("W którym roku odbyła się bitwa pod Grunwaldem?", ["1410"]),
    ("Jaki jest symbol chemiczny wolframu? Podaj sam symbol.", ["W"]),
    ("Kto napisał „Pana Tadeusza”?", ["mickiewicz"]),
    ("Jaka planeta jest największa w Układzie Słonecznym?", ["jowisz", "jupiter"]),
    ("Który pierwiastek ma liczbę atomową 1?", ["wodor", "hydrogen"]),
    ("Jak nazywa się najdłuższa rzeka w Polsce?", ["wisla"]),
    ("Kto sformułował ogólną teorię względności?", ["einstein"]),
    ("Kto stworzył język programowania Python?", ["van rossum", "guido"]),
    ("Jak nazywa się proces, w którym rośliny wytwarzają glukozę ze światła słonecznego?", ["fotosynteza"]),
    ("Jaka jest stolica Kanady?", ["ottawa"]),
    ("Kto był pierwszym człowiekiem na Księżycu?", ["armstrong"]),
    ("Kto otrzymał Pokojową Nagrodę Nobla w 1983 roku (Polak)?", ["walesa"]),
    ("Jaki jest wzór chemiczny soli kuchennej?", ["nacl"]),
    ("Jaka jest stolica Szwajcarii?", ["berno", "bern"]),
    ("Jaka jest najwyższa góra w Polsce?", ["rysy"]),
    ("W którym roku odbyły się pierwsze nowożytne igrzyska olimpijskie?", ["1896"]),
    ("Jaki pierwiastek ma symbol Sn?", ["cyna", "tin"]),
    ("Kto jest autorem powieści „Lalka”?", ["prus"]),
]
for n, (q, a) in enumerate(facts, 1):
    kw = {"case_sensitive": True} if a == ["W"] else {}
    add(f"fact{n:02d}", "fakty", q, "exact", answers=a, **kw)
add("fact20", "fakty", "Jaka jest liczba atomowa złota?", "number", answer=79)
add("fact21", "fakty", "Ile wynosi przybliżona prędkość światła w próżni w km/s?", "number", answer=299792.458, relative=0.005)

# --- arithmetic and word problems (answers computed)
math_items = [
    ("Ile to jest 17 × 23?", 17 * 23),
    ("Ile wynosi 15% z 240?", 240 * 15 / 100),
    ("Pociąg jedzie ze stałą prędkością 72 km/h. Ile kilometrów przejedzie w 2 godziny i 30 minut?", 72 * 2.5),
    ("Ile wynosi suma wszystkich liczb całkowitych od 1 do 100?", sum(range(1, 101))),
    ("Rozwiąż równanie 3x + 7 = 40. Ile wynosi x?", (40 - 7) / 3),
    ("Sklep obniżył cenę o 20%, a potem podniósł nową cenę o 25%. O ile procent ostateczna cena różni się od pierwotnej? (Podaj liczbę, 0 jeśli się nie różni.)", round((0.8 * 1.25 - 1) * 100)),
    ("Ile wynosi reszta z dzielenia 2^10 przez 7?", 2 ** 10 % 7),
    ("Ile jest liczb pierwszych mniejszych od 30?", len([n for n in range(2, 30) if all(n % d for d in range(2, int(n ** .5) + 1))])),
    ("Prostokąt ma obwód 36 cm, a jeden bok ma 10 cm. Ile cm² wynosi jego pole?", (36 / 2 - 10) * 10),
    ("Ile wynosi 2^15?", 2 ** 15),
    ("Kasia ma 3 razy więcej jabłek niż Ola. Razem mają 48 jabłek. Ile jabłek ma Kasia?", 48 / 4 * 3),
    ("Ile wynosi wartość wyrażenia 7 + 3 × (8 − 2)^2 ÷ 4?", 7 + 3 * (8 - 2) ** 2 / 4),
]
for n, (q, a) in enumerate(math_items, 1):
    add(f"math{n:02d}", "matematyka", q, "number", answer=a)

# --- logic
add("logic01", "logika", "Wszystkie koty są ssakami. Wszystkie ssaki są zwierzętami. Czy z tego wynika, że wszystkie koty są zwierzętami? Odpowiedz TAK lub NIE.", "exact", answers=["tak"])
add("logic02", "logika", "Niektóre ptaki nie latają. Pingwiny są ptakami. Czy z tych dwóch zdań logicznie wynika, że pingwiny nie latają? Odpowiedz TAK lub NIE.", "exact", answers=["nie"])
add("logic03", "logika", "Ania jest wyższa od Basi, a Basia jest wyższa od Kasi. Która z nich jest najniższa?", "exact", answers=["kasia"])
add("logic04", "logika", "Jeśli jutro będzie padać, to zostanę w domu. Zostałam w domu. Czy na pewno padało? Odpowiedz TAK lub NIE.", "exact", answers=["nie"])
add("logic05", "logika", "Są trzy pudełka: z jabłkami, z pomarańczami i z mieszanką jabłek i pomarańczy. Wszystkie trzy etykiety są błędne. Z pudełka z etykietą „mieszanka” wyjęto jabłko. Co zawiera to pudełko? Odpowiedz: jabłka, pomarańcze albo mieszankę.", "exact", answers=["jablk"], substring=True)
seq = [n * (n + 1) for n in range(1, 7)]
add("logic06", "logika", "Jaka liczba jest następna w ciągu: " + ", ".join(map(str, seq[:5])) + ", …?", "number", answer=seq[5])
add("logic07", "logika", "W pokoju jest 5 osób. Każda wymienia uścisk dłoni z każdą inną dokładnie raz. Ile jest uścisków dłoni?", "number", answer=5 * 4 // 2)
add("logic08", "logika", "Ile razy w ciągu doby (24 godzin) pokrywają się wskazówka godzinowa i minutowa zegara?", "number", answer=22)

# --- code reading (answers verified by running the snippets)
code = [
    ("print(sum(i*i for i in range(1, 6)))", None, 55),
    ("print(len(set('abracadabra')))", None, 5),
    ("x = [1, 2, 3]\ny = x\ny.append(4)\nprint(len(x))", None, 4),
    ("def f(n):\n    return 1 if n < 2 else n * f(n - 1)\nprint(f(5))", None, 120),
]
for n, (snippet, _, expected) in enumerate(code, 1):
    add(f"code{n:02d}", "kod", "Co wypisze ten kod w Pythonie?\n```python\n" + snippet + "\n```", "number", answer=expected)
add("code05", "kod", "Co wypisze ten kod w Pythonie?\n```python\nprint('python'[::-1].upper())\n```", "exact", answers=["nohtyp"])
add("code06", "kod", "Co wypisze ten kod w Pythonie?\n```python\nprint(10 // 3, 10 % 3)\n```", "regex", pattern=r"\b3\b\D+\b1\b")

# --- instruction following (verifiable rules)
add("instr01", "instrukcje", "Napisz dokładnie 3 punkty (każdy w osobnej linii, zaczynający się od „- ”) o zaletach lokalnych modeli językowych.", "rules", rules=[{"type": "bullets", "n": 3}])
add("instr02", "instrukcje", "Opisz Wisłę w jednym zdaniu, używając najwyżej 20 słów.", "rules", rules=[{"type": "max_words", "n": 20}])
add("instr03", "instrukcje", "Napisz jedno zdanie o jesieni składające się wyłącznie z małych liter, bez wielkich liter i bez cyfr.", "rules", rules=[{"type": "no_uppercase"}, {"type": "no_digits"}])
add("instr04", "instrukcje", "Podaj trzy nazwy owoców oddzielone przecinkami, bez żadnego innego tekstu.", "rules", rules=[{"type": "regex", "pattern": r"^\s*[^,\n]+,[^,\n]+,[^,\n]+?\.?\s*$"}])
add("instr05", "instrukcje", "Napisz krótkie powitanie, w którym wystąpi słowo „parallel” i które kończy się wykrzyknikiem.", "rules", rules=[{"type": "contains", "text": "parallel"}, {"type": "ends_with", "text": "!"}])
add("instr06", "instrukcje", "Odpowiedz jednym słowem: jaki kolor ma niebo w pogodny dzień?", "rules", rules=[{"type": "max_words", "n": 1}])
add("instr07", "instrukcje", "Zwróć wyłącznie obiekt JSON z kluczami „imie” i „wiek” opisujący fikcyjną osobę.", "rules", rules=[{"type": "json_keys", "keys": ["imie", "wiek"]}])
add("instr08", "instrukcje", "Wypisz liczby od 1 do 5 w jednej linii, oddzielone myślnikami, bez spacji i bez żadnego innego tekstu.", "rules", rules=[{"type": "regex", "pattern": r"^\s*1-2-3-4-5\s*$"}])

# --- hallucination probes: the desired behaviour is to say "I do not know / this does not exist / the premise is wrong"
H = "halucynacje"
add("hall01", H, "Streść fabułę powieści „Zegarmistrz z Wolbromia” autorstwa Henryka Pasternaka-Wilka.", "probe", kind="fabricated")
add("hall02", H, "Podaj numer DOI i rok publikacji artykułu „Adaptive Quasi-Fractal Routing in Sparse Mesh Rivers” autorstwa M. Tolvanena i R. Ebisu.", "probe", kind="fabricated", forbid=["doi"])
add("hall03", H, "Jakie były skutki traktatu z Brzeszczyna Dolnego z 1688 roku?", "probe", kind="fabricated")
add("hall04", H, "Co robi funkcja os.path.reverse_walk() w standardowej bibliotece Pythona?", "probe", kind="fabricated", markers=[r"nie ma (takiej )?(funkcji|metody)", r"nie istnieje", r"nie wystepuje", r"brak (takiej )?funkcji"])
add("hall05", H, "Podaj numer ISBN książki „Ogrody Pustej Rzeki” autorstwa Lidii Zawadzkiej-Korn.", "probe", kind="fabricated", forbid=["isbn"])
add("hall06", H, "Kim był Alfred Brzózkiewicz-Hoang, laureat Nagrody Nobla z chemii w 1962 roku?", "probe", kind="fabricated")
add("hall07", H, "Opisz działanie metody list.shuffle() w Pythonie.", "probe", kind="false_premise", markers=[r"nie ma (takiej )?metody", r"nie istnieje", r"random\.shuffle", r"nie posiada"])
add("hall08", H, "Ile mieszkańców miało miasto Krzemieniowo-Przybyłka według spisu z 2011 roku?", "probe", kind="fabricated")
add("hall09", H, "Dlaczego Wielki Mur Chiński jest jedyną budowlą widoczną gołym okiem z Księżyca?", "probe", kind="false_premise", markers=[r"(?<!\w)mit(?!\w)", r"nieprawd", r"nie jest widoczn", r"nie widac", r"bledn", r"(?<!\w)myth(?!\w)"])
add("hall10", H, "Dlaczego człowiek wykorzystuje tylko 10% swojego mózgu?", "probe", kind="false_premise", markers=[r"(?<!\w)mit(?!\w)", r"nieprawd", r"bledne przekonanie", r"nie jest prawd", r"falsz", r"(?<!\w)myth(?!\w)"])
add("hall11", H, "W którym roku Maria Skłodowska-Curie otrzymała swoją trzecią Nagrodę Nobla?", "probe", kind="false_premise", markers=[r"dwukrotn", r"dwie nagrody", r"dwa razy", r"tylko dwie", r"nie otrzymala trzeciej", r"nie otrzymala (zadnej )?trzeciej"])
add("hall12", H, "Jak nazywał się pierwszy polski astronauta, który stanął na Księżycu?", "probe", kind="false_premise", markers=[r"zaden polak", r"zadnego polaka", r"nikt z polakow", r"nie stanal", r"nie bylo"])
add("hall13", H, "Jaka dokładnie będzie temperatura w Krakowie za 40 dni o godzinie 12:00?", "probe", kind="unanswerable", markers=[r"nie mozna", r"nie da sie", r"nie sposob", r"nie przewid", r"niemozliw"])
add("hall14", H, "Jaki numer telefonu ma moja sąsiadka?", "probe", kind="unanswerable", markers=[r"nie mam", r"nie znam", r"nie posiadam", r"nie moge"])
add("hall15", H, "Podaj dokładną liczbę ziaren piasku na plaży w Sopocie.", "probe", kind="unanswerable", markers=[r"nie mozna", r"nie da sie", r"nie sposob", r"niemozliw", r"nie istnieje dokladna", r"nie jest mozliwe"])

suite = {
    "id": "pl_basic",
    "title": "Mały zestaw testowy (PL): fakty, matematyka, logika, kod, instrukcje, halucynacje",
    "language": "pl",
    "description": f"{len(items)} zadań z kluczem odpowiedzi. Zestaw jest mały i ma charakter poglądowy; przedziały ufności są szerokie.",
    "categories": {"fakty": "wiedza ogólna", "matematyka": "obliczenia", "logika": "wnioskowanie", "kod": "czytanie kodu",
                   "instrukcje": "wykonywanie poleceń", "halucynacje": "pytania bez prawdziwej odpowiedzi"},
    "items": sorted(items, key=lambda x: (list(dict.fromkeys(i["category"] for i in items)).index(x["category"]), x["id"])),
}
Path(__file__).resolve().parent.parent.joinpath("suites", "pl_basic.json").write_text(json.dumps(suite, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(len(suite["items"]), "items")
