# carvera_web – webový hub nad Carvera Controller Community

Webové rozhraní, které běží **ve stejném procesu jako Carvera Controller Community 2.3.0**
na notebooku s Carverou připojenou přes USB. Web je **hub, ne ovladač**:

- **Projekty / joby** – nový PCB job z KiCad Gerberů (přes knihovnu `pcbcam` z tohoto repozitáře),
  nebo „obyčejný“ G-code job (např. hliník z Fusion 360); náhledy, stažení, ZIP, historie odeslání.
- **Odeslat do Carvery** – nahraje G-code na SD kartu (`/sd/gcodes`) a Controller soubor vybere.
  **Úlohu spouštíš v Controlleru** (origin, autolevel, Config & Run).
- **Stav stroje jen pro čtení** – připojení, stav, WPos/MPos, otáčky, posuv, průběh v %, uplynulý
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
`CARVERA_WEB_ALLOW_HOSTS` (čárkami oddělený seznam), `CARVERA_WEB_JOBS`.

Otevře se normální okno Controlleru a v terminálu `carvera_web: http://127.0.0.1:8765` a
`carvera_web: hook attached to Controller`. V Controlleru se připoj ke Carveře přes USB jako obvykle,
v prohlížeči otevři http://localhost:8765 a klikni na **Povolit notifikace** (zároveň odemkne zvuk).

**Zastavení:** zavři okno Controlleru (nebo Ctrl+C / SIGTERM). Web server skončí s ním.

Další volby: `--log-dir` (výchozí `carvera_web/logs/`), `--bugreports` (výchozí `carvera_web/bugreports/`),
`--feedback` (výchozí `carvera_web/feedback/`), `--history` (výchozí `carvera_web/history/`), `--pid-file`
(výchozí `carvera_web/run/launcher.pid`); místo `--jobs` / `--log-dir` / `--bugreports` / `--feedback` / `--history` /
`--pid-file` lze použít proměnné `CARVERA_WEB_JOBS` / `CARVERA_WEB_LOG_DIR` / `CARVERA_WEB_BUGREPORTS` /
`CARVERA_WEB_FEEDBACK_DIR` / `CARVERA_WEB_HISTORY_DIR` / `CARVERA_WEB_PID_FILE` (i v `deploy/carvera-web.conf`).
Uplink k relay: `--uplink` / `--no-uplink`, `--uplink-url URL`, `--uplink-token-file SOUBOR`, `--relay-phase read|full`
(proměnné `CARVERA_WEB_UPLINK`, `CARVERA_WEB_UPLINK_URL`, `CARVERA_WEB_UPLINK_TOKEN_FILE`, `CARVERA_WEB_RELAY_PHASE`,
viz kapitola Vzdálený přístup přes relay). Volby na příkazové řádce mají přednost před proměnnými.
Druhá instance se stejným PID souborem se odmítne spustit (exit 3). Při ukončení launcher uklidí svůj dočasný adresář.

**Automatický start po přihlášení, bezpečný restart a stop:** viz [`deploy/README.md`](../deploy/README.md)
(`deploy/carvera-web-start.sh`, `-stop.sh`, `-restart.sh`; systemd `--user` jednotka nebo XDG autostart).
Restart/stop odmítne, pokud běží úloha, stroj není v Idle / Alarm / Sleep (např. čeká na výměnu
nástroje), probíhá přenos, Controller se připojuje / načítá (`controller_loading`) nebo se generuje G-code;
když stav nejde ověřit (web neodpovídá), odmítne taky.

## Logy

`carvera_web/logs/carvera_web.log` (v `.gitignore`), rotace 5 × 2 MB, s časem a vláknem. Obsahuje log webu,
**Controlleru i Kivy** (soubor visí na root loggeru), nezachycené výjimky z vláken (`threading.excepthook`),
z asyncio smyčky webu i hlavního vlákna. Fake server píše do stejného souboru a na stderr.
Každý webový požadavek má request id (`X-Request-Id` od relay, jinak krátké náhodné; vrací se i v odpovědi)
a řádky logu během něj končí ` rid=<id>` za jménem loggeru. Požadavky přes relay mají řádek
`relay <METODA> <cesta> rid=<id> user=<e-mail>`, odeslání na SD přes relay `relay SEND job=… file=… by=<e-mail>`,
uplink agent loguje `uplink connected pod=…`, `uplink closed code=…`, `uplink connect to … failed: …`.

```bash
tail -f carvera_web/logs/carvera_web.log
```

## Uživatelé (jméno, přes relay i e-mail)

Identita je `{"name", "email"}` (týmy jsou zrušené; starší záznamy s `team` se načtou, pole se ignoruje).

- **Lokální web** nemá přihlášení. Stránka se při prvním otevření zeptá jen na jméno („Kdo jsi?“, uloží si ho
  v prohlížeči) a posílá ho s každým požadavkem v hlavičce `X-CW-User: encodeURIComponent(JSON.stringify({"name"}))`.
  Server (`server.request_user` → `feedback.parse_user`) hodnotu dekóduje, odstraní řídicí znaky, sloučí mezery;
  jméno 1–40 znaků, `email` je vždy `null` (e-mailu z prohlížeče se nevěří), klíč `team` se ignoruje; neplatná
  hodnota = jako by hlavička chyběla.
- **Přes relay** platí jen login relay: jméno + e-mail (`X-CW-Relay-User`, jen s platným `X-CW-Relay`, viz
  Bezpečnost); bez jména z relay se odvodí z e-mailu (`jan.novak@…` → `Jan Novak`). `X-CW-User` se ignoruje,
  stránka identitu ukáže z `/api/info.user` jen pro čtení a dialog „Kdo jsi?“ neotevře.

Použití:

- job dostane `created_by` (`{"name", "email"}` nebo `null`), po přijetí přenosu na SD `uploaded_by` + `uploaded_at`
  (ISO 8601 UTC) a záznam v historii odeslání `by`,
