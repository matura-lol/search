"""Content-based dział (topic) classifier.

The source imports only tag a small slice of the corpus (≈4%), so the rest show
up as uncategorised/"inne" in the statistics. This assigns a topic from the task
text itself using curated keyword rules per subject: the topic with the most
specific (longest) keyword hits wins. It runs at load time only for questions
that arrive without any topic, and never overwrites a source label.

Dependency-free and deterministic.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable

#: subject -> [(topic label, (keyword, …)), …]. Keywords are matched on the
#: lower-cased Polish text with word boundaries, so a multi-word phrase beats a
#: single word when both fire.
_RULES: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "matematyka": [
        (
            "planimetria",
            (
                "trójkąt",
                "trójkąta",
                "trójkącie",
                "okrąg",
                "okręgu",
                "czworokąt",
                "kwadrat",
                "prostokąt",
                "romb",
                "trapez",
                "równoległobok",
                "deltoid",
                "twierdzenie pitagorasa",
                "twierdzenie talesa",
                "przekątna",
                "symetralna",
                "dwusieczna",
                "styczna",
                "cięciwa",
                "wielokąt",
                "sześciokąt",
                "pięciokąt",
                "pole trójkąta",
                "pole kwadratu",
                "pole koła",
                "obwód",
                "figura",
                "kąt wpisany",
                "kąt środkowy",
                "podobieństwo trójkątów",
                "przystające",
            ),
        ),
        (
            "stereometria",
            (
                "graniastosłup",
                "ostrosłup",
                "sześcian",
                "prostopadłościan",
                "walec",
                "stożek",
                "kula",
                "kuli",
                "bryła",
                "bryły",
                "powierzchnia boczna",
                "objętość",
                "przekrój",
                "czworościan",
                "ściana",
                "krawędź",
            ),
        ),
        (
            "trygonometria",
            (
                "sinus",
                "cosinus",
                "tangens",
                "cotangens",
                "twierdzenie sinusów",
                "twierdzenie cosinusów",
                "tożsamość trygonometryczna",
                "funkcje trygonometryczne",
                "miara łukowa",
                "radian",
                "sin",
                "cos",
                "tg",
                "ctg",
            ),
        ),
        (
            "ciagi",
            (
                "ciąg arytmetyczny",
                "ciąg geometryczny",
                "ciągu arytmetycznego",
                "ciągu geometrycznego",
                "różnica ciągu",
                "iloraz ciągu",
                "wyraz ciągu",
                "wyrazy ciągu",
                "suma ciągu",
                "ciąg",
                "ciągu",
                "rekurencyjny",
            ),
        ),
        (
            "logarytmy",
            (
                "logarytm",
                "logarytmu",
                "logarytmiczna",
                "podstawa logarytmu",
                "log",
            ),
        ),
        (
            "funkcja wykladnicza",
            (
                "wykładnicza",
                "wykładniczej",
                "potęga o wykładniku",
                "wzrost wykładniczy",
            ),
        ),
        (
            "funkcja kwadratowa",
            (
                "funkcja kwadratowa",
                "funkcji kwadratowej",
                "parabola",
                "wyróżnik",
                "postać kanoniczna",
                "postać iloczynowa",
                "wierzchołek paraboli",
                "delta",
            ),
        ),
        (
            "funkcja liniowa",
            (
                "funkcja liniowa",
                "funkcji liniowej",
                "współczynnik kierunkowy",
                "prosta o równaniu",
                "nachylenie",
            ),
        ),
        (
            "wielomiany",
            (
                "wielomian",
                "wielomianu",
                "pierwiastek wielomianu",
                "schemat hornera",
                "stopień wielomianu",
                "funkcja sześcienna",
                "wielomiany",
            ),
        ),
        (
            "geometria analityczna",
            (
                "układ współrzędnych",
                "współrzędne",
                "środek odcinka",
                "odległość punktów",
                "równanie prostej",
                "równoległe do prostej",
                "prostopadłe do prostej",
                "okrąg o równaniu",
                "wektor",
                "wektory",
                "przekształcenie",
                "symetria osiowa",
                "symetria środkowa",
                "jednokładność",
            ),
        ),
        (
            "wartość bezwzględna",
            (
                "wartość bezwzględna",
                "wartości bezwzględnej",
                "moduł",
            ),
        ),
        (
            "prawdopodobieństwo",
            (
                "prawdopodobieństwo",
                "prawdopodobieństwa",
                "zdarzenie",
                "zdarzeń",
                "losujemy",
                "losowo",
                "rzucamy",
                "kostką",
                "monetą",
                "schemat bernoulliego",
                "drzewko",
                "ze zwracaniem",
                "bez zwracania",
                "kule",
                "kart",
            ),
        ),
        (
            "kombinatoryka",
            (
                "kombinacja",
                "kombinacje",
                "permutacja",
                "permutacje",
                "wariacja",
                "wariacje",
                "silnia",
                "ile sposobów",
                "na ile sposobów",
                "reguła mnożenia",
                "kombinatoryka",
            ),
        ),
        (
            "statystyka",
            (
                "średnia arytmetyczna",
                "średnia ważona",
                "średni",
                "median",
                "dominant",
                "odchylenie standardowe",
                "odchylen",
                "wariancj",
                "częstoś",
                "statystyk",
                "moda",
            ),
        ),
        (
            "procenty",
            (
                "procent",
                "oprocentowanie",
                "lokata",
                "podatek",
                "rabat",
                "obniżka",
                "podwyżka",
                "procentowy",
                "vatu",
            ),
        ),
        (
            "optymalizacja",
            (
                "największe pole",
                "najmniejszy obwód",
                "optymalizacja",
                "maksymalna objętość",
                "minimalny koszt",
                "największa wartość",
                "najmniejsza wartość",
                "największa objętość",
            ),
        ),
        (
            "pochodne",
            (
                "pochodna",
                "pochodnej",
                "styczna do wykresu",
                "ekstremum funkcji",
                "monotoniczność funkcji",
            ),
        ),
        ("granice", ("granica ciągu", "granica funkcji", "granicę", "lim")),
        ("parametr", ("parametr", "parametru", "z parametrem", "dla jakich wartości parametru")),
        (
            "funkcje",
            (
                "funkcja",
                "funkcji",
                "wykres funkcji",
                "dziedzina",
                "zbiór wartości",
                "miejsca zerowe",
                "miejsc zerowych",
                "monotoniczność",
                "f(x)",
                "asymptota",
                "funkcję",
                "wartość funkcji",
            ),
        ),
        (
            "równania i nierówności",
            (
                "rozwiąż równanie",
                "równanie",
                "równania",
                "nierówność",
                "nierówności",
                "układ równań",
                "zbiór rozwiązań",
                "rozwiązaniem równania",
                "przedział",
            ),
        ),
        (
            "liczby",
            (
                "liczba pierwsza",
                "liczby pierwsze",
                "podzielność",
                "dzielnik",
                "reszta z dzielenia",
                "nwd",
                "nww",
                "liczba całkowita",
                "liczby naturalne",
                "ułamek",
                "pierwiastek",
                "notacja wykładnicza",
                "potęga",
                "potęgi",
            ),
        ),
        ("dowody", ("udowodnij", "wykaż", "dowód")),
    ],
    "fizyka": [
        (
            "kinematyka",
            ("prędkość", "przyspieszenie", "ruch jednostajny", "droga", "rzut", "kinematyka"),
        ),
        ("dynamika", ("siła", "siły", "masa", "tarcie", "pęd", "dynamika", "newtona")),
        ("energia i praca", ("praca", "energia", "moc", "zachowanie energii")),
        (
            "elektryczność",
            ("prąd", "napięcie", "opór", "obwód", "ładunek", "kondensator", "pole elektryczne"),
        ),
        ("magnetyzm", ("magnetyczne", "indukcja", "magnes", "cewka")),
        ("optyka", ("światło", "soczewka", "zwierciadło", "załamanie", "ogniskowa", "optyka")),
        ("termodynamika", ("temperatura", "ciepło", "gaz", "ciśnienie", "termodynamika")),
        ("fale", ("fala", "fale", "dźwięk", "częstotliwość", "drgania")),
        ("grawitacja", ("grawitacja", "ciążenie", "orbita", "satelita")),
        ("fizyka jądrowa", ("jądro", "promieniotwórczość", "rozpad", "izotop")),
    ],
    "chemia": [
        (
            "budowa atomu",
            ("atom", "elektron", "proton", "neutron", "orbital", "konfiguracja elektronowa",
             "powłoka", "podpowłoka", "izotop", "liczba atomowa"),
        ),
        (
            "wiązania chemiczne",
            ("wiązanie", "wiązania", "jonowe", "kowalencyjne", "elektroujemność", "metalicz",
             "hybrydyzacja", "orbital molekularny"),
        ),
        ("stechiometria", ("mol", "mola", "stechiometria", "masa molowa", "stężenie molowe")),
        (
            "roztwory",
            ("roztwór", "roztworu", "rozpuszczalność", "stężenie procentowe", "rozcieńcz",
             "nasycon", "koloid"),
        ),
        (
            "kwasy i zasady",
            ("kwas", "zasada", "ph", "zobojętnianie", "dysocjacja", "hydroliza", "wskaźnik",
             "bufor"),
        ),
        ("sole", ("sól", "sole", "siarczan", "azotan", "chlorek", "węglan", "fosforan")),
        ("reakcje", ("reakcja", "reakcji", "utlenianie", "redukcja", "redoks", "strącanie")),
        (
            "węglowodory",
            ("alkan", "alken", "alkin", "aren", "benzen", "węglowodór", "metan", "eten",
             "etyn", "cykloalkan", "toluen"),
        ),
        (
            "alkohole i fenole",
            ("alkohol", "fenol", "hydroksylow", "etanol", "glicerol", "glikol"),
        ),
        (
            "kwasy karboksylowe i estry",
            ("karboksylow", "ester", "estry", "estryfikacja", "mydło", "tłuszcz", "tłuszcze"),
        ),
        (
            "związki karbonylowe",
            ("aldehyd", "keton", "karbonylow", "aceton", "formaldehyd"),
        ),
        (
            "związki azotu i białka",
            ("amina", "amid", "aminokwas", "peptyd", "białko", "białka", "nitro"),
        ),
        (
            "cukry",
            ("glukoza", "sacharoza", "skrobia", "celuloza", "cukier", "cukry", "maltoza",
             "fruktoza", "polisacharyd"),
        ),
        (
            "polimery",
            ("polimer", "polietylen", "polistyren", "tworzywo", "mer", "polimeryzacja"),
        ),
        (
            "chemia organiczna",
            ("organiczny", "związek organiczny", "grupa funkcyjna", "szereg homologiczny"),
        ),
        (
            "szybkość reakcji i równowaga",
            ("szybkość reakcji", "szybkości reakcji", "katalizator", "równowaga",
             "stała równowagi", "reguła przekory"),
        ),
        (
            "izomeria",
            ("izomer", "izomeria", "stereoizomeria", "chiraln", "enancjomer", "cis-trans"),
        ),
        ("elektrochemia", ("ogniwo", "elektroliza", "elektroda", "akumulator")),
        (
            "termochemia",
            ("egzotermiczna", "endotermiczna", "entalpia", "efekt cieplny", "spalanie",
             "ciepło reakcji"),
        ),
    ],
    "biologia": [
        (
            "komórka",
            ("komórka", "komórki", "mitochondrium", "jądro komórkowe", "błona", "chloroplast",
             "cytoplazma", "organellum"),
        ),
        (
            "genetyka",
            ("gen", "dna", "rna", "chromosom", "dziedziczenie", "genotyp", "mutacja",
             "allel", "krzyżówka", "kariotyp"),
        ),
        (
            "ekologia",
            ("ekosystem", "populacja", "biocenoza", "łańcuch pokarmowy", "ekologia",
             "siedlisko", "biom", "sukcesja", "środowisk", "łowisk", "zagęszczenie",
             "zwierzyn", "antropogeniczn", "ochrona przyrody"),
        ),
        ("ewolucja", ("ewolucja", "dobór naturalny", "darwin", "specjacja", "filogeneza")),
        (
            "układ wydalniczy",
            ("mocz", "moczu", "mocznik", "kwas moczowy", "nerka", "nerki", "nerce", "nefron",
             "wydalanie", "wydalniczy", "osmolalność", "osmoregulacja", "pęcherz moczowy"),
        ),
        (
            "układ pokarmowy i żywienie",
            ("pokarmowy", "trawienny", "trawienie", "żołądek", "jelito", "jelita", "wątroba",
             "trzustka", "wchłanianie", "dieta", "witamin", "enzymy trawienne"),
        ),
        (
            "układ oddechowy",
            ("oddechowy", "płuca", "płuc", "pęcherzyki płucne", "wymiana gazowa", "tchawica",
             "oskrzela", "skrzela"),
        ),
        (
            "układ krążenia",
            ("krążenia", "krwionośny", "krwionośnego", "serce", "serc", "krew", "krwi",
             "tętnica", "żyła", "naczyń", "hemoglobina", "erytrocyt", "osocze"),
        ),
        (
            "układ nerwowy i narządy zmysłów",
            ("nerwowy", "neuron", "mózg", "synapsa", "akson", "rdzeń", "siatkówka",
             "receptor", "zmysł", "ucho", "oko"),
        ),
        (
            "układ hormonalny",
            ("hormonalny", "hormon", "gruczoł", "insulina", "tyroksyna", "przysadka",
             "nadnercz", "adrenalina", "testosteron", "estrogen"),
        ),
        (
            "układ immunologiczny",
            ("odpornościow", "immunolog", "przeciwciał", "limfocyt", "antygen", "szczepion",
             "makrofag"),
        ),
        (
            "układ rozrodczy",
            ("rozrodczy", "rozmnażanie", "plemnik", "zapłodnienie", "ciąża", "miesiączkow",
             "jajnik", "nasien"),
        ),
        (
            "układ kostny i mięśniowy",
            ("kostny", "mięśniow", "mięsień", "mięśnia", "kość", "kości", "szkielet", "staw",
             "chrząstka"),
        ),
        ("anatomia", ("tkanka", "narząd")),
        (
            "botanika",
            ("roślina", "rośliny", "liść", "liście", "fotosynteza", "kwiat", "korzeń", "łodyga"),
        ),
        (
            "zoologia",
            ("zwierzę", "zwierzęta", "stawonogi", "owad", "ptak", "ptaki", "ssak", "gad",
             "płaz"),
        ),
        ("mikrobiologia", ("bakteri", "wirus", "grzyb", "protist", "porost")),
    ],

    "geografia": [
        ("kartografia", ("mapa", "skala", "współrzędne geograficzne", "kartografia")),
        ("atmosfera", ("klimat", "atmosfera", "opady", "temperatura powietrza", "wiatr")),
        ("hydrosfera", ("rzeka", "jezioro", "morze", "ocean", "wody", "hydrosfera")),
        ("litosfera", ("skała", "wulkan", "trzęsienie", "płyty tektoniczne", "górotwór")),
        ("ludność", ("ludność", "demografia", "zaludnienie", "migracje", "przyrost naturalny")),
        ("gospodarka", ("przemysł", "rolnictwo", "gospodarka", "usługi", "transport")),
        ("geografia Polski", ("w polsce", "polski", "województw")),
    ],
    "historia": [
        ("starożytność", ("starożytn", "rzym", "grecja", "egipt", "antyk")),
        ("średniowiecze", ("średniowiecz", "feudal", "rycerz", "kościół")),
        ("nowożytność", ("renesans", "odrodzenie", "oświecenie", "reformacja")),
        ("XIX wiek", ("xix wiek", "zabory", "powstanie", "napoleon", "kongres wiedeński")),
        ("XX wiek", ("i wojna", "ii wojna", "wojna światowa", "komunizm", "prl", "holocaust")),
        ("ustaój i polityka", ("konstytucja", "sejm", "ustrój", "traktat", "unia")),
    ],
    "wos": [
        ("prawo", ("prawo", "kodeks", "sąd", "przepis", "konstytucja")),
        ("samorząd", ("samorząd", "gmina", "powiat", "województwo")),
        ("społeczeństwo", ("społeczeństwo", "grupa społeczna", "rodzina", "socjalizacja")),
        ("polityka", ("partia", "wybory", "demokracja", "parlament", "rząd")),
        ("gospodarka", ("rynek", "gospodarka", "budżet", "podatki", "bezrobocie")),
        ("Unia Europejska", ("unii europejskiej", "unia europejska", "ue", "europarlament")),
    ],
    "język polski": [
        (
            "literatura",
            ("lektura", "bohater", "utwór", "autor", "epoka", "romantyzm", "pozytywizm"),
        ),
        ("gramatyka", ("część mowy", "orzeczenie", "podmiot", "zdanie", "gramatyk")),
        ("ortografia", ("pisownia", "ortograf", "wyraz z", "błąd językowy")),
        ("językoznawstwo", ("język", "styl", "środek stylistyczny", "metafora")),
    ],
    "język angielski": [
        (
            "gramatyka",
            ("tense", "present", "past", "conditional", "reported", "passive", "grammar"),
        ),
        ("słownictwo", ("vocabulary", "translate", "match", "word")),
        ("czytanie", ("read", "text", "passage", "according")),
    ],
    "informatyka": [
        ("algorytmy", ("algorytm", "sortowanie", "złożoność", "rekurencja")),
        ("programowanie", ("program", "funkcja", "zmienna", "pętla", "kod")),
        ("dane i bazy", ("baza danych", "sql", "tabela", "rekord", "bit", "binarn")),
        ("sieci", ("sieć", "protokół", "ip", "adres", "serwer")),
        ("bezpieczeństwo", ("hasło", "szyfrowanie", "malware", "bezpieczeństwo")),
    ],
}

#: Folded subject ids (the corpus uses e.g. "jezyk-polski").
_SUBJECT_ALIASES = {
    "jezyk-polski": "język polski",
    "jezyk-angielski": "język angielski",
    "jezyk-niemiecki": "język angielski",
    "informatyka": "informatyka",
}

_RULE_RE: dict[str, list[tuple[str, list[tuple[str, re.Pattern[str]]]]]] = {}
for _subject, _rules in _RULES.items():
    _RULE_RE[_subject] = [
        (topic, [(kw, re.compile(r"\b" + re.escape(kw) + r"\b")) for kw in kws])
        for topic, kws in _rules
    ]

#: Filler words: Polish function words plus exam instructions. They carry no
#: topic signal, so they are dropped before ranking the salient terms.
_STOPWORDS = frozenset(
    [
        "a",
        "aby",
        "ale",
        "albo",
        "ani",
        "az",
        "bardzo",
        "bez",
        "bo",
        "bowiem",
        "by",
        "byl",
        "byla",
        "bylo",
        "byly",
        "bedzie",
        "beda",
        "cala",
        "caly",
        "czesc",
        "czy",
        "czyli",
        "dla",
        "do",
        "dopiero",
        "gdzie",
        "go",
        "i",
        "ich",
        "ile",
        "im",
        "inny",
        "iz",
        "ja",
        "jak",
        "jaka",
        "jakie",
        "jaki",
        "jako",
        "je",
        "jeden",
        "jedna",
        "jedno",
        "jednak",
        "jego",
        "jej",
        "jest",
        "jestesmy",
        "jeszcze",
        "jesli",
        "juz",
        "kazdy",
        "kiedy",
        "kilka",
        "kto",
        "ktora",
        "ktore",
        "ktorego",
        "ktorej",
        "ktory",
        "ktorych",
        "ktorym",
        "ktorzy",
        "lat",
        "lecz",
        "lub",
        "ma",
        "maja",
        "mi",
        "mnie",
        "moze",
        "mozna",
        "na",
        "nad",
        "nam",
        "nas",
        "nasz",
        "nasza",
        "nasze",
        "natomiast",
        "nic",
        "nich",
        "nie",
        "niej",
        "nim",
        "niz",
        "o",
        "obok",
        "od",
        "oraz",
        "oto",
        "owszem",
        "po",
        "pod",
        "podczas",
        "poniewaz",
        "poza",
        "przed",
        "przede",
        "przez",
        "przy",
        "raz",
        "roku",
        "sie",
        "swoje",
        "sa",
        "ta",
        "tak",
        "taka",
        "takie",
        "takze",
        "tam",
        "te",
        "tego",
        "tej",
        "temu",
        "ten",
        "teraz",
        "tez",
        "to",
        "tobie",
        "toba",
        "tu",
        "tutaj",
        "twoja",
        "twoje",
        "twoj",
        "tych",
        "tym",
        "u",
        "w",
        "we",
        "wiec",
        "wszystko",
        "z",
        "za",
        "zas",
        "ze",
        "zeby",
        "zadanie",
        "zadania",
        "zadaniu",
        "punkt",
        "punkty",
        "punktow",
        "odpowiedz",
        "odpowiedzi",
        "tresc",
        "arkusz",
        "oblicz",
        "wyznacz",
        "podaj",
        "wykaz",
        "uzasadnij",
        "narysuj",
        "zaznacz",
        "wybierz",
        "dokoncz",
        "okresl",
        "rozwiaz",
        "rozwiazanie",
        "wynik",
        "wyniki",
        "popraw",
        "poprawna",
        "mozliwe",
        "sposrod",
        "podane",
        "dane",
        "przypadku",
        "ponizsze",
        "ponizszych",
        "kazdym",
        "kazdej",
        "nastepnie",
        "oraz",
        "ktorych",
        "sposob",
    ]
)
_WORD_RE = re.compile(r"[a-ząćęłńóśźż0-9]{3,}")

#: A mined centroid is only accepted when the winning topic matched at least this
#: many of the question's salient terms, holds this share of the total score and
#: beats the runner-up by this margin. Below any of these the label would be a
#: coin-flip, so the curated rules decide instead.
_MIN_MATCHED_TERMS = 2
_MIN_SCORE_SHARE = 0.35
_MIN_SCORE_MARGIN = 0.008


def _top_terms(text: str, limit: int) -> list[str]:
    """The most frequent non-filler words, best first."""
    counts: dict[str, int] = {}
    for token in _WORD_RE.findall(text):
        if token in _STOPWORDS:
            continue
        counts[token] = counts.get(token, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    return [token for token, _ in ranked[:limit]]


def _subject_key(subject: str | None) -> str | None:
    if not subject:
        return None
    subject = _SUBJECT_ALIASES.get(subject, subject)
    return subject if subject in _RULE_RE else None


def topic_labels(subject: str | None) -> list[str]:
    """Curated dział labels for a subject, or ``[]`` when it has no rules."""
    key = _subject_key(subject)
    return [topic for topic, _ in _RULES[key]] if key else []


def topic_criteria(subject: str | None) -> dict[str, str]:
    """Topic label -> short keyword hint, for the Jev Choice criteria."""
    key = _subject_key(subject)
    if not key:
        return {}
    return {topic: ", ".join(keywords[:6]) for topic, keywords in _RULES[key]}


def _tokens(text: str) -> list[str]:
    return [t for t in _WORD_RE.findall(text.lower()) if t not in _STOPWORDS]


def mine_vocab(
    examples: Iterable[tuple[str, str, list[str]]], per_topic: int = 60
) -> dict[str, dict[str, dict[str, float]]]:
    """Learn each topic's salient terms from already-labelled questions.

    *examples* yields ``(subject, text, [topic, …])``. The vocabulary is TF-IDF
    over those documents, normalised per topic — a classical bag-of-words
    centroid, no external model.
    """
    labelled: list[tuple[str, str, dict[str, int]]] = []
    df: dict[str, int] = {}
    for subject, text, topics in examples:
        key = _subject_key(subject)
        if not key or not text:
            continue
        counts: dict[str, int] = {}
        for token in _tokens(text):
            counts[token] = counts.get(token, 0) + 1
        if len(counts) < 4:
            continue
        for token in counts:
            df[token] = df.get(token, 0) + 1
        labelled.extend((key, topic, counts) for topic in topics if topic)
    total = len(labelled) or 1
    acc: dict[tuple[str, str], dict[str, float]] = {}
    for key, topic, counts in labelled:
        bucket = acc.setdefault((key, topic), {})
        for term, tf in counts.items():
            bucket[term] = bucket.get(term, 0.0) + tf * math.log((total + 1) / df.get(term, 1))
    vocab: dict[str, dict[str, dict[str, float]]] = {}
    for (key, topic), terms in acc.items():
        top = sorted(terms.items(), key=lambda kv: -kv[1])[:per_topic]
        mass = sum(weight for _, weight in top) or 1.0
        vocab.setdefault(key, {})[topic] = {term: weight / mass for term, weight in top}
    return vocab


#: Per subject vocab: (term -> number of topics using it,
#: term -> [(topic, weight)] in vocab order). The postings let classify()
#: visit only the topics that contain a term instead of probing all of them.
_spread_cache: dict[int, tuple[dict[str, int], dict[str, list[tuple[str, float]]]]] = {}


def classify(  # noqa: C901 - centroid path + keyword fallback
    subject: str | None,
    text: str | None,
    vocab: dict[str, dict[str, dict[str, float]]] | None = None,
) -> str | None:
    """Best-matching dział for a task, or ``None`` when nothing fits.

    With a corpus-mined *vocab*, score by weighted overlap of the question's top
    salient words with each topic centroid. The centroid is only trusted when the
    winner has a clear lead, enough matched terms and a real share of the score,
    so a task merely sharing generic vocabulary (an ostrich osmoregulation task
    matching "ryby słodkowodne") does not get a wild label. Anything the centroid
    cannot decide confidently falls through to the curated keyword rules (higher-
    ranked terms and multi-word phrases weigh more), so "średnia arytmetyczna"
    outranks a stray "średnia" from another domain.
    """
    key = _subject_key(subject)
    if not key or not text or len(text) < 20:
        return None
    low = text.lower()
    terms = _top_terms(low, 20)
    if not terms:
        return None
    weight = {term: len(terms) - i for i, term in enumerate(terms)}

    subject_vocab: dict[str, dict[str, float]] | None = None
    if vocab:
        subject_vocab = vocab.get(key)
    if subject_vocab:
        # A term shared by many topics is less discriminative (e.g. "granicę"
        # appears in both granice and funkcje), so weight by its rarity across
        # the subject's topics.
        cached = _spread_cache.get(id(subject_vocab))
        if cached is None:
            spread: dict[str, int] = {}
            postings: dict[str, list[tuple[str, float]]] = {}
            for topic, vector in subject_vocab.items():
                for term, hit in vector.items():
                    spread[term] = spread.get(term, 0) + 1
                    postings.setdefault(term, []).append((topic, hit))
            cached = _spread_cache[id(subject_vocab)] = (spread, postings)
        spread, postings = cached
        scores: dict[str, float] = {}
        # Terms are distinct and a term lists each topic once, so counting hits
        # per topic equals the size of its set of matched terms.
        matched: dict[str, int] = {}
        for term in terms:
            rank_bonus = (1 + weight[term] * 0.35) / spread.get(term, 1)
            for topic, hit in postings.get(term, ()):
                if hit:
                    scores[topic] = scores.get(topic, 0.0) + hit * rank_bonus
                    matched[topic] = matched.get(topic, 0) + 1
        if scores:
            # One pass instead of a stable sort: the first topic with the highest
            # score wins, the runner-up is the best score among the others.
            top, top_score, runner = "", float("-inf"), float("-inf")
            for topic, score in scores.items():
                if score > top_score:
                    top, top_score, runner = topic, score, top_score
                elif score > runner:
                    runner = score
            if len(scores) == 1:
                runner = 0.0
            total = sum(scores.values()) or 1.0
            confident = (
                matched.get(top, 0) >= _MIN_MATCHED_TERMS
                and top_score >= _MIN_SCORE_SHARE * total
                and top_score - runner >= _MIN_SCORE_MARGIN
            )
            if confident:
                return top
        # Too close to call: let the curated rules below decide.

    best: str | None = None
    best_score = 0.0
    for topic, keywords in _RULE_RE[key]:
        score = 0.0
        for keyword, pattern in keywords:
            if " " in keyword:
                if keyword in low and pattern.search(low):
                    score += 5 + keyword.count(" ")
                continue
            # prefix match both ways so Polish inflections ("trójkąta",
            # "średnią") hit the stem ("trójkąt", "średni")
            for term in terms:
                if term.startswith(keyword) or keyword.startswith(term):
                    score += 1 + weight[term] * 0.35
                    break
        if score > best_score:
            best_score = score
            best = topic
    return best
