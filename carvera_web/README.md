# carvera_web – webový hub nad Carvera Controller Community

Webové rozhraní, které běží **ve stejném procesu jako Carvera Controller Community 2.3.0**
na notebooku s Carverou připojenou přes USB. Web je **hub, ne ovladač**:

- **Projekty / joby** – nový PCB job z KiCad Gerberů (přes knihovnu `pcbcam` z tohoto repozitáře),
  nebo „obyčejný“ G-code job (např. hliník z Fusion 360); náhledy, stažení, ZIP, historie odeslání.
- **Odeslat do Carvery** – nahraje G-code na SD kartu (`/sd/gcodes`) a Controller soubor vybere.
  **Úlohu spouštíš v Controlleru** (origin, autolevel, Config & Run).
- **Stav stroje jen pro čtení** – připojení, stav, WPos/MPos, vřeteno, posuv, průběh v %, uplynulý
  a odhadovaný zbývající čas, soubor, aktuální a cílový nástroj s názvem, Auto Ext. Out, model a firmware.
- **Notifikace** (Notification API + zvuk + banner): je potřeba vyměnit nástroj, úloha dokončena,
  úloha přerušena, alarm.
- **Knihovna nástrojů** – prohlížení, přidání, úprava, mazání nástrojů a výchozích nástrojů rolí.

Všechno ovládání a nastavení stroje zůstává v Controlleru: potvrzení výměny nástroje, alarmy / Unlock,
pauza / pokračování / stop, odsávání (Ext Out), work origin, probe, spuštění úlohy.
Při výměně nástroje web ukáže jen informační kartu
„Je potřeba vyměnit tool T2 — End mill 0.8 mm (proveď v Controlleru u stroje)“.

Web se **nikdy nepřipojuje ke stroji sám**. Jediná akce, která se stroje týká, je nahrání souboru přes
Controller (`uploadLocalFile`), a to jen když je stroj připojený, v Idle, nic neběží, Controller nic
nepřenáší ani nenačítá a není otevřený žádný dialog.

## Požadavky

- **Carvera Controller Community 2.3.0** z PyPI (`carvera-controller-community==2.3.0`, přesná verze –
  PyPI obsahuje i podivné verze `2026.8.x`, které se řadí výš). AppImage použít nejde, web se do
  Controlleru připojuje jako Python modul. Python 3.9–3.13.
- `pcb2gcode` v `PATH` (stejně jako pro desktopové GUI) – jen pro PCB joby.
- Knihovna `pcbcam` z kořene repozitáře (sourozenecký balíček `carvera_web`, žádná instalace).
  Spouštěj z kořene repozitáře `CarveraPCBWorkflow`; `carvera_web/jobs.py` navíc přidá kořen repozitáře
  do `sys.path`, takže to funguje z libovolného adresáře.

Upgrade z Controlleru 2.1.0: nejdřív Controller, potom firmware. Firmware 2.2.0c+ odmítne spustit úlohu,
pokud stroj není zhomovaný. `adapter.py` při startu hlasitě varuje, pokud verze Controlleru není 2.3.0
(interní API Controlleru se mezi verzemi mění).

## Instalace

Z kořene repozitáře:

```bash
python3 -m venv carvera_web/.venv
carvera_web/.venv/bin/pip install -r carvera_web/requirements.txt
```

## Spuštění

```bash
carvera_web/.venv/bin/python -m carvera_web.launcher                 # http://127.0.0.1:8765
carvera_web/.venv/bin/python -m carvera_web.launcher --port 9000
carvera_web/.venv/bin/python -m carvera_web.launcher --host 0.0.0.0  # LAN – viz Bezpečnost
```

Volby: `--host` (výchozí `127.0.0.1`), `--port` (8765), `--allow-host JMÉNO` (opakovatelně, další povolený
`Host`, např. DNS jméno notebooku), `--jobs ADRESÁŘ` (výchozí `carvera_web/jobs/`), `--library SOUBOR`
(výchozí `tool_library.json` v kořeni repozitáře). Proměnné: `CARVERA_WEB_HOST`, `CARVERA_WEB_PORT`,
`CARVERA_WEB_ALLOW_HOSTS` (čárkami oddělený seznam).