- poslední odeslání na SD se pamatuje v `<jobs>/last_upload.json` (přežije restart) a je ve stavu jako
  `last_upload`; `operator` = kdo „právě pracuje na Carveře“ = odesílatel, dokud je v Controlleru vybraný
  jeho soubor (porovnává se jméno souboru),
- akce na nástěnce „Chyby a nápady“ jméno vyžadují (jinak 400, `code: "user_required"`, „Nejdřív vyplň své jméno.“).

Lokálně je to jen identifikace pro přehled, ne zabezpečení – kdokoli může napsat libovolné jméno.

## Chyby a nápady (`feedback.py`)

Nástěnka chyb a nápadů pro všechny uživatele hubu. Položka = `carvera_web/feedback/<id>.json` (v `.gitignore`;
`--feedback DIR` / `CARVERA_WEB_FEEDBACK_DIR`), `id` = `RRRRMMDD-HHMMSS-xxxx`, zápis atomicky (tmp + rename).
Pole: `id`, `kind` (`bug` | `idea`), `title` (1–120), `description` (0–5000), `author` `{name, email}`,
`created_at` (ISO UTC `…Z`), `status` (`new` | `in_progress` | `done` | `rejected`), `status_history`
`[{status, by, at, note}]`, `votes` `[{name, email}]` (+1, identita = e-mail, když je známý, jinak jméno; bez ohledu na velikost písmen),
`comments` `[{id, author, text, at}]` (max. 200), `bugreport` (jméno složky v `bugreports/` nebo `null`).
Max. 2000 položek. Stav může měnit kdokoli, historie zaznamená kdo a kdy. `FeedbackStore` je jediné místo,
které zná uložení na disk (připraveno na pozdější přesun jinam).

U typu `bug` server automaticky spustí sběr diagnostiky níže (v pracovním vlákně) a jméno složky uloží do
`bugreport`; `report.md` obsahuje autora a id položky. Selhání diagnostiky položku nezruší (`bugreport: null`,
chyba v logu).

## Diagnostický bug report (`bugreport.py`)

Vzniká automaticky ke každé chybě z nástěnky (a přes starý endpoint `POST /api/bugreport` – popis povinný,
volitelně související job a „přiložit vstupy/výstupy jobu“; se známým uživatelem založí i položku na nástěnce).
Vznikne složka `carvera_web/bugreports/<RRRRMMDD-HHMMSS>-<slug>/` (v `.gitignore`):

- `report.md` – kdo nahlásil (jméno, e-mail přes relay, „Přes relay: ano/ne“) a id položky nástěnky, popis, čas, verze (git commit + necommitnuté změny, Controller, **firmware stroje**
  a model z Controlleru – `Makera.fw_version` / `app.model`, jen čtení; pcb2gcode, Python, OS),
  prohlížeč (User-Agent, URL, JS chyby), aktuální snapshot, posledních 20 událostí,
- `state_history.jsonl` – stav za posledních ~15 min (max. 1 vzorek/s, jen když se něco změnilo;
  1. řádek celý snapshot, další jen změněná pole),
- `events.jsonl` – všechny události za ~15 min, `serial_tail.log` – posledních 2000 řádků ze sériové linky
  (serial listener Controlleru),
- `carvera_web.log` – posledních ~2000 řádků logu, `client.json` – info z prohlížeče, zachycené
  `window.onerror` / `unhandledrejection`, poslední řádky panelu Události,
- `job/` – s volbou přiložit: `meta.json`, `input/`, `out/` (soubory > 20 MB se vynechají, celkem max. 100 MB).

Když uživatel job nevybere, hlášení se samo propojí s jobem, který odeslal soubor právě vybraný
v Controlleru (podle historie odeslání). Uchovává se nejvýš 50 nejnovějších hlášení a celkem 500 MB –
starší se při vytvoření nového smažou.

Web pak ukáže „Uloženo do bugreports/<název> — řekni Claudovi: ‚oprav bugreport <název>‘“. Seznam hlášení je
na záložce Stav. Nic se nikam neodesílá; CSRF token se do hlášení nedostane.

Pozor: Controller při startu sám znovu připojí poslední spojení (`auto_reconnect_enabled`, výchozí
zapnuto) – to je chování Controlleru, ne webu.

## Postup – PCB

Detail PCB jobu je rozdělený do číslovaných kroků (karta se stavem ✓ hotovo / ! chybí / zamčené a jednořádkovým
souhrnem, sbalitelná): 1. Podklady z KiCadu, 2. Vrtáky a nástroje, 3. Rozmístění na desce, 4. Možnosti,
5. Generovat G-code, 6. Odeslat do Carvery. Krok je zamčený, dokud není hotový ten, na kterém závisí.

1. **Joby → Nový PCB job** (název nepovinný) → v kroku 1 zvol **Nahrát ZIP**, **Vybrat složku** nebo
   **Vybrat soubory** (nebo je přetáhni na kartu kroku) z exportu KiCadu
   (`*-F_Cu.gbr`, `*-B_Cu.gbr`, `*-Edge_Cuts.gbr`, `*-PTH.drl`, `*-NPTH.drl`; ostatní vrstvy se ignorují
   s důvodem). Soubory se roztřídí podle přípony KiCadu / Gerber X2 do desek (podle předpony názvu);
   špatně rozpoznanou roli jde opravit ručně. PTH + NPTH se sloučí. Gerbery max. 20 MB, G-code max. 200 MB
   (velké soubory stránka sama nahraje po částech, viz Dělené nahrávání).
   U každé desky je kontrolní seznam (přední měď / obrys / vrtání PTH / vrtání NPTH / zadní měď) s tlačítkem
   „změnit“ / „nahrát“ pro jeden soubor a výběrem role; ostatní soubory jsou sbalené v „Nepoužité soubory“.
   Zadní měď u jednostranné desky generování odmítne – v seznamu je „nepoužít“, nebo zapni oboustrannou desku.
