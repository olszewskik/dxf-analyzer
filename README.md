# DXF Analyzer

Narzędzie dla działu dokumentacji technicznej i przygotowania produkcji: analizuje rysunki DXF i PDF od klientów
i zwraca wymiary gabarytowe („po kwadracie”) – największy wymiar w osi X i w osi Y – dla elementów
giętych rozwinięcia blachy, dla pozostałych obrysu elementu, z pominięciem ramki, tabelki, wymiarowania, osi symetrii i innych adnotacji.

## Stack

| Warstwa | Technologia | Dlaczego |
|---|---|---|
| Język | Python 3.12+ | najlepszy ekosystem do DXF i geometrii |
| Odczyt DXF | [ezdxf](https://ezdxf.mozman.at/) | pełna obsługa wersji DXF, bloki (INSERT), tryb `recover` dla uszkodzonych plików |
| Geometria | shapely 2 + numpy | indeks przestrzenny (STRtree), styki, obwiednie |
| PDF | pdfminer.six (MIT) + pypdfium2 (Apache/BSD) | linie, krzywe i teksty z PDF wektorowego; render stron rastrowych |
| OCR | RapidOCR (ONNX) + Pillow + OpenCV | napisy narysowane liniami i PDF-y rastrowe – bez zależności systemowych |
| API | FastAPI + uvicorn | upload pliku, JSON, auto-dokumentacja `/docs` |
| UI | statyczny HTML + JS (SVG) | bez toolchainu Node; podgląd rysunku z zaznaczonymi rzutami |
| Narzędzia | uv, ruff, pytest | zarządzanie zależnościami, lint/format, testy |
| Wdrożenie | Docker | jeden kontener w sieci firmowej |

## Uruchomienie

```bash
uv sync
uv run dxf-analyzer serve          # http://127.0.0.1:8000
uv run dxf-analyzer analyze plik.dxf
uv run dxf-analyzer analyze --csv "rysunki/*" > wymiary.csv   # DXF i PDF; ta sama nazwa = jeden rysunek
uv run pytest
```

Docker (lokalnie):

```bash
docker build -t dxf-analyzer .
docker run -p 8000:8000 dxf-analyzer
```

## Wdrożenie (serwer w sieci firmowej)

`docker compose` uruchamia aplikację (2 procesy uvicorn, użytkownik bez uprawnień roota, system plików
tylko do odczytu, limit 6 GB RAM) i przed nią Caddy na porcie 80 (`deploy/Caddyfile`: limit 500 MB
na żądanie, 15 min na odpowiedź – paczki PDF z OCR liczą się długo). Port aplikacji 8000 nie jest
wystawiony poza sieć Dockera.

Serwer: Ubuntu 26.04 LTS z Dockerem (oficjalne repozytorium), konto usługi `dxf` (grupa `docker`,
bez hasła i `sudo`), kod w `/opt/dxf-analyzer/app`, pobierany z GitHuba kluczem wdrożeniowym tylko
do odczytu.

Pierwsze uruchomienie (jako root):

```bash
sudo -iu dxf git clone git@github.com:olszewskik/dxf-analyzer.git /opt/dxf-analyzer/app
sudo -iu dxf docker compose -f /opt/dxf-analyzer/app/docker-compose.yml up -d --build
```

Aktualizacja do najnowszej wersji z `master`:

```bash
sudo -iu dxf sh -c 'cd app && git pull && docker compose up -d --build'
```

Stan i logi: `sudo -iu dxf sh -c 'cd app && docker compose ps && docker compose logs --tail 50'`.
Aplikacja działa na `http://<adres serwera>/`. HTTPS: w `deploy/Caddyfile` zamiast `:80` nazwa DNS
serwera i certyfikat (opis w komentarzu pliku), w `docker-compose.yml` dodatkowo port 443.

## Jak działa analiza

Można podać DXF, PDF albo oba – pliki o tej samej nazwie (inne rozszerzenie) to jeden rysunek. PDF jest
zamieniany na te same segmenty co DXF, więc klasyfikacja rzutów (ramka, adnotacje, izometria,
rozwinięcie, rzut główny) jest wspólna:

- **PDF wektorowy** (`pdf.py`) – linie i krzywe Béziera (spłaszczone) we współrzędnych arkusza [mm],
  teksty składane ze znaków (także obróconych); bez tekstów – OCR wyrenderowanej strony,
- **PDF rastrowy** (obraz strony) – render, odfiltrowanie cienkich linii otwarciem morfologicznym,
  ścienianie Zhang–Suen do szkieletu 1 px, śledzenie szkieletu do polilinii; napisy przez OCR
  (dwa przebiegi: poziomy i obrócony o 90° dla wymiarów pionowych).

**Wynik z PDF to wyłącznie liczby napisane na rysunku** (`readout.py`) – nic nie jest wyliczane ze skali.
Geometria wskazuje tylko, który napis jest wymiarem gabarytowym rzutu: para liczb przy rzucie, których
stosunek do szerokości i wysokości rzutu na arkuszu jest zgodny (do 3%); przy kilku parach wygrywa
zgodna ze skalą z opisu, a dalej największa. Bez napisu oś zostaje pusta (`null`, w UI „—”),
z ostrzeżeniem. Wymiar zmierzony jest w `views[].measured_width/height` tylko informacyjnie.

Kroki analizy:

1. **Ekstrakcja** (`extract.py`) – encje geometryczne z modelspace (LINE, ARC, CIRCLE, ELLIPSE, (LW)POLYLINE,
   SPLINE), bloki rozwijane rekurencyjnie, łuki/splajny spłaszczane do polilinii. Pomijane: wymiary,
   teksty, kreskowania, linie z typem CENTER/DASHDOT/PHANTOM (osie wystają poza element).
2. **Grubość linii** (`lineweight.py`) – gdy rysunek ma wyraźnie dwie klasy grubości (DXF z grubościami,
   PDF), zostają linie grube (krawędzie widoczne); cienkie wymiary, osie, ramki widoków odpadają.
3. **Grupowanie w rzuty** (`views.py`) – segmenty stykające się tworzą grupę, więc wymiar wynika z obwiedni
   całego konturu, a nie z pojedynczej linii. Wymiar grupy liczony jest **z zamkniętych konturów** –
   linie „wiszące” (odnośniki, rozbite wymiary, osie rysowane linią ciągłą) nie powiększają rzutu,
   a grupy bez zamkniętego konturu są odrzucane jako adnotacje. Rozbite wymiary (odcinek zakończony
   grotem-trójkątem) są usuwane przed grupowaniem, żeby z liniami pomocniczymi nie domykały pól.
   Dalej: wykrycie ramki, dołączenie otworów do konturu, odrzucenie małych grup (symbole spoin,
   chropowatości), połączenie połówek rzutu przerwanego (linia urwania).
4. **OCR** (`ocr.py`) – gdy rysunek nie ma encji tekstowych ani wymiarów (napisy narysowane liniami),
   geometria jest rasteryzowana (kontury znaków wypełniane) i rozpoznawana przez RapidOCR (~4 s na arkusz).
   Odczytane napisy trafiają do wyznaczania skali i rozpoznawania rozwinięć.
5. **Skala** (`scale.py`) – osobno dla każdego rzutu (szczegóły bywają w innej skali):
   wymiary DIMENSION leżące na rzucie (tekst nadpisany albo pomiar × DIMLFAC vs długość w DXF) →
   opis rzutu („A-A 1:1”) → dominująca skala wymiarów rysunku → liczby z OCR przy rzucie równe
   jego szerokości/wysokości × skala → napis „SKALA 1:2” w tabelce → 1:1 z ostrzeżeniem.
   Wynik dopasowywany do skal normowych (PN-EN ISO 5455). OCR gubi kropki i dwukropki
   („1:2.5” → „1:25”), więc niejednoznaczny odczyt rozstrzygają liczby wymiarów z OCR.
   PDF bywa wydrukowany „dopasuj do strony” (skala nienormowa, czasem inna w X i Y) – gdy żaden rzut
   nie potwierdza skali normowej, skala rzutu wynika z pary wartości wymiarów przy nim.
6. **Rozwinięcie** (`blanks.py`) – rzut opisany „Abwicklung / Blank”, „Zuschnitt”, „Cutting”,
   „Rozwinięcie” albo z notatką gięcia („R=… Beta=…”, „Biegelinie”) jest rozwinięciem blachy.
   Dla elementu giętego (DXF) pierwszeństwo ma blok **`Zusch`** (rysunki SCO / Liebherr): jeśli istnieje,
   to on jest rozwinięciem, a jego wymiar to wymiar w bloku (rysowany 1:1). Element jest gięty, gdy blok
   zawiera notatkę gięcia albo rozwinięcie rozpoznano po opisach – w rysunkach płaskich blok `Zusch`
   bez notatki to zwykły rzut elementu.
7. **Wynik** (`main_view_size`, wymiary rzeczywiste) – dla elementu giętego **rozwinięcie** (`is_blank: true`),
   w pozostałych przypadkach rzut główny elementu (zwymiarowany, o największym polu). Dodatkowo
   obrys gotowego elementu (`element_size`) i maksimum X/Y po rzutach elementu (`max_view_size`).
   Adnotacje, ramka, izometrie są tylko zliczane (`ignored`).

## Ocena pewności (`confidence.py`)

`confidence` (0–1) to **heurystyka**, nie skalibrowane prawdopodobieństwo – na 17 rysunkach nie da się
jej rzetelnie skalibrować. Punkt wyjścia zależy od źródła skali (wymiary DXF 0,85 … przyjęte 1:1 0,35);
X i Y równe wartościom wymiarów na rysunku podnoszą ocenę (oba: błąd ×0,2, jeden: ×0,55), brak
potwierdzenia ją obniża (×0,8); dalej kary za ostrzeżenia (rzut przerwany ×0,3, skala dopasowana
z wymiarów ×0,75, raster ×0,95…). `confidence_reasons` wyjaśnia ocenę. Dla pary DXF + PDF: zgodne
(±1%) → `1 − (1−p_dxf)(1−p_pdf)`, rozbieżne → połowa lepszej oceny.
Dla PDF ocena dotyczy odczytu: obie osie odczytane 0,85, jedna 0,3, żadna 0; podnosi ją zgodność
proporcji z kształtem rzutu i ze skalą z opisu, obniża niska pewność znaków OCR.

## API

- `POST /api/analyze-drawings` – pliki DXF/PDF (`files`, max 200), parowane po nazwie; dla rysunku:
  `dxf`, `pdf` (pełne wyniki), `agreement`, `confidence`, `result` (źródło, wymiar, rozwinięcie)
  – wynikiem (`result`) jest zawsze DXF, także gdy PDF daje inny wymiar (`agreement: false`);
  PDF tylko gdy DXF brak albo nie dał wymiaru
- `POST /api/analyze` – jeden plik (`file`), `POST /api/analyze-batch` – wiele plików bez parowania
- parametr `geometry=false` – bez geometrii do podglądu

UI: wybór plików DXF/PDF lub przeciągnięcie na stronę; wiersz na rysunek (wynik, pewność, wymiar
z DXF i z PDF, zgodność), podgląd z przełączaniem DXF/PDF i wyborem rzutu, eksport CSV.

## Struktura

```
src/dxf_analyzer/
  extract.py    wczytanie DXF -> segmenty
  pdf.py        wczytanie PDF (wektor / raster) -> segmenty + napisy
  lineweight.py kontur po grubości linii
  readout.py    wymiar gabarytowy przepisany z napisów (PDF)
  confidence.py ocena pewności, porównanie DXF/PDF
  pairs.py      parowanie plików po nazwie
  views.py      grupowanie segmentów w rzuty, ramka, adnotacje, rozbite wymiary
  ocr.py        OCR napisów narysowanych liniami
  scale.py      skala rzutów
  blanks.py     rozpoznawanie rozwinięć
  analysis.py   orkiestracja
  models.py     struktury wyników
  api.py        FastAPI
  static/       interfejs webowy
tests/          testy na syntetycznych rysunkach
samples/        przykładowe pliki DXF
```

## Testy na rysunkach klientów

`tests/test_real_samples.py` sprawdza wyniki na plikach z `samples/` (wartości z tabelek „x(mm)= y(mm)=”
lub z wymiarów). Katalog `samples/` jest w `.gitignore` – to dane klientów; testy są pomijane, gdy plików brak.

## Znane ograniczenia / dalsze kroki

- **Napisy rozbite na linie** (pliki TD…, eksport CATIA) są czytane przez OCR – skala z tabelki ma
  ostrzeżenie „zweryfikuj”; wymiary pisane pionowo OCR rozbija na pojedyncze cyfry.
- **Rzut przerwany** (linia urwania): połówki są łączone, ale wynik to długość z rysunku, nie
  rzeczywista (np. TD345: 609,7 zamiast 15441,8 z wymiaru) – zawsze z ostrzeżeniem.
- **Rozwinięcie bez opisu** (brak napisu ani notatki gięcia) nie zostanie rozpoznane – wynikiem
  będzie wtedy obrys elementu.
- `max_view_size` może obejmować nierozpoznany widok 3D – miarodajny jest `main_view_size`.
- **Widoki poglądowe** inne niż typowa izometria (dowolnie obrócony model 3D) bywają liczone jako rzuty.
- **Rzut w ramce-prostokącie** (np. przekrój w obramowaniu) dostaje wymiar ramki.
- **Znaczniki narożników** (kółko z krzyżykiem, styl CATIA) mogą powiększyć wymiar o ~0,5 mm.
- **PDF**: analizowana jest pierwsza strona; raster ma dokładność ok. ±0,3 mm na arkuszu (×skala);
  OCR nie czyta napisów ukośnych (np. średnica „Ø31,8” w TD340 – X pusty). Brak wymiaru
  gabarytowego na rysunku (rzut przerwany TD345, wymiarowanie łańcuchowe) = puste pole.
  PDF Liebherr 58380: rozwinięcie nierozpoznane (OCR nie odczytał notatki gięcia), choć wymiary
  733,2 × 447 są odczytane poprawnie.
- **DWG** nie jest obsługiwany – potrzebny eksport do DXF (ew. ODA File Converter).
- Rzuty stykające się z ramką lub ze sobą zleją się w jedną grupę.
- Analizowany jest tylko modelspace (bez paperspace/layoutów).
- Wydajność: duże pliki (12 MB, tysiące polilinii) ok. 5 s.