Otevře se normální okno Controlleru a v terminálu `carvera_web: http://127.0.0.1:8765` a
`carvera_web: hook attached to Controller`. V Controlleru se připoj ke Carveře přes USB jako obvykle,
v prohlížeči otevři http://localhost:8765 a klikni na **Povolit notifikace** (zároveň odemkne zvuk).

**Zastavení:** zavři okno Controlleru (nebo Ctrl+C / SIGTERM). Web server skončí s ním.

Další volby: `--log-dir` (výchozí `carvera_web/logs/`), `--bugreports` (výchozí `carvera_web/bugreports/`),
`--pid-file` (výchozí `carvera_web/run/launcher.pid`). Druhá instance se stejným PID souborem se odmítne
spustit (exit 3).

**Automatický start po přihlášení, bezpečný restart a stop:** viz [`deploy/README.md`](../deploy/README.md)
(`deploy/carvera-web-start.sh`, `-stop.sh`, `-restart.sh`; systemd `--user` jednotka nebo XDG autostart).
Restart/stop odmítne, pokud běží úloha, stroj čeká na výměnu nástroje nebo probíhá přenos.

## Logy

`carvera_web/logs/carvera_web.log` (v `.gitignore`), rotace 5 × 2 MB, s časem a vláknem. Obsahuje log webu,
**Controlleru i Kivy** (soubor visí na root loggeru), nezachycené výjimky z vláken (`threading.excepthook`),
z asyncio smyčky webu i hlavního vlákna. Fake server píše do stejného souboru a na stderr.

```bash
tail -f carvera_web/logs/carvera_web.log
```

## Nahlásit problém (bug report)

Tlačítko **Nahlásit problém** v hlavičce: popis (povinný), volitelně související job a „přiložit
vstupy/výstupy jobu“. Vznikne složka `carvera_web/bugreports/<RRRRMMDD-HHMMSS>-<slug>/` (v `.gitignore`):

- `report.md` – popis, čas, verze (git commit + necommitnuté změny, Controller, **firmware stroje**
  a model z Controlleru – `Makera.fw_version` / `app.model`, jen čtení; pcb2gcode, Python, OS),
  prohlížeč (User-Agent, URL, JS chyby), aktuální snapshot, posledních 20 událostí,
- `state_history.jsonl` – stav za posledních ~15 min (max. 1 vzorek/s, jen když se něco změnilo;
  1. řádek celý snapshot, další jen změněná pole),
- `events.jsonl` – všechny události za ~15 min, `serial_tail.log` – posledních 2000 řádků ze sériové linky
  (serial listener Controlleru),
- `carvera_web.log` – posledních ~2000 řádků logu, `client.json` – info z prohlížeče, zachycené
  `window.onerror` / `unhandledrejection`, poslední řádky panelu Události,
- `job/` – s volbou přiložit: `meta.json`, `input/`, `out/` (soubory > 20 MB se vynechají, celkem max. 100 MB).

Web pak ukáže „Uloženo do bugreports/<název> — řekni Claudovi: ‚oprav bugreport <název>‘“. Seznam hlášení je
na záložce Stav. Nic se nikam neodesílá; CSRF token se do hlášení nedostane.

Pozor: Controller při startu sám znovu připojí poslední spojení (`auto_reconnect_enabled`, výchozí
zapnuto) – to je chování Controlleru, ne webu.

## Postup – PCB

1. **Joby → Nový PCB job** (název).
2. Nahraj **Front Copper** (`*-F_Cu.gbr`), **Edge Cuts** (`*-Edge_Cuts.gbr`) a **vrtání**
   (`.drl` / `.xln` / `.exc`). Gerbery max. 20 MB, G-code max. 200 MB.
3. Po nahrání vrtání se ukážou průměry děr s počty. Zaškrtni vrtáky, které máš (výchozí: vrtáky
   z knihovny, které odpovídají dírám). pcb2gcode zaokrouhlí díry na nejbližší dostupný vrták.