2. **Náhled desky** (SVG: obrys, přední / zadní měď, díry) a rozměr. **Další deska** přidá desky do
   stejného jobu; v editoru rozmístění se zadá polotovar (š × v mm), desky se táhnou myší, otáčí po 90°
   nebo rozmístí automaticky. Překryv / deska mimo polotovar = chyba při generování.
   **Oboustranná deska** (volba jobu, potřebuje B.Cu a polotovar): dva programy – strana A (díry pro
   zarovnávací kolíky ⌀3 mm, vrtání, horní měď) a strana B (po otočení kolem zvolené osy: spodní měď
   a obrys). Na skutečném stroji zatím neověřeno.
3. Po nahrání vrtání se ukážou průměry děr s počty. Zaškrtni vrtáky, které máš (výchozí: vrtáky
   z knihovny, jejichž průměr odpovídá některé díře v toleranci 0,01 mm). Díra se vrtá nejbližším
   dostupným vrtákem jen v toleranci ±0,15 mm, díry od `min-milldrill-hole-diameter` (1,7 mm) se frézují;
   jinak generování skončí chybou „Díry … nelze vyvrtat žádným dostupným vrtákem“ (díra se nikdy
   nezmenší).
4. Vyber nástroje pro role izolace / obrys / frézované díry / vrtání (výchozí z knihovny) a volby:
   - **M118 zprávy** (výchozí zapnuto) – název nástroje v konzoli Controlleru při výměně,
   - **Auto Ext. Out** (výchozí zapnuto u nového jobu; uložený / opakovaný job si volbu ponechá) – `M331.3`, odsávání se zapíná a vypíná automaticky s frézou; vyžaduje Community
     firmware ≥ 2.2.0c (ověřeno ve zdrojích firmwaru: M331.3 je od 2.2.0c, starší firmware řádek ignoruje)
     a odsávání na relé Ext Out.
5. **Vygenerovat G-code** – pcb2gcode běží v pracovním vlákně (ne v event loopu ani v Kivy vlákně).
   Před pcb2gcode proběhne kontrola vstupů (`pcbcam/validate.py`, podle původních názvů souborů i Gerber X2
   atributů): chyby (červeně – špatná vrstva ve špatném poli, neuzavřený obrys, vrtání mimo desku, deska
   větší než stroj …) job zastaví – zůstane ve stavu „Chyba generování“ a nejde odeslat (chyba `validation`
   s polem `messages`). Výsledek: tabulka nástrojů s čísly T z knihovny a názvy, sekce programu, hlášky
   `result.messages` podle úrovně – varování žlutě (otáčky nad 13000 ot/min, díry bez mědi, jen PTH vrtání …),
   info modře (posun počátku do levého dolního rohu obrysu, rozměr desky, přichycení díry na vrták),
   každá jen jednou; starší joby s textovými `warnings` se zobrazí stejně (`legacy_messages`), SVG náhledy.
   Při chybě se ukáže „Chyba přípravy G-code“
   (`pcbcam` – vrtáky mimo toleranci, nevhodná fréza, neplatná knihovna) nebo „Chyba pcb2gcode“ s jeho
   výstupem. Job přerušený restartem serveru se ukáže jako chyba „Generování přerušeno“.
6. Náhled vygenerovaných drah po nástrojích, odhad času. Stáhnout G-code / `tools.json` / ZIP celého jobu,
   nebo **Odeslat do Carvery** (u oboustranné desky každá strana zvlášť). **Opakovat** = nový job se stejnými
   vstupy, rozmístěním a volbami (volitelně rovnou vygenerovaný).

Odeslání nahraje soubor jako `<název-jobu>_<RRRRMMDD-HHMMSS>.nc` (název přepsaný do ASCII – diakritika se
odstraní, ostatní znaky → `_`, max. 40 znaků; při shodě `-2`, `-3` …). Jméno je jedinečné přes **všechny**
joby, takže se existující soubor na SD kartě nikdy tiše nepřepíše. Odeslání se zapíše do historie jobu
(jméno, velikost, `sha256`, stav) a Controller soubor vybere.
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
`job.json`). Kopie odeslaných souborů se v jobu neuchovávají (historie má jméno, velikost a `sha256`;
starší joby můžou mít ještě adresář `sd/`, ZIP ho přibalí). Soubor, který si bere
Controller, leží mimo job v `carvera_web/jobs/.staging/` (Controller ho po přenosu znovu čte, proto musí
přežít i smazání jobu); smaže se po potvrzení přenosu, zbytky starší 6 h se uklidí. Smazání jobu smaže
jen jeho adresář (soubory už nahrané v Carveře zůstanou); během přenosu jeho souboru do Carvery
(a během generování) se job smazat nedá (409). Nahrání vstupu během generování se odmítne (409).
ZIP jobu se streamuje z dočasného souboru.

Job s chybějícím / poškozeným `meta.json` se v seznamu ukáže se stavem `corrupt` („poškozený“),
`GET /api/jobs/{id}` vrátí 500 `job_corrupt` a web nabídne jen smazání. Job, který zůstal ve stavu
„generuje se“ (pád / restart serveru), se při startu přepne na chybu `interrupted`; odeslání, které
zůstalo „nahrává se“, na „nepotvrzeno“.

Hlídání přenosu: když přenos nemá žádný postup déle než 240 s (bez ohledu na velikost; pomalý, ale
postupující přenos se nikdy nevzdá), web ho označí jako „nepotvrzeno“ a uvolní odesílání; nic do stroje
neposílá. Pokud Controller stále
hlásí přenos, web to ukáže a další odeslání zůstane blokované, dokud se Controller neuvolní.

## Bezpečnost

