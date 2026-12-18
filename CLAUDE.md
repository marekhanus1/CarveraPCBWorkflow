# CarveraPCBWorkflow – pokyny pro Claude Code

Notebook je **trvale připojený USB kabelem ke skutečné Makera Carvera AIR** (`/dev/ttyUSB*`).
Na tomto stroji se přidávají featury a opravují bugy webového hubu. Podrobnosti: `README.md`,
`carvera_web/README.md`, `deploy/README.md`, `/home/marek/Documents/CarveraPCB/carvera-sim/README.md`.
Vývoj může probíhat i na jiném stroji bez připojené Carvery – platí na něm stejná pravidla.
Instalace na notebook u Carvery: `deploy/INSTALL.md`.

## Co projekt je

- `pcbcam/` – jádro bez Qt: KiCad Gerber + Excellon → `pcb2gcode` → **jeden** G-code (`merged.nc`)
  pro Carveru (vrtání → izolace → frézované díry → obrys); u oboustranné desky dva programy. Knihovna nástrojů `tool_library.json`
  (`pcbcam.ToolLibrary`), hlavička `(@FC|TOOL|number=…|name=…)` (Controller ≥ 2.3.0 ukáže název
  nástroje), `M118` zpráva před každým `M6`, `M331.3` (Auto Ext. Out = odsávání s frézou, výchozí zapnuto, `auto_ext_out: False` vypne; na konci
  `M332.3`). Nástroje mají trvalé číslo `number` (T1–T99, unikátní) = číslo T v G-code, volitelně
  `wear_limit_m` (limit opotřebení pro Historii); `back` (B.Cu) jen s `double_sided=True` (jinak chyba);
  díry se přichytí na vrták jen v toleranci ±0,15 mm, jinak frézování nebo chyba. Více vrtacích souborů
  (PTH + NPTH) se sloučí (`excellon.merge_drill_files`).
  **Kontrola vstupů** `validate.py` (`check_inputs`: špatná vrstva podle X2 / přípony KiCadu, prázdné/nečitelné
  soubory, neuzavřený obrys, vrtání mimo obrys = jiný počátek / palce×mm, deska > 302×212 mm …) → nálezy
  `{level: error|warning|info, code, message}` bez duplicit; `error` = `ValidationError` (job se nevytvoří).
  **Počátek**: X0 Y0 = levý dolní roh obrysu – stejný `x-offset`/`y-offset` pro všechny vrstvy (`zero-start`
  zakázaný); po sloučení `check_gcode_bounds` (min ≥ −(poloměr frézy obrysu + 0,1), max ≤ 302/212 mm).
  **Panel** `panel.py`: více desek v jednom jobu (`generate_job(boards=[{…, placement: {x, y, rot}}], stock=…)`,
  rotace 0/90/180/270, sloučení po nástrojích; desky se stejnými vstupními soubory = kopie jednoho návrhu → pcb2gcode běží jen jednou, `check_layout` = překryv / mimo polotovar / mimo pracovní
  plochu → chyba, `auto_arrange`). **Oboustranná deska** `double.py` (`double_sided=True`, nutný `stock`,
  `flip_axis` x|y): `<název>_A_top.nc` (zarovnávací kolíky ⌀3 mm frézované šroubovicí do hloubky −(tloušťka+2),
  vrtání, přední izolace) a `<název>_B_bottom.nc` (zrcadlená zadní měď + obrys) – **na skutečném stroji zatím
  neověřeno**. Výstupy jobu = `JobResult.outputs`; jednotlivé desky pcb2gcode zpracuje v `<job>/_pcbcam_boards/bN/`.
  Moduly: `job.py` (`generate_job`), `gcode.py` (merge/patch), `settings.py` (`DEFAULT_SETTINGS`,
  pcb2gcode config), `tool_library.py`, `excellon.py`, `gerber.py` (čtení Gerberu pro kontroly),
  `validate.py`, `importer.py` (ZIP/složka → role souborů a desky: `extract_zip`, `classify`),
  `preview.py` (`board_info`, SVG náhled desky `board_svg`, náhled G-code `gcode_svg`, `gcode_stats` = odhad času),
  `panel.py`, `double.py`, `__main__.py` (CLI). Testovací vstupy: `tests/data/` (deska), `validate/`, `import/kicad/`
  (KiCad export oboustranné desky), `panel/`, `double/`.
