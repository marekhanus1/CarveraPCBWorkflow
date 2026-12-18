# UX implementace – průběh

Záznam implementační session. Zdroj návrhů: `UX_NAVRHY.md` (vlastní ho průzkumná session, zde jen čteno).
Stavy: **hotovo** · **rozpracováno** · **čeká** (na uvolnění souborů / rozhodnutí) · **ověřeno** (validace v Chromu).
Sloupec Commit = hash na větvi `feature/web-hub` pro návrat.

| ID | Položka | Stav | Soubory | Commit | Poznámky |
|----|---------|------|---------|--------|----------|
| ER-07 | Deska na výšku (200×280) se vejde jen otočená o 90° | ověřeno (Chrome) | `pcbcam/validate.py`, `pcbcam/job.py`, `tests/test_validate.py`, `tests/test_panel.py` | db901f2 | `check_inputs`: nový kód `board_needs_rotation` (warning), `board_too_large` jen když se nevejde ani otočená. Jednodesková cesta (rot 0) dál chyba, ale s návodem „otoč (rot 90)“. Panel/multi: rot 90/270 projde (`check_layout` hlídá skutečnou stopu). |
| ER-04 | Import přeskočí ne-CAM soubory (.step, projekt KiCadu, PDF, obrázky, BOM …) | hotovo | `pcbcam/importer.py`, `tests/test_importer.py` | db901f2 | `NON_CAM_SUFFIXES` (80 přípon), `non_cam_reason()`, `extract_zip(..., skipped=[])` – ne-CAM se nerozbaluje a nepočítá do limitů (55 MB STEP projde), `classify(..., skipped=)` → `ignored` s `path: None` + `name`. Česká zdůvodnění v `IGNORE_REASONS`. Web napojen v 6807714 (jobs.py/server.py/jobs-board.js). |
| LH-07, N4, N8, ST-N7, JQ-04 (část) | Rozložení: karty nástrojů do 960 px, scroll-margin kroků, názvy souborů v kroku 1, mobilní hlavička, kompaktnější hlavičky hotových kroků | ověřeno (Chrome) | style.css | 3f5b857 | Odeslat na 1280×800 nad ohybem; na mobilu ~840 px pod začátkem detailu – zbývá přesun souhrnu nahoru (markup). |
| HS-01, HS-02, HS-08, HS-06 (API), HS-09 | Historie: období i pro seznam běhů, důvod konce a text alarmu, opotřebení po sekcích nástrojů, vrtáky v dírách, filtr job_id | ověřeno (Chrome) | history.py, stats.js, test_history*.py | f87866b | HS-09 dlaždice dokončena v 1ffb003 |
| FT-03, ER-01, ER-05, ER-06, LH-02, JQ-09, ST-10, N2 | Zpět v prohlížeči, chyby generování inline, neuložené rozmístění blokuje generování, chyby odkazují na krok opravy, české typy nástrojů, text tlačítka upozornění, posun na detail | ověřeno (Chrome) | app.js, layout-editor.js | e59946d | – |
| N1, ER-02, ER-03, ER-04 (web), N5, JQ-12, ER-05 (krok 3) | Skutečné pořadí výměn, nepoužité/prázdné/vynechané soubory v kroku 1, import celé složky projektu, „! změněno“ v kroku 2/4, „! neuloženo“ v kroku 3 | ověřeno (Chrome) | jobs.py, server.py, jobs-board.js, index.html, test_jobs_import_ux.py | 6807714 | Opravena i chyba 500 při dvou prázdných souborech v jednom uploadu. |
| (bez ID) | CSS barvy, zaoblení, stíny a písma přes proměnné (bez vizuální změny) – příprava na Prusa theme | ověřeno (Chrome) | style.css, extra.css, vbit.css | 26b1a9b | Ověřeno porovnáním computed styles (0 rozdílů, světlé i tmavé, 1440/800/375). Zbývají literály v layout-editor.js:92 a pcbcam/preview.py. |
| C1–C7 | Menší písmo a kompaktní alerty (size audit) | ověřeno (Chrome, 11/12 kritérií) | app.js, jobs-board.js, preview.js, index.html, style.css, extra.css, vbit.css | d7c591e | Detail jobu 11 → 6 velikostí, tučné 63 → 21 %, výška 2016 → 1532 px, karta výměny 217 → 97 px, banner 36 px. Nesplněno: #gen-summary 73 px (řešeno V3-01). Chip „na SD“ (JQ-12). |
| N-06 | Hláška o otočení bez CLI syntaxe | ověřeno (Chrome) | pcbcam/validate.py, __main__.py, testy | 880118b | – |
| HS-09, N-02, N-05, N-10, VAL-10, kalkulačka | Dlaždice Poslední běh (odkazy, „4 s“), neznámý job, jednotky v kartách, smazání výchozího nástroje bez confirm, životnost bannerů, kompaktní kalkulačka | hotovo (testy), čeká na validaci | app.js, style.css, vbit.css | 1ffb003 | Kalkulačka 37 → 16 % tučně, 5 velikostí. |
| JQ-04, N-07, N-03, N-04, N-08, HS-06 (UI) | Odeslat pod hlavičkou hotového jobu, text kolíků, jedna chyba u obrázku, jednotný seznam Nepoužito, „! oprav“ v kroku 3, sekce Běhy na stroji | hotovo (testy), čeká na validaci | jobs-board.js, index.html, extra.css, server.py, test_jobs_runs.py | cef1c95 | 390×844: Odeslat 203 px pod začátkem detailu (dřív 853). |
| V3-01, V3-03, V3-04, V3-05 | Krátký řádek odeslání, tlačítka vedle sebe, krátký stav kroku 1, „! oprav“ v kroku 1, lehčí řez písma | hotovo (testy), čeká na validaci | jobs-board.js, extra.css | bf0ea6d | Oboustranná deska: souhrn 196 px na 375 px – cíl ≤110 nesplněn, čeká na návrh. |
| V3-02, V3-06, V3-07, HS-06 (seznam) | Úroveň souhrnu kroku 5, CLI hint, bez duplicitního „na SD“, chip „proběhlo N×“ | hotovo (testy), čeká na validaci | app.js, pcbcam/__main__.py, validate.py, tests/test_panel.py | e8743a9 | – |

## Log

- **2026-12-17:** start. Průzkum má zamčené `carvera_web/static/*`, `jobs.py`, `server.py`, testy jobů a `test_security.py` (kolo R2/R3/P1). Uvolněno `pcbcam/*` a `tests/` → ER-07, ER-04. pcbcam testy: 297 passed.
- **2026-12-17:** baseline commit eff0679 (UX kolo 1 průzkumu + návrhy v design/); ER-07 + ER-04 commit db901f2. Mimo commity: hardware/, docs/ (práce jiných session), ux_screens/.
- **2026-12-17/18:** kolo 2 – 4 subagenti paralelně (app.js / jobs-board+backend / CSS rozložení / Historie), commity 3f5b857, f87866b, e59946d, 6807714; převod CSS na proměnné 26b1a9b. Přerušeno 5h limitem, rozpracované dokončeno po obnovení. Vizuální restyling zmrazen do schválení Prusa theme; výjimka: menší písmo a kompaktní alerty (C1–C7).
- **2026-12-18:** kompaktní písmo a alerty d7c591e (ověřeno 11/12); kolo 3: 880118b, 1ffb003, cef1c95, bf0ea6d, e8743a9 – předáno průzkumu k validaci.