4. Vyber nástroje pro role izolace / obrys / frézované díry / vrtání (výchozí z knihovny) a volby:
   - **M118 zprávy** (výchozí zapnuto) – název nástroje v konzoli Controlleru při výměně,
   - **Auto Ext. Out** (výchozí vypnuto) – `M331.3`, odsávání se zapíná s vřetenem; vyžaduje Community
     firmware ≥ 2.2.0c (ověřeno ve zdrojích firmwaru: M331.3 je od 2.2.0c, starší firmware řádek ignoruje)
     a odsávání na relé Ext Out.
5. **Vygenerovat G-code** – pcb2gcode běží v pracovním vlákně (ne v event loopu ani v Kivy vlákně).
   Výsledek: tabulka nástrojů s názvy, sekce programu, varování, SVG náhledy, při chybě výstup pcb2gcode.
6. Stáhnout G-code / `tools.json` / ZIP celého jobu, nebo **Odeslat do Carvery**.

Odeslání nahraje soubor jako `<název-jobu>_<RRRRMMDD-HHMM>.nc` (každé odeslání nové jméno, takže se
existující soubor na SD kartě nikdy tiše nepřepíše), zapíše ho do historie jobu a Controller ho vybere.
Pak **spusť úlohu v Controlleru**. Controller načte názvy nástrojů z hlavičky souboru
(`(@FC|TOOL|…)`), takže dialog výměny nástroje ukazuje název, ne jen číslo.

## Postup – jiný G-code (hliník apod.)

**Joby → Nový G-code job**, nahraj `.nc/.gcode/.cnc/.tap`. Pokud hlavička obsahuje tabulku nástrojů
(FreeCAD `(@FC|TOOL|…)`, Makera Studio `;@MKR|TOOL|…`, Fusion `(T1 D=6. … - flat end mill)`), web ji
ukáže. Odeslání do Carvery a sledování průběhu funguje stejně.

## Knihovna nástrojů

Záložka **Nástroje** čte a zapisuje `tool_library.json` přes API `pcbcam.ToolLibrary` (validace,
atomický zápis). **Stejný soubor používá desktopové GUI (PyQt)** – web soubor čte při každém požadavku
znovu, takže vidí i změny z GUI. Neplatné hodnoty (kladná hloubka, `(` `)` `|` `;` v názvu, mazání
výchozího nástroje role …) se odmítnou s chybovou hláškou.

## Joby na disku

`carvera_web/jobs/<id>/` (v `.gitignore`), ID má tvar `RRRRMMDD-HHMMSS-xxxxxx`:
`meta.json` (název, vytvořeno, typ `pcb|gcode`, stav, vstupy, výběr nástrojů, výsledek, historie odeslání),
`input/` (nahrané soubory), `out/` (výstup pcbcam: `merged.nc`, `tools.json`, `*.svg`, `pcb2gcode.cfg`,
`job.json`), `sd/` (historie: kopie odeslané do Carvery s časovým jménem). Soubor, který si bere
Controller, leží mimo job v `carvera_web/jobs/.staging/` (Controller ho po přenosu znovu čte, proto musí
přežít i smazání jobu); smaže se po potvrzení přenosu, zbytky starší 6 h se uklidí. Smazání jobu smaže
jen jeho adresář (soubory už nahrané v Carveře zůstanou); během přenosu jeho souboru do Carvery
(a během generování) se job smazat nedá (409). Nahrání vstupu během generování se odmítne (409).

Hlídání přenosu: když přenos nemá žádný postup déle než `velikost / 5 kB/s + 120 s` (min. 180 s),
web ho označí jako „nepotvrzeno“ a uvolní odesílání; nic do stroje neposílá. Pokud Controller stále
hlásí přenos, web to ukáže a další odeslání zůstane blokované, dokud se Controller neuvolní.

## Bezpečnost

Web nemá přihlášení, ale nedovolí zneužití z cizích webů (CSRF, DNS rebinding):

- **Host** musí být `localhost` / `127.0.0.1` / `[::1]` s nastaveným portem; při `--host 0.0.0.0` (nebo
  jiné ne-loopback adrese) navíc vlastní IP adresy a hostname notebooku a jména z `--allow-host`.
  Jinak 403 (i pro GET).
