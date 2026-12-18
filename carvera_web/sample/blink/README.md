# Ukázková deska „blink“

Deska tlačítka „Vyzkoušet na ukázkové desce“ v kroku 1 hubu (`carvera_web/jobs.py`: `SAMPLE_DIR`,
`SAMPLE_FILES`). Skutečný projekt KiCadu 10 s rozlitou mědí GND, DRC bez chyb, exportovaný přesně
podle Nápovědy hubu.

| Soubor | Obsah |
|---|---|
| `blink.kicad_pro`, `blink.kicad_pcb` | projekt a deska 20 × 15 mm, jednostranná (F.Cu) |
| `blink-F_Cu.gbr`, `blink-Edge_Cuts.gbr` | Gerbery mědi a obrysu (bez X2, přípony KiCadu, Drill marks None) |
| `blink-PTH.drl`, `blink-NPTH.drl` | Excellon, mm, desítkový formát, absolutní počátek, PTH a NPTH zvlášť |
| `build.py` | vygeneruje desku (pcbnew), spustí DRC a export (kicad-cli) |

Deska nemá schéma: je to geometrická ukázka (SMD plošky, THT plošky, oblouk, vyplněný obdélník,
montážní díra, nekovená drážka G85), sítě (`GND`, `VLED`, `N_A`) jsou přiřazené přímo v desce.
Zóna GND na F.Cu přes celou desku: odstup 0,4 mm, od okraje 0,5 mm, tepelné můstky.

Testovací vstup importu `tests/data/import/kicad/blink-*` je jiná, ručně psaná sada (palcové NPTH,
X2, oblouk přes obrys …) a zůstává beze změny.

Přegenerování (KiCad 10, Python KiCadu kvůli `pcbnew`):

```bash
<kicad>/bin/python3 carvera_web/sample/blink/build.py   # KICAD_CLI=… když kicad-cli není v PATH
```

Skript skončí chybou, když DRC najde porušení nebo nepropojené položky.
