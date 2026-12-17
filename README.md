# Carvera PCB Workflow

Převádí KiCad Gerbery a vrtací soubor (Excellon) přes [pcb2gcode](https://github.com/pcb2gcode/pcb2gcode)
na jeden G-code program pro Carveru (Air). Výsledek obsahuje všechny operace ve správném pořadí
(vrtání → izolace → frézované díry → obrys), čísla nástrojů a jejich názvy.

Jádro je knihovna `pcbcam/` bez závislosti na Qt, takže ji může používat GUI (`main.py`),
příkazová řádka i webový server.

- `carvera_web/` – webový hub běžící uvnitř Carvera Controller Community 2.3.0 (stav stroje, notifikace,
  PCB/G-code joby, knihovna nástrojů, bugreporty) – viz [carvera_web/README.md](carvera_web/README.md).
- `deploy/` – systemd `--user` jednotka, autostart a bezpečné start/stop/restart skripty – viz
  [deploy/README.md](deploy/README.md).

Podporovaná je jen **jednostranná deska** (měď F.Cu): `back` / `--back` se odmítne chybou (pcb2gcode
by zadní stranu frézoval až po obrysu, bez otočení a ustavení desky).

## Instalace

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt        # PyQt6 pro GUI
.venv/bin/pip install -r requirements-dev.txt    # pytest
```

Potřebný je `pcb2gcode` v `PATH` (testováno s 3.0.4), případně cesta v proměnné `PCB2GCODE`.

## Instalace na notebook u Carvery

Kompletní postup pro notebook připojený ke stroji (MX Linux / Debian 13, i bez systemd):
[`deploy/INSTALL.md`](deploy/INSTALL.md). Kontrola prostředí: `deploy/install.sh --check`,
instalace venvů a konfigurace: `deploy/install.sh` (nic nespouští, `sudo` nepoužívá),
automatický start po přihlášení: `deploy/install.sh --autostart`.

## GUI

```sh
.venv/bin/python main.py
```

1. Na záložce *Gerber Files* vyber Front Copper, Outline a Drill.
2. Seznam *Available Drills* ukazuje průměry děr ze souboru. Odškrtni vrtáky, které nemáš, a přidej ty,
   které máš. Díra se vrtá nejbližším dostupným vrtákem jen v toleranci ±0,15 mm; díry od
   `min-milldrill-hole-diameter` (1,7 mm) se frézují, jinak generování skončí chybou (díra se nikdy
   nezmenší). Výběr se ukládá do `gui_settings.json`.
3. *Process* znovu načte `tool_library.json` a vygeneruje job do `output/`. Na záložce *Results* jsou
   náhledy SVG a tlačítko *Export G-code…* (exportuje jen poslední úspěšný job), na záložce *Tool List*
   je tabulka „číslo nástroje → název“. Zavření okna během generování počká na ukončení pcb2gcode.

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
    drill_tolerance=0.15,                # výchozí settings.DRILL_TOLERANCE_MM
)
result.gcode_path    # jobs/deska1/merged.nc
result.tools         # [ToolInfo(number, name, category, diameter, library_id, operations)]
result.sections      # operace s čísly řádků v merged.nc (pro sledování průběhu)
result.warnings, result.stdout, result.stderr, result.svg_paths, result.config_path
result.to_dict()     # totéž jako JSON (uloží se i do job.json)
```

- `generate_job(job_dir, front=None, outline=None, drill=None, back=None, *, tools=None, settings=None,
  options=None, drills_available=None, library=None, library_path=None, pcb2gcode_bin=None, timeout=600,
  drill_tolerance=0.15) -> JobResult`
- Chyba pcb2gcode vyhodí `Pcb2GcodeError` (`returncode`, `stdout`, `stderr`, `command`), ostatní chyby
  jobu (`back`, díra mimo toleranci vrtáků, fréza pro díry větší než díra, …) `PcbCamError`,
  neplatná knihovna `ToolLibraryError`, neplatné nastavení `ValueError`.
- Vrtání: díra se vrtá nejbližším vrtákem z `drills_available` jen v toleranci ±`drill_tolerance` mm
  (oběma směry), díry ≥ `min-milldrill-hole-diameter` se frézují, jinak chyba – díra se nikdy
  nezmenší/nezvětší víc, než dovoluje tolerance. Posunutí v toleranci se vypíše do `warnings`.
- `settings` přijme jen povolené volby pcb2gcode (`pcbcam.settings.SETTING_VALIDATORS`, např. `zsafe`,
  `zchange`, `spinup-time`, `mirror-axis`, `milling-overlap`, `isolation-width`, `extra-passes`,
  `zmilldrill`, `min-milldrill-hole-diameter`, `bridges`, `x-offset` …) s kontrolou rozsahu. Parametry
  nástrojů (`mill-feed`, `zwork`, `cutter-diameter` …) se berou jen z knihovny, volby jako `metric`,
  `nog64`, `nog81` jsou pevné a `preamble`, `postamble`, `nom6`, `al-*` apod. jsou zakázané.
- Varování (`warnings`) mimo jiné při otáčkách nad 13000 ot/min (maximální otáčky Carvera Air,
  `spindle.max_rpm` – výchozí hodnota v `config_ca1.json` Carvera Controller Community; vyšší `S` firmware
  tiše omezí). Výchozí nástroje proto mají 13000 ot/min (původní projekt nastavoval 16000).
- Každý job má vlastní konfiguraci `pcb2gcode.cfg`, sdílený config se nemění. Při novém běhu se
  v adresáři jobu smažou jen soubory vygenerované minulým během (`*.ngc`, `*.svg`, `merged.nc`, …),
  výstupy se zapisují atomicky v UTF-8.
- `parse_drill_sizes(path) -> {průměr_mm: počet_děr}` čte Excellon.

Příkazová řádka (stejné parametry):

```sh
.venv/bin/python -m pcbcam --job-dir jobs/deska1 --front F_Cu.gbr --outline Edge_Cuts.gbr --drill PTH.drl \
    [--library tool_library.json] [--drills 0.8,1] [--drill-tolerance 0.15] [--tool isolation=vbit-0.2] \
    [--set zsafe=2] [--no-m118] [--auto-ext-out] [-v]
```

`--tool ROLE=ID` a `--set KEY=VALUE` lze opakovat, `--set` přijme jen povolené volby (viz výše).
`--back` existuje, ale skončí chybou (oboustranné desky nejsou podporované). Výstup je JSON
(`gcode`, `tools`, `warnings`), při chybě `error: …` na stderr a návratový kód 1.

## Knihovna nástrojů (`tool_library.json`)

```json
{
  "version": 1,
  "tools": [
    {"id": "vbit-0.2", "number": 1, "name": "V-bit 0.2 mm", "type": "vbit", "diameter_mm": 0.2,
     "spindle_rpm": 13000, "feed_mm_min": 600, "depth_mm": -0.1},
    {"id": "endmill-0.8", "number": 2, "name": "End mill 0.8 mm", "type": "endmill", "diameter_mm": 0.8,
     "spindle_rpm": 13000, "feed_mm_min": 150, "stepdown_mm": 150, "depth_mm": -1.7},
    {"id": "drill-0.8", "number": 3, "name": "Drill 0.8 mm", "type": "drill", "diameter_mm": 0.8,
     "spindle_rpm": 13000, "feed_mm_min": 100, "depth_mm": -2}
  ],
  "defaults": {"isolation": "vbit-0.2", "outline": "endmill-0.8", "milldrill": "endmill-0.8", "drill": "drill-0.8"}
}
```

| pole | význam | pcb2gcode |
|---|---|---|
| `id` | jednoznačný klíč `[a-z0-9._-]`, max. 40 znaků; joby a role odkazují na nástroj přes `id` | |
| `number` | číslo nástroje T1–T99, v knihovně unikátní a **trvalé** – použije se v `M6 T<n>`, hlavičce i `M118` | |
| `name` | název (max. 60 znaků, bez `( ) \| ;`) | |
| `type` | `vbit` / `endmill` / `drill` | |
| `diameter_mm` | průměr (0, 10] (u V-bitu efektivní šířka řezu) | `mill-diameters`, `cutter-diameter`, `milldrill-diameter` |
| `spindle_rpm`, `feed_mm_min` | otáčky (0, 20000], posuv (0, 5000] | `mill-speed/feed`, `cut-speed/feed`, `drill-speed/feed` |
| `plunge_mm_min` | volitelné, posuv do hloubky (0, 5000] | `mill-vertfeed`, `cut-vertfeed` |
| `stepdown_mm` | volitelné, max. hloubka na průchod (150 = na jeden průchod) | `mill-infeed`, `cut-infeed` |
| `depth_mm` | hloubka řezu [-5, 0) | `zwork`, `zcut`, `zdrill` |
| `angle_deg` | volitelné, vrcholový úhel V-bitu (jen do hlavičky G-code) | |
| `notes` | volitelná poznámka | |

Číslo `number` musí trvale znamenat stejný fyzický nástroj: firmware přeskočí výměnu i změření délky,
když je `T<n>` už v kleštině (aktivní nástroj přežije mezi úlohami). Nástroje bez čísla (starší soubory)
dostanou při načtení nejnižší volné číslo a soubor se uloží; výchozí knihovna má vbit-0.2 = T1,
endmill-0.8 = T2, drill-0.8 = T3, drill-1.0 = T4. Vrták, který v knihovně není, dostane volné číslo
odshora (T99, T98, …) a varování.

Role: `isolation` (vbit nebo endmill), `outline` a `milldrill` (endmill), `drill` (parametry pro všechny
vrtáky, pcb2gcode umí jen jednu sadu). Frézované díry používají posuv a otáčky nástroje pro obrys
(omezení pcb2gcode). Vrtáky ve výstupu se hledají v knihovně podle průměru (tolerance 0,01 mm).

API: `ToolLibrary.load(path=None, create=False)`, `.save()`, `.validate()`, `.add(tool)`,
`.update(id, **zmeny)`, `.remove(id)`, `.get(id)`, `.find(type, diameter, tol=0.01)`, `.set_default(role, id)`.
Neplatná data vyhodí `ToolLibraryError`. Názvy nesmí obsahovat `( ) | ;`.

Strojová nastavení (`pcbcam.settings.DEFAULT_SETTINGS`): `zsafe`, `zchange`, `spinup-time`, `mirror-axis`,
`milling-overlap`, `isolation-width`, `zmilldrill`, `min-milldrill-hole-diameter`, … Výchozí hodnoty
odpovídají dřívějšímu `config.cfg`. Ten soubor už se nepoužívá a byl odstraněn. Jeho hodnoty jsou
v `DEFAULT_SETTINGS` a v `tool_library.json`.

## Výstupní G-code

- Na začátku souboru je tabulka nástrojů ve formátu FreeCAD Makera post-processoru
  `(@FC|TOOL|number=1|name=V-bit 0.2 mm|type=VBit|diameter=0.2)`. Carvera Community Controller ≥ 2.3.0
  ji načte a v okně výměny nástroje zobrazí název. Pod ní jsou čitelné řádky `( T1: … )`.
- Před každou výměnou nástroje je `M5` a zdvih do `zchange`, teprve pak `M6 T<n>`.
- `M118 Change tool T1: V-bit 0.2 mm, dia 0.2 mm` před každým `M6 T<n>` vypíše zprávu do konzole
  controlleru (firmware 2.1.0c i 2.3.x). Vypnutí: `options={"m118_tool_messages": False}`.
- `auto_ext_out=True` přidá `M331.3`: výstup Ext (relé odsávání na Carvera Air) se zapíná a vypíná
  automaticky s frézou. Funguje od Community firmware 2.2.0c
  (ve 2.3.x navíc stav Auto Ext. Out ukazuje status report). Ve 2.1.0c se příkaz ignoruje, proto je výchozí `False`.
  Režim je ve firmwaru „lepivý“ (trvá i po konci programu, E-stop a Unlock), proto se na konec programu
  přidá `M332.3`.

## Testy

```sh
.venv/bin/python -m pytest tests -q                           # pcbcam + GUI (164 testů)
carvera_web/.venv/bin/python -m pytest carvera_web/tests -q   # webový hub (306 testů, bez GUI a stroje)
```

`tests/data/` obsahuje malou ručně napsanou testovací desku. Integrační test spouští skutečný pcb2gcode
a přeskočí se, pokud není nainstalovaný. Testy webu, které importují Controller (Kivy), spouštěj s
`KIVY_HOME` mířícím do pomocného adresáře (např. `carvera-sim/kivyhome`), nikdy ne s `~/.kivy`.
