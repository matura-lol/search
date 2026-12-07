# matura.lol

Wyszukiwarka zadań szkolnych i egzaminacyjnych. Indeksuje cały
zbiór `../arkusze` (matura, egzamin ósmoklasisty i gimnazjalny, sprawdziany,
informatory, transkrypcje), wycina zadania po `Zadanie N` (wypracowania po
`Temat N`), dopasowuje klucze odpowiedzi i pozwala szukać pełnotekstowo.

## Otwarte repozytoria

Projekt jest w pełni otwarty:

- **GitHub:** wszystkie repozytoria (kod, dane, modele, tagowanie Jev) żyją w
  organizacji [github.com/matura-lol](https://github.com/matura-lol).
- **Hugging Face:** kompletne, nieskompresowane dane oraz wytrenowane modele
  publikujemy w organizacji [huggingface.co/matura-lol](https://huggingface.co/matura-lol).

## Architektura

```
arkusze/ (PDF-y, read-only)
   └─ inventory → ocr → segment → math-import → site-import → informator-import
        → jev-tag → jev-check → jev-reassign → images → load → serve
                                                       │
                                              PostgreSQL (FTS + pg_trgm)
                                                       │
                                    FastAPI /api/* + /pdf/* + /sitemap.xml + web/
```

- **OCR** to głównie warstwa tekstowa PDF (szybka, dokładna). Zeskanowane strony
  (≈0,3% korpusu) przechodzą drugi przebieg Tesseract (`ocr-tesseract`).
- **Segmentacja** tnie dokument po nagłówkach `Zadanie N[.M]` / `Temat N`; ten
  sam mechanizm tnie klucz odpowiedzi. Zadania zamknięte dostają literę, otwarte
  — treść rubryki/model odpowiedzi.

## Wymagania

- Python ≥ 3.13 + [uv](https://docs.astral.sh/uv/)
- `tesseract` z językami `pol` i `eng` (tylko dla zeskanowanych stron)
- PostgreSQL (kontener `scripts/db-up.sh`)

## Szybki start

```bash
bash scripts/db-up.sh                 # startuje kontener PostgreSQL (127.0.0.1:5433)
uv sync                               # zależności (w firejail: UV_CACHE_DIR=$PWD/.uv-cache)
uv run search-matugen inventory       # skan ../arkusze → data/inventory.json
uv run search-matugen ocr             # warstwa tekstowa (szybko)
uv run search-matugen ocr-tesseract   # zeskanowane strony (wolno, opcjonalnie)
uv run search-matugen segment         # treści zadań + klucze
uv run search-matugen math-import     # import gotowej matematyki
uv run search-matugen site-import     # import zadań i rozwiązań SVG
uv run search-matugen images          # wycinanie WebP (długo, można w tle)
uv run search-matugen load            # ładowanie do PostgreSQL
uv run search-matugen serve           # http://127.0.0.1:8090
```

## API i MCP (dla skryptów i agentów AI)

Każda rzecz widoczna w UI ma maszynowy odpowiednik, więc nie trzeba crawlowac
HTML-a. Serwer startuje tak samo (`serve`); API jest pod `/api`, a serwer MCP
pod `/mcp`.

- `GET /api` — katalog endpointów (JSON).
- `GET /api/openapi.json` — pełny schemat OpenAPI 3.
- `GET /api/search?q=…` — szukanie pełnotekstowe (`subject`, `category`, `level`,
  `ptype`, `year`, `sort`, `page`, `limit`).
- `GET /api/paper/{paper_id}` — metadane arkusza i **wszystkie** jego zadania w
  jednym żądaniu (zamiast stronicowac wyszukiwanie).
- `GET /api/question/{question_id}` — jedno zadanie: treść, klucz/rozwiązanie,
  strony źródłowe.
- `GET /pdf/{paper_id}` i `GET /source/{paper_id}/{page}` — oryginalny PDF i
  render strony.

CORS jest otwarty (`Access-Control-Allow-Origin: *`), API nie wymaga klucza i
jest tylko do odczytu.

### MCP

Zdalnie (Claude Code i inni klienci HTTP):

```bash
claude mcp add --transport http matura https://matura.lol/mcp
```

Lokalnie, po stdio (Claude Desktop):

```json
{
  "mcpServers": {
    "matura": {"command": "uv", "args": ["run", "search-matugen", "mcp"]}
  }
}
```

Narzędzia: `search_questions`, `get_question`, `get_paper`, `list_facets`.
Wywołują tę samą logikę co endpointy REST, więc wyniki są zawsze spójne.

### Odkrywanie przez agentów

- `/llms.txt` — krótki plik dla LLM-ów wskazujący API i MCP.
- `/agents.md` — instrukcja dla agentów: endpointy, przykłady, mniej żądań.
- `robots.txt` — zezwala agentom na `/api/` i `/mcp`, blokuje `/*?q=`.
- `Link` w nagłówkach `/` wskazuje `llms.txt`, `/api`, `/mcp`, `/agents.md`.

Interfejs dla zwykłych użytkowników nie zawiera odnośników do API — to warstwa
dla deweloperów i agentów.

## DSN

`postgresql://matugen:matugen_dev_pw@127.0.0.1:5433/search_matugen`
(nadpisywany przez `SEARCH_MATUGEN_DSN`).