- Každý měnící požadavek (POST/PUT/DELETE) musí mít **`Origin`** shodný s vlastním originem
  (pokud prohlížeč Origin nepošle, musí poslat `Sec-Fetch-Site: same-origin`), jinak 403.
- Navíc musí mít hlavičku **`X-CSRF-Token`** s náhodným tokenem procesu, který je vložený do `index.html`
  (po restartu serveru stránku obnov). Jinak 403.
- **Content-Type** musí odpovídat endpointu (`application/json`, u nahrávání souborů
  `multipart/form-data`), jinak 415 – blokuje „jednoduché“ cross-site požadavky `text/plain`.
- Hlavičky `Content-Security-Policy`, `X-Frame-Options: DENY`, `nosniff`; SVG náhledy se servírují jen
  z adresáře jobu, podle whitelistu názvu, s `CSP: sandbox` a zobrazují se přes `<img>`.

**LAN (`--host 0.0.0.0`)**: při startu se vypíše varování. Kdokoli v síti může nahrávat a mazat joby,
měnit knihovnu nástrojů a posílat soubory do Carvery – používej jen v důvěryhodné síti.

## Notifikace

Notification API funguje jen v „secure context“ – tedy na **http://localhost** na notebooku (nebo přes
HTTPS). Z telefonu přes obyčejné HTTP v LAN fungují jen **banner na stránce + zvuk** (a jen dokud je
stránka otevřená). HTTPS / ntfy je plánovaný pozdější krok. Při čekání na výměnu nástroje se pípnutí
opakuje každých 30 s.

## Dev / test režim bez Controlleru a stroje

```bash
carvera_web/.venv/bin/python -m carvera_web.fake_server --port 8765 --speed 4 --tool-wait 8
```

Volby jako launcher (`--jobs`, `--library`, `--log-dir`, `--bugreports`) a `--pid-file` (pak ho umí zastavit i
`deploy/carvera-web-stop.sh --port … --pid-file …`).

Celý hub funguje (joby, pcbcam, knihovna). „Odeslání do Carvery“ jen zaznamená soubor a po ~2 s ho
„vybere“. Simulace toho, co uživatel dělá v Controlleru, tlačítky na stránce (Stav → Fake scénáře) nebo
`POST /api/fake/scenario {"name": …}`:
`start` (spustí vybraný soubor; ve 40 % stav Tool – čeká na T2; simulovaný uživatel potvrdí po
`--tool-wait` s), `tool_done`, `alarm` (alarm ve 30 %), `clear_alarm`, `disconnect`, `connect`.
Názvy nástrojů ve fake režimu se berou z hlavičky naposledy odeslaného souboru.

Testy (bez GUI a bez stroje; PCB testy přeskočí, pokud chybí pcb2gcode):

```bash
carvera_web/.venv/bin/python -m pytest carvera_web/tests -q
```

## API

Chyby vrací `{"ok": false, "error": "<kód>", "message": "<česky>"}`. Měnící požadavky vyžadují
hlavičky podle kapitoly Bezpečnost.

| Metoda | Cesta | Popis |
|---|---|---|
| GET | `/api/state` | snapshot stavu (JSON) |
| GET | `/api/events` | SSE: `event: state` (4× za s) a `event: event` (`tool_change`, `tool_change_done`, `tool_change_cancelled`, `job_started`, `job_finished`, `job_aborted`, `alarm`, `connected`, `disconnected`, `upload_started`, `upload_done`, `upload_unknown`, `job_generated`) |
| GET | `/api/events/recent` | posledních 100 událostí |
| GET | `/api/info` | verze, fake režim, cesta pcb2gcode a knihovny, limity |
| GET / POST | `/api/jobs` | seznam jobů / nový job `{"name", "type": "pcb"\|"gcode"}` |
| GET / DELETE | `/api/jobs/{id}` | detail (meta) / smazání |
| POST | `/api/jobs/{id}/rename` | `{"name"}` |
| POST | `/api/jobs/{id}/files/{role}` | multipart pole `file`; role `front`, `outline`, `drill` (PCB) nebo `gcode` |
| GET | `/api/jobs/{id}/drills` | vrtáky z knihovny a výchozí výběr |
| POST | `/api/jobs/{id}/generate` | `{"tools": {role: id}, "drills_available": [mm] \| null, "options": {"m118_tool_messages", "auto_ext_out"}}` → 202, stav `generating` |
| POST | `/api/jobs/{id}/send` | odeslat G-code do `/sd/gcodes` (časové jméno) a vybrat v Controlleru |
| GET | `/api/jobs/{id}/gcode`, `/tools.json`, `/zip`, `/svg/{název}` | stažení / náhledy |
| GET | `/api/library` | knihovna nástrojů |
| POST / PUT / DELETE | `/api/library/tools[/{id}]` | přidat / upravit / smazat nástroj |
| PUT | `/api/library/defaults` | `{role: id}` |
| POST | `/api/bugreport` | `{"description", "job_id"?, "attach_job"?, "client"?}` → 201 `{"name", "files", "message"}` |
| GET | `/api/bugreports` | seznam hlášení (`name`, `created`, `summary` = 1. řádek popisu, `job_id`) |
| POST | `/api/fake/scenario` | jen fake režim |