- `main.py` – desktopové PyQt6 GUI nad `pcbcam` (sdílí `tool_library.json`).
- `carvera_web/` – **webový HUB** běžící *uvnitř procesu* Carvera Controller Community **2.3.0**
  (`launcher.py` spustí Controller + aiohttp server ve vlákně). Sledování stavu (jen čtení),
  notifikace, joby (PCB přes `pcbcam` / obecný G-code; nahrání souborů / ZIP / složky, více desek, rozmístění,
  oboustranná deska, náhledy SVG, výstupy po stranách, „Opakovat“ = klon jobu), knihovna nástrojů, nástěnka
  „Chyby a nápady“ (`feedback.py`, chyby automaticky s diagnostickým bugreportem), Historie a statistika
  (`history.py`: běhy stroje z událostí hubu → `history.jsonl`, opotřebení nástrojů, `/api/stats` záměrně bez rozpadu podle uživatelů; SSE `history_run_ended`),
  Kalkulačka V-bitu (jen frontend). Identita uživatele `{name, email}` (týmy zrušené, starší data s `team`
  se načtou bez něj): lokálně jen jméno z hlavičky `X-CW-User` (bez přihlášení, `email` `null`), přes relay
  jméno + e-mail z firemního loginu relay (`X-CW-User` se pak ignoruje) → `created_by`/`uploaded_by` u jobů,
  `operator`/`last_upload` ve stavu, nástěnka, historie.
  **Vzdálený přístup přes relay** (samostatný projekt, není v tomto repu): `uplink.py` = uplink agent, notebook
  sám otevře **odchozí** WebSocket na relay a její požadavky přehrává na loopbacku přes `security_middleware`
  (hlavičky `X-CW-Relay` = tajemství procesu, `X-CW-Relay-User`). Výchozí vypnuto (`CARVERA_WEB_UPLINK=0`),
  přes relay jen `/`, `/static/*`, `/favicon.ico` a `/api/*` kromě `/api/fake/*`, tělo ≤ 95 MiB (větší soubory
  dělené nahrávání `uploads.py`, `/api/uploads` + `upload_ref`). Stav uplinku `/api/health`, `/api/info.uplink`.
  Jediná akce se strojem = nahrání souboru na SD (`/sd/gcodes`) přes Controller.
  Soubory: `adapter.py`, `core.py`, `server.py`, `security.py`, `jobs.py`, `uploads.py`, `uplink.py`, `bugreport.py`,
  `feedback.py`, `history.py`, `logsetup.py`, `fake_adapter.py`, `fake_server.py`, `static/` (vanilla JS, bez build
  kroku; `app.js` + moduly `upload.js`, `jobs-board.js`, `preview.js`, `layout-editor.js`, `stats.js`, `vbit.js`).
  Cache náhledů je v `<job>/.preview/` (není v ZIPu ani v klonu).
- `deploy/` – systemd `--user` jednotka / XDG autostart, bezpečné `start/stop/restart` skripty.
- `hardware/ext_relay/` – KiCad projekt relé pro výstup Ext Out (odsávání); KiCad úkoly → skilly z globálního CLAUDE.md.

## Architektonická pravidla (neporušovat)

- **Controller drží jediné USB spojení.** Web se ke stroji nikdy nepřipojuje sám.
- Web **nikdy neposílá příkazy na stroj** kromě `uploadLocalFile` + `select_file` (`adapter.upload_to_sd()`).
- **Žádné ovládání stroje do webu**: výměna nástroje, alarm/Unlock, pauza/stop, odsávání (Ext Out),
  work origin, probe, start úlohy – to je rozhodnutí uživatele, vše zůstává v Controlleru. Web jen
  informuje (např. karta „Je potřeba vyměnit tool T2 … proveď v Controlleru“).
