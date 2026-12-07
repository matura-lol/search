# Taxonomy, Jev & Metadata Modules Reference

This document provides exhaustive technical documentation for the modules responsible for official examination taxomomies (`informator_topics.py`), TypeSafe Jev AI tagging, verification, and reassignment (`jev.py`), hidden machine-only meta-tags (`metatags.py`), vocational trade codes (`vocational.py`), hierarchical PostgreSQL ltree paths (`taxonomy.py`), statistics topic refinement (`math_topics.py`), and content-based topic classification (`topics_engine.py`).

---

## 1. Module Architecture & Role

The taxonomy and tagging subsystem bridges raw OCR text and unlabelled exercises with structured metadata required for high-precision search, faceted filtering, and semantic grouping. 

```
[ CKE Informatory PDFs ]        [ Scraped Task Banks ]       [ Raw Corpus Questions ]
           │                               │                              │
           ▼                               ▼                              ▼
  informator_topics.py            topics_engine.py / math_topics.py      db.py
           │                               │                              │
           └───────────────┬───────────────┘                              │
                           ▼                                              │
                    TypeSafe Jev AI Tagging (`jev.py`) ───────────────────┤
                           │                                              │
                           ├──────────────────────────────┐               │
                           ▼                              ▼               ▼
                 Capability Vectors (`vec`)       Group ID Signatures   metatags.py
                           │                              │               │
                           └───────────────┬──────────────┘               │
                                           ▼                              │
                                PostgreSQL (`load.py`) ───────────────────┘
```

Key architectural goals achieved by these modules:
1. **Authoritative Curriculum Alignment**: Extracting exact official *działy* (content areas) directly from Centralna Komisja Egzaminacyjna (CKE) *informatory*.
2. **Deterministic & AI Hybrid Tagging**: Combining regex-driven deterministic parsing (command verbs, data representations, vocational symbols, statistics isolation) with structured AI inference (TypeSafe Jev).
3. **Capability Vectors & Group Signatures**: Encoding multi-dimensional task attributes (methods, answer forms, cognitive capabilities, difficulty) into dense numerical vectors and deterministic group identifiers (`group_id`).
4. **Answer Verification & Reassignment**: Auditing stored keys and rubrics against task contents to isolate mismatches and reassign orphaned answers.

---

## 2. `informator_topics.py` (CKE Dział Taxonomy Extraction)

### Purpose & Mechanics
`src/search_matugen/informator_topics.py` crawls the inventory for CKE *informator-maturalny* PDFs, extracts text via the OCR cache, and parses official `Wymaganie szczegółowe` headings into per-subject *dział* taxonomies (`data/jev/informator_topics.json`).

### Key Regex Patterns & Parsing Logic
- **Heading Identification**:
  - `_ROMAN`: Matches roman numerals followed by section titles:
    ```python
    _ROMAN = re.compile(
        r"Wymagani[ae]\s+szczegółow\w*[^\n]{0,80}\n?\s*([IVXL]{1,5})\.\s*"
        r"([A-ZŻŹĆĄŚĘŁÓŃ][^\n]{2,90})",
        re.S,
    )
    ```
  - `_HEADING`: Fallback for headings introducing criteria lists (`… Zdający:`):
    ```python
    _HEADING = re.compile(
        r"(?m)^\s*([IVXL]{1,5})\.\s*([A-ZŻŹĆĄŚĘŁÓŃ][^\n]{2,90}?)"
        r"\s*[.:]\s*(?:Zdający|Uczeń|Zdający|\[)"
    )
    ```
- **General Skill Filtering (`_GENERAL_SKILLS`)**:
  Headings describing *how* a task is approached rather than *what* it is about (e.g., `"analiza i interpretacja historyczna"`, `"modelowanie matematyczne"`, `"rozumowanie i argumentacja"`) are explicitly dropped so they do not pollute topic taxonomies.
- **Structural Heading Exclusion (`_NOT_CONTENT`)**:
  Administrative sections such as `"wstęp"`, `"zasady oceniania"`, and `"struktura i forma egzaminu"` are filtered out.
- **Roman Numeral Conversion (`_roman_value`)**:
  Supports standard and variant roman numerals (including OCR artifacts like `"IIII"` for IV) mapped to stable integer orders for canonical sorted output.

### Curated Additions and Fallbacks
- **`_ADDS`**: Fills gaps where newest informatory omit older terminology needed by arkusze (e.g., `"Granice"` for mathematics, `"Ekologia"` for biology, international relations for WOS).
- **`_FALLBACK`**: Complete curated taxonomies for subjects where OCR headings are unreliable (informatyka, Polish, modern languages) or skill-based. Modern languages share `_LANGUAGE_TOPICS`.