Web nemá přihlášení, ale nedovolí zneužití z cizích webů (CSRF, DNS rebinding):

- **Host** musí být `localhost` / `127.0.0.1` / `[::1]` s nastaveným portem; při `--host 0.0.0.0` (nebo
  jiné ne-loopback adrese) navíc vlastní IP adresy a hostname notebooku a jména z `--allow-host`.
  Jinak 403 (i pro GET).
- Každý měnící požadavek (POST/PUT/DELETE) musí mít **`Origin`** shodný s vlastním originem
  (pokud prohlížeč Origin nepošle, musí poslat `Sec-Fetch-Site: same-origin`), jinak 403.
- Navíc musí mít hlavičku **`X-CSRF-Token`** s náhodným tokenem procesu, který je vložený do `index.html`.
  Jinak 403. Stránka otevřená přes restart serveru si nový token sama načte z `GET /api/csrf` (pozná to
  podle změny `boot` ve stavu nebo podle odpovědi 403 `bad_csrf`).
- **Content-Type** musí odpovídat endpointu (`application/json`, u nahrávání souborů
  `multipart/form-data`), jinak 415 – blokuje „jednoduché“ cross-site požadavky `text/plain`.
- Hlavičky `Content-Security-Policy`, `X-Frame-Options: DENY`, `nosniff`; SVG náhledy se servírují jen
  z adresáře jobu, podle whitelistu názvu, s `CSP: sandbox` a zobrazují se přes `<img>`.
- `index.html` a API mají `Cache-Control: no-store`, statické soubory `no-cache` (po nasazení se vždy
  načte nový JS/CSS).

**Požadavky přes relay** (uplink agent je přehrává na loopbacku s `Host`/`Origin` = vlastní adresa hubu –
adresa z `--host`, pro `0.0.0.0` `127.0.0.1`, pro `::` `[::1]` – a přeposílá `X-CSRF-Token` z prohlížeče, takže
projdou stejnými kontrolami jako výše). Lokální požadavky (bez `X-CW-Relay`) se se zapnutým uplinkem nemění:
bez přihlášení, jméno z `X-CW-User`, lokální limity – hub v LAN je záloha, když relay nejede (stránka pak
pod hlavičkou ukáže řádek „Vzdálený přístup (relay) je offline – hub běží lokálně“, podle `/api/health`):

- Hlavička **`X-CW-Relay`** = náhodné tajemství procesu (`security.new_relay_secret()`, jen v paměti, vzniká
  jen se zapnutým uplinkem). Porovnání v konstantním čase; špatné, nebo žádné nastavené → 403 `bad_relay`.
  Jen s platným tajemstvím se čte **`X-CW-Relay-User`** (URL-encoded JSON `{"email", "name"}`), jinak se ignoruje.
- Tělo požadavku přes relay max. **95 MiB** (`RELAY_MAX_BODY`, Content-Length i počítané při streamování) →
  413 `too_large`. Větší soubory jdou přes dělené nahrávání.
- Přes relay jen cesty z `uplink.relay_path_allowed()` (GET/HEAD `/`, `/static/*`, `/favicon.ico`; jakákoli
  metoda na `/api/*` kromě `/api/fake/*`), ve fázi `read` jen GET/HEAD; jinak 404 `not_relayed`.
  Relay kontroluje totéž, platí přísnější fáze.
- Relay sama přidává firemní login, HTTPS a kontrolu `Origin` u měnících požadavků; hlavičky propouští jen
  podle allowlistu (cookie, `x-cw-relay*`, `host`, `origin` z prohlížeče nikdy).

**LAN (`--host 0.0.0.0`)**: při startu se vypíše varování. Kdokoli v síti může nahrávat a mazat joby,
měnit knihovnu nástrojů a posílat soubory do Carvery – používej jen v důvěryhodné síti.

## Vzdálený přístup přes relay (`uplink.py`)

Volitelné, **výchozí vypnuto**. Relay server (samostatný projekt, není v tomto repu) dělá přihlášení,
HTTPS a veřejnou adresu; hub i data zůstávají na notebooku. Notebook sám otevře **odchozí** WebSocket na
`CARVERA_WEB_UPLINK_URL` (`wss://…/uplink`, `ws://` jen na localhostu při vývoji) s tokenem ze souboru
`CARVERA_WEB_UPLINK_TOKEN_FILE` (jen token, `chmod 600`; skupině / ostatním čitelný soubor → varování v logu).
Na notebooku nic nového neposlouchá, token se nikdy neloguje ani nevrací v API.

- Agent běží v asyncio smyčce webu, startuje až po spuštění serveru a končí s ním (launcher i fake server).
- Protokol 1: JSON řídicí zprávy (`hello`/`welcome`, `ping`/`pong`, `http_request`/`http_response`, `ack`,
  `cancel`, `sse_event`…), těla v binárních rámcích ≤ 1 MiB s flow controlem (4 MiB na požadavek, 8 MiB na
  spojení) – celé tělo se nikdy nedrží v paměti. Popis protokolu je v repu relay.
- Reconnect s backoffem 1 → 60 s (s jitterem), watchdog 60 s ticha; na nepodporovanou verzi (close 4400)
  nejvýš jeden pokus za 10 min.
- Lokální `/api/events` drží agent jako **jeden** odběr a posílá ho relay (`sse_event`/`sse_reset`), relay ho
  rozdá všem prohlížečům.
- `POST /api/jobs/{id}/send` se po přijetí těla **nikdy nepřeruší** (zrušení v prohlížeči ani výpadek uplinku):
  přenos na SD doběhne lokálně, zahodí se jen odpověď.
- Fáze `CARVERA_WEB_RELAY_PHASE`: `full` (výchozí) = vše, co relay přeposílá, včetně odeslání na SD; `read` =
  jen GET/HEAD. Neznámá hodnota = `read`.