- **Všechny interní názvy Controlleru jen v `carvera_web/adapter.py`** (CNC.vars, `uploadLocalFile`,
  `file_popup.machine_dir`, serial listeners …). `core.py` a zbytek na Controlleru nezávisí.
- Controller je pinnutý: `carvera-controller-community==2.3.0` (`carvera_web/requirements.txt`,
  `EXPECTED_CONTROLLER_VERSION`). Při upgradu přezkoušet adapter proti simulátoru a přenahrát `sim_*.jsonl`.
- Každý nový endpoint musí projít `security.security_middleware` (Host, Origin/`Sec-Fetch-Site`,
  `X-CSRF-Token`, Content-Type). Multipart handlery označit `@body_kind("multipart")`, výchozí je JSON.
  Přidat test do `carvera_web/tests/test_security.py`. Relay nesmí přidat žádnou schopnost: jen přenáší
  požadavky na existující endpointy; `/api/fake/*` přes relay nikdy. Token uplinku se nikdy neloguje
  ani nevrací v API.
- Kivy objekty jen z Kivy vlákna (`Clock.schedule_once`); pcb2gcode běží v pracovním vlákně.
- Licence: Carvera Controller Community je **GPL-2.0** (web se do něj importuje jako modul) – brát v úvahu
  při šíření; simulátor f355 je GPL-3.0.

## Bezpečnost stroje (tvrdá pravidla)

- **Nikdy neotevírat `/dev/ttyUSB*`** (žádný pyserial, screen, minicom, `cat`). Kontrola procesu:
  `ls -l /proc/<pid>/fd | grep ttyUSB` musí být prázdné.
- `carvera_web.launcher` ani `python -m carveracontroller` **nespouštět s běžnou konfigurací** (`~/.kivy`):
  Controller se sám připojí k poslednímu spojení = ke skutečné Carveře. Pro testy vždy
  `KIVY_HOME=/home/marek/Documents/CarveraPCB/carvera-sim/kivyhome` (auto-reconnect vypnutý),
  jiný port (8766), vlastní `--jobs/--log-dir/--bugreports/--feedback/--history/--pid-file`. Na `~/.kivy` nesahat.
- **Nerestartovat produkční web, když stroj pracuje.** Jen přes `deploy/carvera-web-restart.sh`
  (odmítne při úloze, stavu Tool, přenosu, generování). **`--force` nikdy bez výslovného souhlasu uživatele.**
  Pozor: `restart.sh`/`start.sh` launcher spustí, i když neběží → Controller se připojí ke stroji.
  Spouštět jen na pokyn uživatele; `--dry-run` jen zkontroluje a vypíše.
- Na stroj nic neposílat (ani upload přes produkční web) bez výslovného souhlasu uživatele.
- **Uplink na produkci** (`CARVERA_WEB_UPLINK=1` v `deploy/carvera-web.conf`) zapínat / vypínat jen na pokyn
  uživatele; projeví se až po restartu (pravidla výše). Testy uplinku jen proti lokální relay / fake relay,
  nikdy s produkčním tokenem.

## Příkazy (spouštět z kořene repozitáře)

```bash
# venvy: .venv = pcbcam + GUI (PyQt6, pytest); carvera_web/.venv = web (Controller 2.3.0, aiohttp, pytest)
.venv/bin/python -m pytest tests -q                         # pcbcam + GUI (330 testů)
KIVY_HOME=/home/marek/Documents/CarveraPCB/carvera-sim/kivyhome \
  carvera_web/.venv/bin/python -m pytest carvera_web/tests -q # web (709 testů, bez GUI a stroje)
.venv/bin/python -m pcbcam --help                           # CLI: --job-dir --front [--back] --outline --drill (opakovat) [--double-sided --stock W,H[,T] --flip-axis x|y] [--boards JSON] [--library F] [--tool ROLE=ID] [--set K=V] [--drills 0.8,1] [--drill-tolerance MM] [--no-m118] [--no-auto-ext-out] [-v]
.venv/bin/python main.py                                    # PyQt GUI
```

