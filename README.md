# Carvera PCB Workflow

Převádí KiCad Gerbery a vrtací soubor (Excellon) přes [pcb2gcode](https://github.com/pcb2gcode/pcb2gcode)
na jeden G-code program pro Carveru (Air). Výsledek obsahuje všechny operace ve správném pořadí
(vrtání → izolace → frézované díry → obrys), čísla nástrojů a jejich názvy.

Jádro je knihovna `pcbcam/` bez závislosti na Qt, takže ji může používat GUI (`main.py`),
příkazová řádka i webový server.

## Instalace

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt        # PyQt6 pro GUI
.venv/bin/pip install -r requirements-dev.txt    # pytest
```

Potřebný je `pcb2gcode` v `PATH` (testováno s 3.0.4), případně cesta v proměnné `PCB2GCODE`.

## GUI

```sh
.venv/bin/python main.py
```

1. Na záložce *Gerber Files* vyber Front Copper, Outline a Drill.
2. Seznam *Available Drills* ukazuje průměry děr ze souboru. Odškrtni vrtáky, které nemáš, a přidej ty,
   které máš. pcb2gcode díry zaokrouhlí na dostupné vrtáky. Výběr se ukládá do `gui_settings.json`.
3. *Process* vygeneruje job do `output/`. Na záložce *Results* jsou náhledy SVG a tlačítko *Export G-code…*,
   na záložce *Tool List* je tabulka „číslo nástroje → název“.

## Knihovna `pcbcam`

```python
from pcbcam import generate_job, ToolLibrary, Pcb2GcodeError

result = generate_job(
    "jobs/deska1",                       # adresář jobu (vytvoří se), nic mimo něj se nemaže
    front="deska-F_Cu.gbr", outline="deska-Edge_Cuts.gbr", drill="deska-PTH.drl",
    tools={"isolation": "vbit-0.2", "outline": "endmill-0.8"},  # chybějící role = výchozí z knihovny
    settings={"zsafe": 2},               # přepsání libovolné volby pcb2gcode
    options={"m118_tool_messages": True, "auto_ext_out": False},
    drills_available=[0.8, 1.0],         # None = použít průměry ze souboru
)
result.gcode_path    # jobs/deska1/merged.nc
result.tools         # [ToolInfo(number, name, category, diameter, library_id, operations)]
result.sections      # operace s čísly řádků v merged.nc (pro sledování průběhu)
result.warnings, result.stdout, result.stderr, result.svg_paths, result.config_path
result.to_dict()     # totéž jako JSON (uloží se i do job.json)
```

- `generate_job(job_dir, front=None, outline=None, drill=None, back=None, *, tools=None, settings=None,
  options=None, drills_available=None, library=None, library_path=None, pcb2gcode_bin=None, timeout=600)
  -> JobResult`
- Chyba pcb2gcode vyhodí `Pcb2GcodeError` (`returncode`, `stdout`, `stderr`, `command`).
- Každý job má vlastní konfiguraci `pcb2gcode.cfg`, sdílený config se nemění. Při novém běhu se
  v adresáři jobu smažou jen soubory vygenerované minulým během (`*.ngc`, `*.svg`, `merged.nc`, …).
- `parse_drill_sizes(path) -> {průměr_mm: počet_děr}` čte Excellon.

Příkazová řádka (stejné parametry):

```sh
.venv/bin/python -m pcbcam --job-dir jobs/deska1 --front F_Cu.gbr --outline Edge_Cuts.gbr --drill PTH.drl \
    [--drills 0.8,1] [--tool isolation=vbit-0.2] [--set zsafe=2] [--no-m118] [--auto-ext-out]
```

## Knihovna nástrojů (`tool_library.json`)

```json
{
  "version": 1,
  "tools": [
    {"id": "vbit-0.2", "name": "V-bit 0.2 mm", "type": "vbit", "diameter_mm": 0.2,
     "spindle_rpm": 16000, "feed_mm_min": 600, "depth_mm": -0.1},
    {"id": "endmill-0.8", "name": "End mill 0.8 mm", "type": "endmill", "diameter_mm": 0.8,
     "spindle_rpm": 16000, "feed_mm_min": 150, "stepdown_mm": 150, "depth_mm": -1.7}
  ],
  "defaults": {"isolation": "vbit-0.2", "outline": "endmill-0.8", "milldrill": "endmill-0.8", "drill": "drill-0.8"}
}
```

| pole | význam | pcb2gcode |
|---|---|---|
| `type` | `vbit` / `endmill` / `drill` | |
| `diameter_mm` | průměr (u V-bitu efektivní šířka řezu) | `mill-diameters`, `cutter-diameter`, `milldrill-diameter` |
| `spindle_rpm`, `feed_mm_min` | otáčky, posuv | `mill-speed/feed`, `cut-speed/feed`, `drill-speed/feed` |
| `plunge_mm_min` | volitelné, posuv do hloubky | `mill-vertfeed`, `cut-vertfeed` |
| `stepdown_mm` | volitelné, max. hloubka na průchod (150 = na jeden průchod) | `mill-infeed`, `cut-infeed` |
| `depth_mm` | hloubka řezu (záporná) | `zwork`, `zcut`, `zdrill` |
| `angle_deg` | volitelné, vrcholový úhel V-bitu (jen do hlavičky G-code) | |

Role: `isolation` (vbit nebo endmill), `outline` a `milldrill` (endmill), `drill` (parametry pro všechny
vrtáky, pcb2gcode umí jen jednu sadu). Frézované díry používají posuv a otáčky nástroje pro obrys
(omezení pcb2gcode). Názvy vrtáků ve výstupu se hledají v knihovně podle průměru.

API: `ToolLibrary.load(path=None, create=False)`, `.save()`, `.validate()`, `.add(tool)`,
`.update(id, **zmeny)`, `.remove(id)`, `.get(id)`, `.find(type, diameter)`, `.set_default(role, id)`.
Neplatná data vyhodí `ToolLibraryError`. Názvy nesmí obsahovat `( ) | ;`.

Strojová nastavení (`pcbcam.settings.DEFAULT_SETTINGS`): `zsafe`, `zchange`, `spinup-time`, `mirror-axis`,
`milling-overlap`, `isolation-width`, `zmilldrill`, `min-milldrill-hole-diameter`, … Výchozí hodnoty
odpovídají dřívějšímu `config.cfg`. Ten soubor už se nepoužívá a byl odstraněn. Jeho hodnoty jsou
v `DEFAULT_SETTINGS` a v `tool_library.json`.

## Výstupní G-code

- Na začátku souboru je tabulka nástrojů ve formátu FreeCAD Makera post-processoru
  `(@FC|TOOL|number=1|name=V-bit 0.2 mm|type=VBit|diameter=0.2)`. Carvera Community Controller ≥ 2.3.0
  ji načte a v okně výměny nástroje zobrazí název. Pod ní jsou čitelné řádky `( T1: … )`.
- `M118 Change tool T1: V-bit 0.2 mm, dia 0.2 mm` před každým `M6 T<n>` vypíše zprávu do konzole
  controlleru (firmware 2.1.0c i 2.3.x). Vypnutí: `options={"m118_tool_messages": False}`.
- `auto_ext_out=True` přidá `M331.3`: výstup Ext (relé odsávání na Carvera Air) se zapíná se
  vřetenem. Funguje od Community firmware 2.2.0c
  (ve 2.3.x navíc stav Auto Ext. Out ukazuje status report). Ve 2.1.0c se příkaz ignoruje, proto je výchozí `False`.

## Testy

```sh
.venv/bin/python -m pytest tests
```

`tests/data/` obsahuje malou ručně napsanou testovací desku. Integrační test spouští skutečný pcb2gcode
a přeskočí se, pokud není nainstalovaný.