- Loopback: agent volá hub na jeho bind adrese (při `0.0.0.0`/`::` na `127.0.0.1`).
- Stav: `GET /api/health` a `/api/info.uplink` → `{enabled, connected, url_host, since, pod, last_error,
  reconnects, rtt_ms}` (`null`, když agent neběží).

Zapnutí na notebooku u stroje: [`deploy/README.md`](../deploy/README.md#vzdálený-přístup-přes-relay-uplink).

Stránka přes relay: identita z loginu (bez dialogu „Kdo jsi?“), limity z `/api/info.limits`, po odeslání na SD
„Soubor je na SD. Úlohu spustíš v Controlleru u stroje.“, při `uplink_offline` / `relay_busy` / `timeout`
(502/503/504) čitelný banner („Notebook u stroje je offline“ …).

## Dělené nahrávání (`uploads.py`)

Kvůli limitu 95 MiB na požadavek přes relay (a pro velký G-code i lokálně) umí hub soubor nahrát po částech.
Stránka (`static/upload.js`) to dělá sama pro soubory nad `limits.chunk_threshold` (přes relay 64 MiB,
lokálně 190 MiB): části po `chunk_bytes` (8 MiB), každá až 3 pokusy, jeden průběh pro všechno, jde přerušit.

1. `POST /api/uploads` JSON `{filename, size, field}` → 201 `{id, chunk_bytes}` (`size` ≤ 200 MiB, `field` =
   jméno multipart pole, které by soubor měl).
2. `PUT /api/uploads/{id}?offset=N` (`application/octet-stream`, ≤ 8 MiB) → `{received}`; offsety přesně za sebou,
   zopakování poslední přijaté části na stejném offsetu je idempotentní, jiný offset → 409 `bad_offset`.
3. Původní multipart požadavek (nový job, `files/{role}`, `boards`, `boards/{bid}/files/{role}` …) pošle místo
   souboru textovou část **`upload_ref`** = `<id>` (víc částí smí být); jméno pole a souboru se vezme ze session.
   Skutečný limit podle druhu souboru se kontroluje až tady.

Session se použitím spotřebuje, nepoužitá vyprší 1 h po poslední aktivitě (`DELETE /api/uploads/{id}` ji
zruší hned). Nejvýš 16 otevřených najednou. Rozpracované části leží v `<jobs>/.uploads/` (není to job; při
startu hubu se adresář vyprázdní, sessions jsou jen v paměti).

## Notifikace

Notification API funguje jen v „secure context“ – tedy na **http://localhost** na notebooku (nebo přes
HTTPS, tedy i přes relay). Z telefonu přes obyčejné HTTP v LAN fungují jen **banner na stránce + zvuk** (a jen dokud je
stránka otevřená). HTTPS / ntfy je plánovaný pozdější krok. Při čekání na výměnu nástroje se pípnutí
opakuje každých 30 s.

Když web server přestane odpovídat (restart, pád), stránka přejde do **offline režimu** (lišta nahoře,
zobrazený stav je zastaralý, zvuky se vypnou) a sama se znovu připojí. Po návratu dohraje události, které
mezitím vznikly (z `/api/events/recent`; notifikace jen pro události mladší 5 min), obnoví CSRF token,
seznam jobů a knihovnu. Bannery (výměna nástroje, alarm, odpojení) se schovají, jakmile stav stroje
přestane odpovídat.

## Dev / test režim bez Controlleru a stroje

```bash
S=/tmp/cw-fake; mkdir -p $S/jobs $S/logs $S/br $S/fb $S/hist; cp tool_library.json $S/
carvera_web/.venv/bin/python -m carvera_web.fake_server --port 8799 --speed 4 --tool-wait 8 \
  --jobs $S/jobs --library $S/tool_library.json --log-dir $S/logs --bugreports $S/br --feedback $S/fb \
  --history $S/hist
```

Port 8765 patří produkci. Bez `--jobs/--library/--log-dir/--bugreports/--feedback/--history` sahá fake server na produkční
`carvera_web/jobs/`, `tool_library.json`, `carvera_web/logs/`, `carvera_web/bugreports/`, `carvera_web/feedback/`
a `carvera_web/history/` – pro testy vždy
pomocné adresáře. Další volby: `--speed` (násobek rychlosti simulace), `--tool-wait S` (za kolik s
„uživatel“ potvrdí výměnu nástroje), `--reconnect-after S` (scénáře `disconnect_*`: za kolik s se USB
spojení vrátí, výchozí 6), `--pid-file` (pak ho umí zastavit i
`deploy/carvera-web-stop.sh --port 8799 --pid-file …`; `--port`/`--pid-file` znamenají `--no-systemd`,
produkční jednotky se to nedotkne).

Celý hub funguje (joby, pcbcam, knihovna). „Odeslání do Carvery“ jen zaznamená soubor a po ~2 s ho
„vybere“. Simulace toho, co uživatel dělá v Controlleru, tlačítky na stránce (Stav → Fake scénáře) nebo
`POST /api/fake/scenario {"name": …}`:
`start` / `job` (spustí vybraný soubor; ve 40 % stav Tool – čeká na T2; simulovaný uživatel potvrdí po
`--tool-wait` s), `tool_done` (potvrdit výměnu hned), `stop` (Stop v Controlleru: playing 1 → 0 a po 1 s
řádek „Aborted playing or paused file.“), `alarm` (úloha s alarmem ve 30 %), `clear_alarm` (Unlock),
`disconnect`, `connect`, `disconnect_mid_job` (USB vypadne během úlohy, po `--reconnect-after` s se vrátí
a úloha pořád běží → `job_connection_lost`, `job_resumed`), `disconnect_end` (úloha během výpadku
skončí → `job_ended_unknown`). Seznam vrací i `/api/info` (`scenarios`), web z něj staví tlačítka.
Názvy nástrojů ve fake režimu se berou z hlavičky naposledy odeslaného souboru.

