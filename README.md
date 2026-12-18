# Carvera PCB Workflow

Převádí KiCad Gerbery a vrtací soubor (Excellon) přes [pcb2gcode](https://github.com/pcb2gcode/pcb2gcode)
na jeden G-code program pro Carveru (Air). Výsledek obsahuje všechny operace ve správném pořadí
(vrtání → izolace → frézované díry → obrys), čísla nástrojů a jejich názvy.

Jádro je knihovna `pcbcam/` bez závislosti na Qt, takže ji může používat GUI (`main.py`),
příkazová řádka i webový server.

- `carvera_web/` – webový hub běžící uvnitř Carvera Controller Community 2.3.0 (stav stroje, notifikace,
  PCB/G-code joby s náhledy, více deskami a oboustrannými deskami, knihovna nástrojů, Historie a statistika,
  Kalkulačka V-bitu, Chyby a nápady) – viz [carvera_web/README.md](carvera_web/README.md). Volitelně
  vzdálený přístup přes relay server (samostatný projekt) – uplink agent v hubu otevře **odchozí**
  WebSocket, na notebooku nic nového neposlouchá; výchozí vypnuto
  ([deploy/README.md](deploy/README.md#vzdálený-přístup-přes-relay-uplink)).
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
    options={"m118_tool_messages": True, "auto_ext_out": True},
    drills_available=[0.8, 1.0],         # None = použít průměry ze souboru
    drill_tolerance=0.15,                # výchozí settings.DRILL_TOLERANCE_MM
)
result.gcode_path    # jobs/deska1/merged.nc
result.tools         # [ToolInfo(number, name, category, diameter, library_id, operations)]
result.sections      # operace s čísly řádků v merged.nc (pro sledování průběhu)
result.messages      # [{"level": "warning"|"info", "code", "message"}] – bez duplicit, česky
result.board         # {"reference": "outline", "bbox", "size", "offset"} – počátek a posun desky
result.warnings, result.stdout, result.stderr, result.svg_paths, result.config_path
result.to_dict()     # totéž jako JSON (uloží se i do job.json)
```

- `generate_job(job_dir, front=None, outline=None, drill=None, back=None, *, tools=None, settings=None,
  options=None, drills_available=None, library=None, library_path=None, pcb2gcode_bin=None, timeout=600,
  drill_tolerance=0.15, input_names=None) -> JobResult` (`input_names` = původní názvy souborů
  `{"front": "deska-F_Cu.gbr", …}` pro kontrolu vrstev, výchozí jsou názvy vstupních souborů)
- **Kontrola vstupů** (`pcbcam/validate.py`, `check_inputs`) běží před pcb2gcode. Nálezy mají úroveň
  `error` (blokuje job → `ValidationError` se všemi nálezy v `e.messages`), `warning` nebo `info`:
  - chyby: prázdný / nečitelný Gerber nebo Excellon, obrys bez čar nebo neuzavřený (volné konce),
    špatná vrstva ve špatném poli podle Gerber X2 `%TF.FileFunction` (i KiCad `G04 #@! TF…`), jinak
    podle přípony KiCadu (`-F_Cu`, `-B_Cu`, `-Edge_Cuts`, `-F_Mask`, `-F_Silkscreen`, `.gtl` …) – např.
    B.Cu nebo maska v poli Přední měď, Gerber v poli Vrtání; díry mimo obrys (jiný počátek vrtání /
    „Použít pomocný počátek“, nebo palce × mm – hláška napoví, co v KiCadu přepnout); nesmyslné
    souřadnice (> 2000 mm) nebo průměry děr; deska větší než pracovní prostor Carvera Air (302 × 212 mm,
    `soft_endstop` z `config_ca1.json` Controlleru);
  - varování: díry bez mědi kolem (kromě NPTH), měď přes obrys, velmi malá deska, chybějící obrys,
    Excellon s celočíselnými souřadnicemi bez formátu, soubor jen s PTH dírami (NPTH jsou v KiCadu
    v samostatném `*-NPTH.drl` – nahraj vrtání exportované „PTH a NPTH v jednom souboru“);
  - info: posun počátku, rozměr desky, přichycení děr na vrták.
- **Počátek**: G-code vždy začíná v levém dolním rohu obrysu (X0 Y0; bez obrysu roh mědi a děr).
  pcbcam spočítá posun z obrysu a předá ho pcb2gcode jako `x-offset`/`y-offset` – stejný posun pro
  měď, obrys, vrtání i frézované díry (pcb2gcode sám souřadnice Gerberu nijak neposouvá; `zero-start`
  posouvá podle vlastního okraje, proto je zakázaný). Uživatelské `x-offset`/`y-offset` se přičtou.
- **Kontrola G-code** po sloučení: min X/Y ≥ −(poloměr frézy obrysu + 0,1 mm) – obrys se frézuje vně
  hrany desky, nic jiného nesmí do záporu (bez obrysu je povoleno isolation-width + průměr V-bitu);
  max X/Y ≤ 302 / 212 mm; vrtání uvnitř dráhy obrysu. Jinak `ValidationError` a `merged.nc` se smaže.
- Hlášky pcb2gcode se překládají a slučují (např. `Info: bit 1 (0.9mm) is rounded to 1mm` = „Díry 0.9 mm
  se vrtají vrtákem 1 mm“, kterou hlásí už pcbcam).
- **Více vrtacích souborů**: `drill` může být seznam (KiCad `*-PTH.drl` + `*-NPTH.drl`), soubory se sloučí
  (`excellon.merge_drill_files`, sjednocené jednotky a čísla nástrojů).
- **Panel – více desek v jednom jobu**: `generate_job(job_dir, boards=[{"id", "name", "front", "back", "outline",
  "drills": [...], "placement": {"x", "y", "rot"}}], stock={"w", "h"[, "t"]}, spacing=…)` (`pcbcam/panel.py`).
  Každá deska projde pcb2gcode zvlášť (`<job>/_pcbcam_boards/bN/`), dráhy se posunou / otočí (0/90/180/270°)
  na své místo na polotovaru a sloučí po nástrojích (jedna výměna nástroje na celý panel). `check_layout`
  hlásí překryv desek, desku mimo polotovar nebo pracovní plochu jako chybu (`ValidationError`), malou mezeru
  jako varování; `auto_arrange` desky rozmístí automaticky. Počátek X0 Y0 = levý dolní roh polotovaru.
- **Oboustranná deska** (`double_sided=True`, `pcbcam/double.py`; nutné `back` a `stock`; `flip_axis` `"x"` =
  otočení vlevo↔vpravo, `"y"` = nahoře↔dole): dva programy `<název>_A_top.nc` (díry pro zarovnávací kolíky
  ⌀3 mm frézované šroubovicí skrz polotovar do podložky, hloubka −(tloušťka + 2 mm), vrtání, přední izolace)
  a `<název>_B_bottom.nc` (po otočení desky na kolících: zrcadlená zadní měď a obrys). Po otočení se XY
  nenuluje. Hlášky upozorní na délku břitu frézy pro kolíky. **Na skutečném stroji zatím neověřeno.**
  Výstupy: `result.outputs` (`file`, `side` `top`/`bottom`, `title`, `tools`, `sections`).
- **Import** (`pcbcam/importer.py`): `extract_zip(zip, dest)` (ochrana proti zip-slip a zip bombě),
  `classify(paths)` → role souborů (F.Cu / B.Cu / Edge.Cuts / PTH / NPTH podle přípony KiCadu a Gerber X2)
  a rozdělení do desek, ignorované soubory s důvodem.
- **Náhledy** (`pcbcam/preview.py`): `board_info(files)` (rozměr), `board_svg(files, layers=…, mirror_back=…)`
  (SVG desky z Gerberů a vrtání), `gcode_svg(path, stock=…)` (dráhy G-code po nástrojích), `gcode_stats(path)`
  (odhad času, délka řezu po nástrojích, obálka).
- Chyba pcb2gcode vyhodí `Pcb2GcodeError` (`returncode`, `stdout`, `stderr`, `command`), ostatní chyby
  jobu (`back`, díra mimo toleranci vrtáků, fréza pro díry větší než díra, …) `PcbCamError`,
  neplatná knihovna `ToolLibraryError`, neplatné nastavení `ValueError`.
- Vrtání: díra se vrtá nejbližším vrtákem z `drills_available` jen v toleranci ±`drill_tolerance` mm
  (oběma směry), díry ≥ `min-milldrill-hole-diameter` se frézují, jinak chyba – díra se nikdy
  nezmenší/nezvětší víc, než dovoluje tolerance. Posunutí v toleranci se vypíše jako `info`.
- `settings` přijme jen povolené volby pcb2gcode (`pcbcam.settings.SETTING_VALIDATORS`, např. `zsafe`,
  `zchange`, `spinup-time`, `mirror-axis`, `milling-overlap`, `isolation-width`, `extra-passes`,
  `zmilldrill`, `min-milldrill-hole-diameter`, `bridges`, `x-offset` …) s kontrolou rozsahu (`zero-start`
  je zakázaný, počátek řeší pcbcam). Parametry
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
    [--drill NPTH.drl] [--library tool_library.json] [--drills 0.8,1] [--drill-tolerance 0.15] \
    [--tool isolation=vbit-0.2] [--set zsafe=2] [--no-m118] [--no-auto-ext-out] [-v]
# oboustranná deska / panel
.venv/bin/python -m pcbcam --job-dir jobs/d2 --front F_Cu.gbr --back B_Cu.gbr --outline Edge_Cuts.gbr \
    --drill PTH.drl --double-sided --stock 100,80[,1.6] [--flip-axis x|y]
.venv/bin/python -m pcbcam --job-dir jobs/panel --boards boards.json --stock 150,100
```

`--tool ROLE=ID` a `--set KEY=VALUE` lze opakovat, `--set` přijme jen povolené volby (viz výše).
`--back` bez `--double-sided` skončí chybou. Výstup je JSON
(`gcode`, `tools`, `board`, `messages`, `warnings`), nálezy se navíc vypíší na stderr jako
`warning: …` / `info: …`; při chybě `error: …` na stderr a návratový kód 1.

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
| `wear_limit_m` | volitelné, limit opotřebení – délka řezu v metrech (0, 100000], po které nástroj vyměnit; webový hub ukazuje v Historii opotřebení v % | |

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
- `auto_ext_out=True` (výchozí) přidá `M331.3`: výstup Ext (relé odsávání na Carvera Air) se zapíná a vypíná
  automaticky s frézou. Funguje od Community firmware 2.2.0c
  (ve 2.3.x navíc stav Auto Ext. Out ukazuje status report). Ve 2.1.0c se příkaz ignoruje. Výchozí `True`;
  vypnutí `options={"auto_ext_out": False}`, v CLI `--no-auto-ext-out`.
  Režim je ve firmwaru „lepivý“ (trvá i po konci programu, E-stop a Unlock), proto se na konec programu
  přidá `M332.3`.

## Testy

```sh
.venv/bin/python -m pytest tests -q                           # pcbcam + GUI (322 testů)
carvera_web/.venv/bin/python -m pytest carvera_web/tests -q   # webový hub (689 testů, bez GUI a stroje)
```

`tests/data/` obsahuje malou ručně napsanou testovací desku. Integrační test spouští skutečný pcb2gcode
a přeskočí se, pokud není nainstalovaný. Testy webu, které importují Controller (Kivy), spouštěj s
`KIVY_HOME` mířícím do pomocného adresáře (např. `carvera-sim/kivyhome`), nikdy ne s `~/.kivy`.