`pcb2gcode` je v `/usr/local/bin` (PCB testy se bez něj přeskočí). Testovací deska: `tests/data/`.

**Fake režim** (bez Controlleru i stroje, bezpečný; „Fake scénáře“ na záložce Stav nebo `POST /api/fake/scenario`):

```bash
S=/tmp/cw-fake; mkdir -p $S/jobs $S/logs $S/br $S/fb $S/hist; cp tool_library.json $S/
carvera_web/.venv/bin/python -m carvera_web.fake_server --port 8799 --speed 4 --tool-wait 8 \
  --jobs $S/jobs --library $S/tool_library.json --log-dir $S/logs --bugreports $S/br --feedback $S/fb \
  --history $S/hist
```

Bez `--jobs/--library/--history/...` sahá fake server na produkční `carvera_web/jobs/`, `tool_library.json`
a `carvera_web/history/` (fake běhy by se objevily v produkční historii).
Port 8765 patří produkci. Scénáře: `start`/`job`, `tool_done`, `stop`, `alarm`, `clear_alarm`, `disconnect`,
`connect`, `disconnect_mid_job`, `disconnect_end` (`--reconnect-after S`, výchozí 6 s).

**Simulátor** (firmware Community 2.3.1c, CA1, TCP `127.0.0.1:2222`) + skutečný Controller/launcher:
postup přesně podle `/home/marek/Documents/CarveraPCB/carvera-sim/README.md` (`bin/carvera_sim_interactive`,
`scripts/harness.py`, `scripts/hub_wrapper.py` s příkazy v `cmd.txt`: `connect`, `origin`, `autoconfirm 15`,
`play`, `abort`, `estop`, `unlock` …; `scripts/extract_fixture.py` = log → `sim_*.jsonl`).
Simulátor poslouchá na `0.0.0.0:2222` – po testu vypnout.

**Produkce** (systemd `--user` jednotka `carvera-web`, port 8765):

```bash
systemctl --user status carvera-web
deploy/carvera-web-restart.sh --dry-run     # jen kontrola stavu stroje
deploy/carvera-web-restart.sh               # bezpečný restart (exit 2 = stroj pracuje, 3 = stav nelze ověřit)
deploy/carvera-web-stop.sh | deploy/carvera-web-start.sh
tail -f carvera_web/logs/carvera_web.log    # web + Controller + Kivy (rid=<request id>, řádky `relay …`, `uplink …`)
curl -s http://127.0.0.1:8765/api/health    # hub odpovídá + stav uplinku
journalctl --user -u carvera-web -f
```

## Workflow oprav

Uživatelé hlásí chyby a nápady na záložce **Chyby a nápady** → položka `carvera_web/feedback/<id>.json`
(`id` = `RRRRMMDD-HHMMSS-xxxx`; autor jméno (+ e-mail přes relay), stav, hlasy, komentáře). U typu `bug` se automaticky
vytvoří diagnostický bugreport `carvera_web/bugreports/<RRRRMMDD-HHMMSS>-<slug>/` a jeho jméno je v poli
`bugreport` položky (starý endpoint `POST /api/bugreport` funguje dál; se známým uživatelem založí i položku).
Obě složky jsou v `.gitignore`. Na „oprav bugreport X“ / „oprav chybu <id>“ nejdřív `feedback/<id>.json`
(název, popis, komentáře), pak ve složce bugreportu číst v tomto pořadí:
- `report.md` – kdo nahlásil (jméno, e-mail přes relay, „Přes relay: ano/ne“), id položky, popis, verze (git commit + dirty, Controller, firmware,
  model, pcb2gcode), snapshot, 20 událostí,