Testy (bez GUI a bez stroje; PCB testy přeskočí, pokud chybí pcb2gcode):

```bash
KIVY_HOME=/home/marek/Documents/CarveraPCB/carvera-sim/kivyhome \
  carvera_web/.venv/bin/python -m pytest carvera_web/tests -q     # 689 testů
```

`KIVY_HOME` mířící mimo `~/.kivy` je nutný pro testy, které importují moduly Controlleru (jinak Kivy
založí / přepíše `~/.kivy/config.ini` produkčního Controlleru).

## API

Chyby vrací `{"ok": false, "error": "<kód>", "message": "<česky>"}`. Měnící požadavky vyžadují
hlavičky podle kapitoly Bezpečnost.

| Metoda | Cesta | Popis |
|---|---|---|
| GET | `/api/state` | snapshot stavu (JSON, viz níže) |
| GET | `/api/events` | SSE: `event: state` (4× za s) a `event: event` (události viz níže) |
| GET | `/api/events/recent` | posledních 100 událostí (dohrání po výpadku spojení) |
| GET | `/api/csrf` | `{"token"}` – aktuální CSRF token (stránka otevřená přes restart serveru) |
| GET | `/api/info` | `fake`, `scenarios`, `controller_version`, `boot`, `pcb2gcode`, `library_path`, `log_file`, `bugreports_dir`, `feedback_dir` (jen základní jména souborů, žádné absolutní cesty), `limits` (v bajtech: `max_request_bytes` – přes relay 95 MiB, lokálně 200 MiB, `chunk_bytes`, `chunk_threshold`, `gcode_bytes`, `import_bytes`, `gerber_bytes`; starší `gcode_mb`, `gerber_mb`), `relay` (požadavek přišel přes relay), `user` (`{name, email}` z loginu relay, jinak `null`), `uplink` (stav agenta nebo `null`), `git` (`{commit, dirty}`) |
| GET | `/api/health` | `{"ok": true, "boot", "uplink"}` – hub odpovídá + stav uplinku (bez dat stroje) |
| GET / POST | `/api/jobs` | seznam jobů (poškozené se stavem `corrupt`; `kind`, `board_count`, `est_time_s`) / nový job: JSON `{"name", "type": "pcb"\|"gcode", "auto_name"?}` nebo multipart (`name`?, `type`?, opakované pole `files` – Gerbery, vrtání, ZIP, celá složka) → PCB job s nalezenými deskami (`import_report`) |
| GET / DELETE | `/api/jobs/{id}` | detail (meta; poškozený job → 500 `job_corrupt`) / smazání (i poškozeného) |
| POST | `/api/jobs/{id}/rename` | `{"name"}` |
| POST | `/api/jobs/{id}/files/{role}` | multipart pole `file`; role `front`, `outline`, `drill` (PCB – starší stránky, plní desku `b1`) nebo `gcode` |
| POST | `/api/jobs/{id}/boards` | multipart `files` → přidá nalezené desky |
| DELETE | `/api/jobs/{id}/boards/{bid}` | smazat desku |
| POST | `/api/jobs/{id}/boards/{bid}/rename` | `{"name"}` |
| POST | `/api/jobs/{id}/boards/{bid}/copies` | `{"count": 1–50}` → počet kusů jednoho návrhu (deska + kopie `copy_of`; kopie nemají vlastní soubory, jméno „Název (2)“; s polotovarem se vše rozmístí automaticky, jinak kopie do řady vpravo; vrací job + `fits` + `layout_messages`; smazání návrhu smaže i kopie) |
| POST | `/api/jobs/{id}/boards/{bid}/roles` | `{"assignments": [{"name", "role": front\|back\|outline\|drill\|ignore, "kind"?: pth\|npth}]}` – ruční oprava rolí souborů |
| POST | `/api/jobs/{id}/boards/{bid}/files/{role}` | multipart `file`; role `front\|back\|outline\|pth\|npth` – nahradí / doplní jeden soubor desky (tlačítko „změnit“ / „nahrát“ v kroku 1); nahrazený soubor jde mezi nepoužité |
| GET | `/api/jobs/{id}/boards/{bid}/preview.svg?layers=outline,front,back,drills&mirror_back=0\|1` | SVG náhled desky (cache v `<job>/.preview/`, přísná CSP) |
| GET | `/api/jobs/{id}/boards/{bid}/info` | rozměr a obálka desky |
| POST | `/api/jobs/{id}/layout` | `{"stock"?: {"w","h"}\|null, "placements"?: {bid: {"x","y","rot": 0\|90\|180\|270}}, "spacing"?}` → job s `layout_messages` |
| POST | `/api/jobs/{id}/layout/auto` | `{"stock"?, "spacing"?, "allow_rotate"?}` → automatické rozmístění (`fits`) |
| POST | `/api/jobs/{id}/options` | `{"double_sided"?, "flip_axis"?: "x"\|"y"}` (oboustranná deska potřebuje `stock` a B.Cu) |
| GET | `/api/jobs/{id}/outputs/{n}/preview.svg`, `/outputs/{n}/gcode` | náhled drah / stažení výstupu `n` (oboustranná: 0 = strana A, 1 = strana B) |
| POST | `/api/jobs/{id}/clone` | „Opakovat“: `{"generate"?: bool, "params"?: {tools, drills_available, options}, "name"?}` → 201 nový job se stejnými vstupy, rozmístěním a volbami |
| GET | `/api/jobs/{id}/drills` | vrtáky z knihovny a výchozí výběr |
| POST | `/api/jobs/{id}/generate` | `{"tools": {role: id}, "drills_available": [mm] \| null, "options": {"m118_tool_messages", "auto_ext_out"}}` → 202, stav `generating` |
| POST | `/api/jobs/{id}/send` | `{"output"?: n}` – odeslat výstup `n` (výchozí 0) do `/sd/gcodes` (časové jméno) a vybrat v Controlleru |
| GET | `/api/jobs/{id}/gcode[?output=n]`, `/tools.json`, `/zip`, `/svg/{název}` | stažení / náhledy pcb2gcode (`result.svgs`; u panelu / oboustranné desky jsou části cesty pod `out/` spojené `__`, např. `_pcbcam_boards__b2__front.svg`) |
| GET | `/api/library` | knihovna nástrojů |
| POST / PUT / DELETE | `/api/library/tools[/{id}]` | přidat / upravit / smazat nástroj |
| PUT | `/api/library/defaults` | `{role: id}` |
| POST | `/api/bugreport` | `{"description", "job_id"?, "attach_job"?, "client"?}` → 201 `{"name", "files", "message", "feedback_id"}` (`feedback_id` jen se známým uživatelem, jinak `null`) |
| GET | `/api/bugreports` | seznam hlášení (`name`, `created`, `summary` = 1. řádek popisu, `job_id`) |
| GET | `/api/feedback?kind=bug\|idea&status=…` | `{"items": [souhrn], "counts": {"all", "bug", "idea"}}`; souhrn: `id`, `kind`, `title`, `description_excerpt` (≤ 200), `author`, `created_at`, `status`, `votes` (počet), `voted`, `comments` (počet), `bugreport` (bool); nejnovější první; `counts` respektují filtr stavu, ne typu |
| GET | `/api/feedback/{id}` | celá položka + `voted`; 404 `{"error": "Položka neexistuje."}` |
| POST | `/api/feedback` | `{"kind", "title", "description"?, "client"?}` → 201 položka (u `bug` s diagnostikou) |
| POST | `/api/feedback/{id}/vote` | přepne +1 uživatele → položka |
| POST | `/api/feedback/{id}/comments` | `{"text"}` (1–2000) → 201 položka |
| POST | `/api/feedback/{id}/status` | `{"status", "note"?}` (≤ 500) → položka |
| GET | `/api/history?limit=50&offset=0&user=&result=` | běhy stroje (`user` = jméno nebo e-mail obsluhy) `{"items", "total"}` (nejnovější první; `result` = `completed`\|`aborted`\|`alarm`\|`disconnected`) |
| GET | `/api/stats?from=RRRR-MM-DD&to=RRRR-MM-DD` | `totals`, `by_month`, `tools` (bez rozpadu podle uživatelů; `cut_length_m`, `wear_limit_m`, `wear_pct`) |
| POST | `/api/uploads` | dělené nahrávání: `{filename, size, field}` → 201 `{id, chunk_bytes}` |
| PUT / DELETE | `/api/uploads/{id}[?offset=N]` | část souboru (`application/octet-stream`, ≤ 8 MiB) → `{received}` / zrušit session |
| POST | `/api/fake/scenario` | jen fake režim, `{"name": "<scénář>"}` |