### Public API
- `extract() -> dict[str, list[str]]`: Walks inventory, parses newest informator per subject.
- `build() -> dict[str, list[str]]`: Merges extracted działy with `_ADDS` and `_FALLBACK`, writing `data/jev/informator_topics.json`.
- `topic_labels(subject: str | None) -> list[str]`: Retrieves official działy for a subject.

---

## 3. `jev.py` (TypeSafe Jev AI Tagging, Verification & Reassignment)

### Purpose & Architecture
`src/search_matugen/jev.py` interfaces with OpenCode Zen (`https://opencode.ai/zen/v1/systemone`) using model `jev-1.13` to perform structured, typed evaluations of every question in the corpus across three CLI pipeline stages: `jev-tag`, `jev-check`, and `jev-reassign`.

### Tagging Mechanics (`jev-tag`)
Each question state is evaluated against ~16 atomic Choice, Score, and Noul questions:
1. **`dzial` (Choice)**: Subject-specific dział from informator taxonomy or extra dictionaries (`_EXTRA_TOPICS`, `_CROSS_SUBJECT_TOPICS`, `_VOCATIONAL_TOPICS`).
2. **`trudnosc` (Score)**: Difficulty level mapped to 5 `DIFFICULTY_LABELS` (`"bardzo łatwe"` to `"bardzo trudne"`).
3. **`metoda` (Choice)**: Solution method independent of subject (`"rachunek"`, `"dowod"`, `"analiza_zrodla"`, `"interpretacja_danych"`, `"doswiadczenie"`, `"rysunek_techniczny"`, `"algorytm"`, `"wypowiedz"`, `"gramatyka"`, `"fakty"`, `"inne"`).
4. **`forma` (Choice)**: Expected answer form (`"liczba"`, `"wyrazenie"`, `"wybor"`, `"prawda_falsz"`, `"krotka_odpowiedz"`, `"wypracowanie"`, `"dowod"`, `"rysunek"`, `"kod"`, `"inne"`).
5. **Cognitive & Operational Criteria**:
   - Bloom's level (`poziom_bloom`: zapamiętanie, zrozumienie, zastosowanie, analiza, ocena).
   - Time band (`czas`: 5 bands from `<2 min` to `>20 min`).
   - Tool needs (`wymaga_tablic`, `wymaga_kalkulatora`, `zgodny_przedmiot`).
   - Ten `Noul` capability flags (`wymaga_rachunku`, `wymaga_dowodu`, `wymaga_analizy_tekstu`, `wymaga_interpretacji_danych`, `wymaga_doswiadczenia`, `wymaga_programowania`, `wymaga_wiedzy_faktograficznej`, `wymaga_rysunku`, `wymaga_wyjasnienia`, `wymaga_pojec`).

### Capability Vector & Group ID Generation
- **Capability Vector (`capability_vector`)**: Assembles method probability masses, form probability masses, capability boolean/float values, and normalized difficulty into a dense floating-point vector of dimension `VECTOR_DIMS` (`len(METHODS) + len(ANSWER_FORMS) + len(CAPABILITIES) + 1`).
- **Group ID (`group_of`)**: Builds a stable slugified signature string:
  `{subject}/{topic}/{method}/{difficulty_level}/{capability_bits:x}`.
  This assigns questions into precomputed problem groups for similarity browsing.

### Answer Verification (`jev-check`)
- **Purpose**: Audits whether stored answers, keys, or worked solutions (`answer_text`, `answer`, `solution`) match the task content.
- **Threshold (`MISMATCH_THRESHOLD = 0.2`)**: Evaluates `poprawnosc` (Noul). Because stored answers often contain CKE marking schemes (rubrics with sample student answers), scoring is conservative. Values below 0.2 indicate real discrepancies (wrong task, contradictory text) and are logged to `data/jev/mismatches.jsonl`.

### Answer Reassignment (`jev-reassign`)
- **Purpose**: Treats flagged mismatches as an orphan pool and re-matches them to correct candidate answers.
- **Workflow**:
  1. Gathers candidate answers from the same Jev `group_id`, widening to subject + topic, then subject.
  2. Asks Jev (`_choose_answer`) which candidate answer correctly solves the orphan question.
  3. Enforces a greedy one-to-one pass (worst mismatches first; each candidate answer is consumed at most once).
  4. Requires a confirmation Noul (`confirm >= 0.5`). Writes proposals to `data/jev/reassignments.jsonl` for human/agent audit without mutating the corpus source files.

---

## 4. `metatags.py` (Hidden Machine-Only Meta-Tags)

### Purpose
`src/search_matugen/metatags.py` extracts non-displayed machine-only tags and merges them into `meta_norm` (and `meta_vec`). This enables natural language queries such as `"zadania na dowodzenie"` or `"wymaga tablic"` to successfully anchor target tasks even when those exact keywords are absent from the OCR body text.

