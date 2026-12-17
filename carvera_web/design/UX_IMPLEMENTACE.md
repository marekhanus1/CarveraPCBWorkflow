# UX implementace – průběh

Záznam implementační session. Zdroj návrhů: `UX_NAVRHY.md` (vlastní ho průzkumná session, zde jen čteno).
Stavy: **hotovo** · **rozpracováno** · **čeká** (na uvolnění souborů / rozhodnutí) · **ověřeno** (validace v Chromu).
Sloupec Commit = hash na větvi `feature/web-hub` pro návrat.

| ID | Položka | Stav | Soubory | Commit | Poznámky |
|----|---------|------|---------|--------|----------|
| ER-07 | Deska na výšku (200×280) se vejde jen otočená o 90° | hotovo (testy) | `pcbcam/validate.py`, `pcbcam/job.py`, `tests/test_validate.py`, `tests/test_panel.py` | – | `check_inputs`: nový kód `board_needs_rotation` (warning), `board_too_large` jen když se nevejde ani otočená. Jednodesková cesta (rot 0) dál chyba, ale s návodem „otoč (rot 90)“. Panel/multi: rot 90/270 projde (`check_layout` hlídá skutečnou stopu). |
| ER-04 | Import přeskočí ne-CAM soubory (.step, projekt KiCadu, PDF, obrázky, BOM …) | hotovo (pcbcam) / čeká (web) | `pcbcam/importer.py`, `tests/test_importer.py` | – | `NON_CAM_SUFFIXES` (80 přípon), `non_cam_reason()`, `extract_zip(..., skipped=[])` – ne-CAM se nerozbaluje a nepočítá do limitů (55 MB STEP projde), `classify(..., skipped=)` → `ignored` s `path: None` + `name`. Česká zdůvodnění v `IGNORE_REASONS`. **Zbývá web:** `carvera_web/jobs.py` `prepare_import` předat `skipped` a zobrazit položky s `path None`; klientský filtr v `static/` zrcadlit `NON_CAM_SUFFIXES` (+ přípony `-bak`, `~`, soubory `fp-info-cache`, `fp-lib-table`, `sym-lib-table`, `design-block-lib-table`). Soubory zamčené do předávky průzkumu. |

## Log

- **2026-12-17:** start. Průzkum má zamčené `carvera_web/static/*`, `jobs.py`, `server.py`, testy jobů a `test_security.py` (kolo R2/R3/P1). Uvolněno `pcbcam/*` a `tests/` → ER-07, ER-04. pcbcam testy: 297 passed.