POST na nástěnku vyžadují známého uživatele (lokálně platná hlavička `X-CW-User`, přes relay login; jinak 400).
Každý multipart upload přijme místo souboru část `upload_ref` (viz Dělené nahrávání). Chyby nástěnky mají tvar
`{"ok": false, "error": "<česká zpráva>", "message": "<česká zpráva>", "code": "<kód>"}`.
Joby (`GET /api/jobs`, `/api/jobs/{id}`) mají navíc `created_by`, `uploaded_by`, `uploaded_at`.

Události (`{type, ts, id, boot, …}`; `id` roste v rámci jednoho procesu, `boot` = ID procesu serveru):

| Typ | Pole | Kdy |
|---|---|---|
| `connected`, `disconnected` | – | Controller se připojil / odpojil od Carvery |
| `alarm` / `alarm_cleared` | `message` / – | stav `Alarm` začal / skončil |
| `tool_change` | `tool`, `name`, `current_tool` | stroj čeká na výměnu nástroje (stav `Tool`) |
| `tool_change_done`, `tool_change_cancelled` | `tool` | výměna potvrzena / zrušena (Stop, E-stop, odpojení) |
| `job_started` | `file` | řádek „Playing …“ nebo náběh `playing` |
| `job_resumed` | `file`, `reason`: `already_playing` \| `reconnect` | web / Controller restartován nebo USB obnoveno, úloha pořád běží (`file` může být prázdný, dokud ho Controller nezná) |
| `job_finished` | `file`, `source`: `status` \| `firmware`, `line`? | konec úlohy; ze stavu jen když průběh dosáhl ≥ 99 % a do 4 s nepřišlo „Aborted …“ |
| `job_aborted` | `file`, `source`: `firmware` \| `stopped` \| `status` \| `not_started`, `line`? | `firmware` = řádek „Aborted playing or paused file.“ (Stop v Controlleru, web ukáže „Úloha zastavena“) nebo „Aborted by halt“; `stopped` = konec pod 99 %; `status` = alarm během úlohy; `not_started` = „Playing“ bez náběhu `playing` do 15 s |
| `job_connection_lost` | `file` | USB vypadlo během úlohy (stroj může dál řezat) |
| `job_ended_unknown` | `file`, `source`: `reconnect` | po obnovení spojení úloha neběží – výsledek neznámý |
| `upload_started`, `upload_done`, `upload_unknown` | `file`, `remote` / `message`, `reason`? | přenos na SD kartu (`reason: watchdog` = 240 s bez postupu) |
| `job_generated` | `job_id`, `name`, `status` | pcbcam doběhl (`ready` / `error`) |
| `history_run_ended` | `run` | běh stroje v historii skončil (nebo se změnil jeho výsledek) – stránka Historie se obnoví |