### Extraction Sources
1. **Deterministic Regex Extraction (`deterministic`)**:
   - **Command Verbs (`_COMMANDS`, `_COMMAND_ROOTS`)**: Detects instructional imperatives across Polish inflections (e.g., `"wykaż"`/`"udowodni"` → `dowod`, `"oblicz"` → `oblicz`, `"narysuj"`/`"sporządź"` → `narysuj`).
   - **Data Representations (`_REPRESENTATIONS`, `_REPR_ROOTS`)**: Detects embedded visual assets (`wykres`, `tabela`, `rysunek`, `schemat`, `wzor`, `uklad wspolrzednych`, `mapa`, `diagram`, `zdjecie`).
2. **Jev-Derived Meta-Tags (`from_tag`)**:
   - Bloom taxonomy levels (`zapamiętanie`, `zrozumienie`, `zastosowanie`, `analiza`, `ocena tworzenie`).
   - Estimated time bands (`czas do 2 min`, `czas 3 5 min`, etc.).
   - Resource requirements (`tablice`, `kalkulator`).

---

## 5. `vocational.py` (Vocational Exam Qualification Symbols)

### Purpose & Trade Grouping
`src/search_matugen/vocational.py` models the Polish vocational exam corpus (`egzamin-zawodowy`), mapping legacy qualification codes (`EE.08`, `ELM.01`, `INF.03`) and single-letter group prefixes (`EE`, `INF`, `MG`) to official trade groups (`CATEGORIES`) and professional titles (`TRADES`).

### Key Structures
- **`CATEGORIES`**: Maps 8 primary technical trade groups (`Administracyjno-Usługowy`, `Budowlany`, `Elektryczno-Elektroniczny`, `Mechaniczny i Górniczo-Hutniczy`, `Rolniczo-Leśny`, `Turystyczno-Gastronomiczny`, `Medyczno-Społeczny`, `Artystyczny`) to their qualification symbol sets.
- **`Trade` Dataclass**: Captures canonical profession data (`slug`, `title`, `category`, `codes`, `symbols`, `aliases`), exposing `.query_str` for precise `tsquery` construction.
- **Query Tokenization & Detection (`find_trade`)**:
  - Scans query tokens for the word `"technik"` or vocational context flags (`"praktyczny"`, `"kwalifikacja"`).
  - Matches trade stems (`_TRADE_STEMS`) with or without contextual words depending on ambiguity (`_UNAMBIGUOUS_STEMS`).
- **Symbol & Code Extraction**:
  - `symbols_in(text)`: Extracts uppercase qualification symbols.
  - `codes_in(text)`: Extracts full zero-padded codes (`EE.8` → `EE.08`).

---

## 6. `taxonomy.py`, `math_topics.py`, & `topics_engine.py`

### 6.1 `taxonomy.py` (Hierarchical Ltree Path Modeling)
Maps informator topics and subject taxonomies into canonical PostgreSQL `ltree` paths (e.g., `matematyka.algebra.wielomiany`, `biologia.cytologia.komorka.mitochondria`).
- **`slugify_label(text)`**: Converts arbitrary Polish strings into valid `ltree` label segments by replacing diacritics (ł→l, ą→a, etc.) and stripping non-alphanumeric characters (restricted to `[A-Za-z0-9_]`).
- **`topic_to_path(subject, topic)`**: Looks up topic-to-parent mappings in `_TOPIC_PARENTS` and constructs fully qualified ltree dot-separated strings.

### 6.2 `math_topics.py` (Statistics Topic Refinement)
Upstream sources tag statistics tasks under the coarse mathematics label `"prawdopodobieństwo"` due to CKE grouping (`"Kombinatoryka, rachunek prawdopodobieństwa i statystyka"`). 
- **`statistics_topics(text)`**: Uses compiled regex patterns (`_PATTERNS`) to isolate specific statistical sub-topics (`"średnia arytmetyczna"`, `"mediana"`, `"dominanta"`, `"odchylenie standardowe"`, `"wariancja"`, etc.).
- **`refine_topics(topics, text, subject)`**: Appends statistics sub-topics and drops bare probability tags when no real probability cue (`_PROBABILITY_CUE`) is present in the task text.

### 6.3 `topics_engine.py` (Content-Based Topic Classifier)
Runs at load time for questions arriving without source labels, assigning a topic from task text using a hybrid classification strategy:
1. **Centroid Classification (`mine_vocab`, `classify`)**: Computes TF-IDF weighted bag-of-words centroids over labelled examples. If a topic achieves sufficient matched terms (`_MIN_MATCHED_TERMS`), score share (`_MIN_SCORE_SHARE`), and margin over the runner-up, it wins.
2. **Curated Keyword Rules (`_RULES`)**: If centroid classification is inconclusive, falls back to multi-word phrase and keyword rule matching with word boundary enforcement. Multi-word phrases weigh heavier than single tokens.