## Struktura

- `launcher.py` – spustí Controller (beze změny) + web server ve vlákně, hook přes `Clock.schedule_once`.
- `adapter.py` – **jediné místo**, které zná interní názvy Controlleru (CNC.vars, `uploadLocalFile`,
  `select_file`, `file_popup.machine_dir` …). Čte stav, jediná akce je `upload_to_sd()`.
- `core.py` – logika nezávislá na Controlleru: detekce událostí, guard nahrávání, validace, hub pro SSE,
  historie pro bug reporty (stav ~15 min, události, posledních 2000 řádků sériové linky).
- `jobs.py` – joby na disku, napojení na `pcbcam`, knihovna nástrojů.
- `security.py` – kontrola Host / Origin / CSRF tokenu / Content-Type.
- `logsetup.py` – rotující log, crash hooky, PID soubor s `flock` (jedna instance).
- `bugreport.py` – složky „Nahlásit problém“ (historie stavu z `core.Hub`, log, verze, soubory jobu).
- `server.py` – aiohttp: API, SSE, statické soubory.
- `fake_adapter.py`, `fake_server.py` – simulace pro vývoj.
- `static/` – frontend (HTML/CSS/vanilla JS, bez build kroku).

## Známá omezení

- Názvy nástrojů ve stavu se berou z CAM hlavičky vybraného souboru (tool table Controlleru); pokud
  chybí, zobrazí se jen `T<n>`.
- Konec úlohy: přerušení z řádků firmwaru („Aborted playing or paused file.“, „Aborted by halt“), normální
  konec z poklesu příznaku playing (`is_playing` 1 → 0, ~2 s potvrzení). Firmware 2.3.1c pro `play`
  **neposílá** „Done printing file“ (ověřeno na simulátoru). Stav „Idle“ během úlohy (prodleva G04, doběh
  vřetena) ani 100 % (dosaženo pár sekund před koncem, při G28) konec neznamenají; web ukáže „Run (prodleva)“.
- `halt_reason` firmware po Unlock nenuluje – alarm se pozná jen ze stavu `Alarm`. Cílový nástroj má smysl
  jen ve stavu `Tool` (mimo něj web posílá `target_tool = -1`).
- Auto Ext. Out (M331.3) je „lepivé“ – zůstane zapnuté i po konci úlohy a po E-stop/Unlock, dokud ho
  nevypne M332.3 (nebo přepínač v Controlleru). Stav ho ukazuje v kartě Stroj.
- Testováno end-to-end se simulátorem firmwaru (`/home/marek/Documents/CarveraPCB/carvera-sim/`);
  záznamy běhů jsou v `tests/data/sim_*.jsonl` a přehrává je `tests/test_sim_replay.py`.
- Úspěch přenosu se pozná z callbacku Controlleru. Když přenos skončí bez něj (zrušení, chyba), web
  po 5 s (u komprimovaných `.lz` přenosů po 120 s) ukáže „nepotvrzeno“ – zkontroluj Controller.
- Zbývající čas je odhad Controlleru (z náhledu G-code); bez něj se neukazuje.