Snapshot (`/api/state`, SSE `state`): `ready`, `ts`, `boot`, `controller_version`, `connected`, `state`
(`N/A` odpojeno, `Wait` hned po připojení, `Idle`, `Run`, `Hold`, `Tool`, `Alarm`, …), `playing`
(při odpojení vždy `false`; `connected` je `true` až po prvním skutečném status reportu, ve stavu `Wait`
ještě `false`), `file` (po restartu Controlleru může být prázdný), `wpos`,
`mpos`, `spindle_rpm`, `spindle_target`, `feed`, `feed_override`, `spindle_override`,
`progress` (`percent`, `lines`, `seconds`, `remaining`), `tool`, `tool_name`, `target_tool` (jen ve stavu
`Tool`, jinak −1), `target_tool_name`, `auto_ext_out`, `firmware_version`, `model`, `alarm_message`,
`halt_reason`, `busy`, `controller_loading` (Controller se připojuje / načítá), `popup_open`, `upload`
(`state`, `file`, `remote`, `message`, `ts`), `upload_in_progress`, `has_atc`, `tool_wait_since` /
`alarm_since` (serverový čas vstupu do stavu `Tool` / `Alarm`, jinak `null`), `last_upload`
(`{name, email, job_id, job_name, file, at}` posledního odeslání z webu nebo `null`; `name` `null`, když
odesílatel nevyplnil jméno, `email` jen přes relay), `operator` (`{name, email, job_id, job_name, file}`, když je v Controlleru vybraný
soubor z `last_upload` a odesílatel je známý, jinak `null`). Fake server přidává `fake: true`.

## Struktura

- `launcher.py` – spustí Controller (beze změny) + web server ve vlákně, hook přes `Clock.schedule_once`.
- `adapter.py` – **jediné místo**, které zná interní názvy Controlleru (CNC.vars, `uploadLocalFile`,
  `select_file`, `file_popup.machine_dir` …). Čte stav, jediná akce je `upload_to_sd()`.
- `core.py` – logika nezávislá na Controlleru: detekce událostí, guard nahrávání, validace, hub pro SSE,
  historie pro bug reporty (stav ~15 min, události, posledních 2000 řádků sériové linky).
- `jobs.py` – joby na disku, napojení na `pcbcam`, knihovna nástrojů.
- `security.py` – kontrola Host / Origin / CSRF tokenu / Content-Type, identita relay (`X-CW-Relay`), limit
  těla přes relay, request id.
- `uplink.py` – uplink agent k relay (odchozí WebSocket, přehrávání požadavků na loopbacku, `relay_path_allowed`).
- `uploads.py` – dělené nahrávání (`/api/uploads`, `upload_ref`).
- `logsetup.py` – rotující log, crash hooky, PID soubor s `flock` (jedna instance).
- `bugreport.py` – diagnostické složky k chybám (historie stavu z `core.Hub`, log, verze, soubory jobu).
- `feedback.py` – nástěnka „Chyby a nápady“ (`FeedbackStore`, soubor na položku), identita (`parse_user` pro
  `X-CW-User`, `parse_relay_user`, `clean_user`).
- `history.py` – historie běhů stroje z událostí hubu (`carvera_web/history/history.jsonl`, `--history DIR` /
  `CARVERA_WEB_HISTORY_DIR`), statistiky a opotřebení nástrojů (délka řezu z G-code jobu; limit = volitelné
  pole nástroje `wear_limit_m`, „Limit opotřebení (m)“ na záložce Nástroje).
- `server.py` – aiohttp: API, SSE, statické soubory.
- `fake_adapter.py`, `fake_server.py` – simulace pro vývoj.
- `static/` – frontend (HTML/CSS/vanilla JS, bez build kroku): `app.js` (jádro, SSE, stránky), `upload.js`
  (nahrávání s průběhem, dělené nahrávání), `jobs-board.js`
  (desky, role, výstupy), `preview.js` (náhledy), `layout-editor.js` (rozmístění tažením, rotace, auto),
  `stats.js` (Historie a statistika), `vbit.js` (Kalkulačka V-bitu), `extra.css`.

## Známá omezení

- Názvy nástrojů ve stavu se berou z CAM hlavičky vybraného souboru (tool table Controlleru); pokud
  chybí, zobrazí se jen `T<n>`.
- Konec úlohy: přerušení z řádků firmwaru („Aborted playing or paused file.“, „Aborted by halt“), normální
  konec z poklesu příznaku playing (`is_playing` 1 → 0) – „dokončeno“ jen při průběhu ≥ 99 % a po 4 s
  bez řádku „Aborted …“ (ten chodí až ~2,5 s po poklesu), pod 99 % = „zastaveno“. Firmware 2.3.1c pro `play`
  **neposílá** „Done printing file“ (ověřeno na simulátoru). Stav „Idle“ během úlohy (prodleva G04, doběh
  frézy) ani 100 % (dosaženo pár sekund před koncem, při G28) konec neznamenají; web ukáže „Run (prodleva)“.
- `halt_reason` firmware po Unlock nenuluje – alarm se pozná jen ze stavu `Alarm`. Cílový nástroj má smysl
  jen ve stavu `Tool` (mimo něj web posílá `target_tool = -1`).
- Auto Ext. Out (M331.3) je „lepivé“ – zůstane zapnuté i po konci úlohy a po E-stop/Unlock, dokud ho
  nevypne M332.3 (nebo přepínač v Controlleru). Stav ho ukazuje v kartě Stroj.
- Testováno end-to-end se simulátorem firmwaru (`/home/marek/Documents/CarveraPCB/carvera-sim/`);
  záznamy běhů jsou v `tests/data/sim_*.jsonl` a přehrává je `tests/test_sim_replay.py`.
- Úspěch přenosu se pozná z callbacku Controlleru. Když přenos skončí bez něj (zrušení, chyba), web
  po 5 s (u komprimovaných `.lz` přenosů po 120 s) ukáže „nepotvrzeno“ – zkontroluj Controller.
- Zbývající čas je odhad Controlleru (z náhledu G-code); bez něj se neukazuje.