- `events.jsonl` (~15 min událostí), `state_history.jsonl` (1. řádek celý snapshot, dál jen změny, ≤ 1/s),
- `serial_tail.log` (2000 řádků sériové linky), `carvera_web.log` (~2000 řádků), `client.json` (JS chyby,
  User-Agent), volitelně `job/` (`meta.json`, `input/`, `out/`).

Postup:
1. Reprodukovat ve **fake režimu** nebo v **simulátoru** (nikdy na stroji).
2. Napsat **regresní test**; u detekce událostí ideálně replay JSONL v `carvera_web/tests/data/`
   (formát a přehrávání viz `test_sim_replay.py`; ze `state_history.jsonl`/`serial_tail.log` nebo z
   `extract_fixture.py`).
3. Opravit (interní názvy Controlleru jen v `adapter.py`).
4. Obě sady testů zelené.
5. Ověřit v simulátoru (u změn adapteru/launcheru povinně).
6. Nasadit `deploy/carvera-web-restart.sh` – jen na pokyn uživatele, nikdy `--force` bez souhlasu.

## Poznatky ze simulace (firmware 2.3.1c + Controller 2.3.0)

- Pro úlohu spuštěnou `play` firmware **neposílá „Done printing file“** – konec = `is_playing` 1 → 0.
- Stav `Idle` se objevuje **uprostřed úlohy** (G04, doběh vřetena) – není to konec.
- `playedpercent` dosáhne 100 % několik sekund **před** skutečným koncem (závěrečné G28).
- `target_tool` má smysl jen ve stavu `Tool` (mimo něj web posílá `-1`); po Confirm je nástroj −1 (kalibrace ETS ~10 s).
- `halt_reason` se po Unlock nemaže – alarm poznat jen ze stavu `Alarm`.
- `M331.3` je **sticky** (i po konci úlohy a E-stop/Unlock) až do `M332.3`.
- `M118` řádek dorazí ~4 s **před** stavem `Tool`.
- Výchozí protokol na fw ≥ 2.2.0c je `makera` (smoothie upload v simulátoru selhává).
- `play` na nezhomovaném stroji → alarm („Machine has not been homed“); bez work origin → alarm
  „Soft Endstop … was exceeded“.
- Přerušení: „Aborted playing or paused file.“ (stop), „ERROR: Abort during cycle“ → `Alarm` (E-stop).
  Řádek „Aborted …“ po Stop přijde až ~2,5 s po poklesu `is_playing`.
- Controller po připojení hlásí stav `Wait` (CNC.vars mají ještě výchozí / staré hodnoty) a `app.playing`
  může být krátce `true` (firmware ještě není rozpoznaný) – adapter proto hlásí `connected` až po prvním
  skutečném status reportu a `playing` počítá sám z `is_playing`.
- Po restartu launcheru během úlohy Controller nezná vybraný soubor (`file` prázdný) → `job_resumed`
  s prázdným `file`, jméno se doplní, až ho snapshot ukáže.

## Git

- Repo je fork **https://github.com/Thugmek/CarveraPCBWorkflow** – ten je remote `upstream` (cizí repo,
  autor Michal Tomek). **Nikdy nepushovat na `upstream`.**
- Vlastní fork uživatele je remote `origin` (https://github.com/marekhanus1/CarveraPCBWorkflow) s větvemi
  `main` a `feature/web-hub`.
- Práce probíhá na větvích typu `feature/web-hub`; `main` (= `origin/main`, 80b6b55 „WIP: stav před migrací
  na nový notebook“) je upstream (`ee6df18`) + jeden WIP commit (dřív 114b901, ten už v žádné větvi není).
- Commit i push jen na výslovný pokyn uživatele. Necommitovat `carvera_web/jobs/`, `logs/`, `bugreports/`, `feedback/`, `history/`,
  `run/`, `deploy/carvera-web.conf`, venvy.
