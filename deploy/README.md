# deploy – automatický start, bezpečný restart, logy

Skripty a soubory pro provoz `carvera_web` (Carvera Controller Community + webový hub v jednom procesu)
na notebooku u CNC. Controller je Kivy GUI, takže musí běžet **uvnitř grafické relace** přihlášeného
uživatele – ne jako systémová služba.

| Soubor | K čemu |
|---|---|
| `carvera-web-start.sh` | spustí launcher, pokud neběží (jedna instance: PID soubor + `flock`) |
| `carvera-web-stop.sh` | bezpečně zastaví (odmítne, pokud stroj pracuje) |
| `carvera-web-restart.sh` | bezpečný restart (kontrola → stop → start) |
| `carvera-web-gui.sh` | `open` / `restart` / `stop` pro ikony na ploše: okna místo terminálu (zenity / yad / notify-send / xmessage), log `carvera_web/logs/gui.log` |
| `common.sh` | sdílený kód skriptů |
| `carvera-web.desktop` | varianta A: XDG autostart (Xfce / GNOME / KDE po přihlášení) – **doporučeno pro MX Linux (Xfce)** |
| `carvera-hub.desktop`, `carvera-hub-restart.desktop`, `carvera-hub-stop.desktop` | ikony „Carvera HUB“, „– restartovat“, „– zastavit“ (plocha + menu, `install.sh --desktop`) |
| `icons/*.svg` | ikony k nim |
| `carvera-web.service` | varianta B: systemd `--user` jednotka (restart po pádu, journald) |
| `carvera-web.conf.example` | vzor lokální konfigurace (port, host, adresáře, uplink k relay); kopie `carvera-web.conf` je v `.gitignore` |
| `install.sh` | instalace / kontrola prostředí (`--check`, `python3-dev`, venvy, conf, `--autostart`, `--systemd`, `--desktop`, `--move-old-controller`) – nic nespouští, idempotentní |
| `INSTALL.md` | **návod pro notebook u Carvery (MX Linux / Debian 13, i bez systemd)** |
| `constraints-web.txt`, `constraints-gui.txt` | přesné verze pip balíčků ověřené na vývojovém notebooku |

Nová instalace (jiný notebook): postupuj podle [`INSTALL.md`](INSTALL.md).

## Host bez systemd (např. MX Linux nabootovaný se sysvinit)

Skripty zjistí, zda je systemd init (`/run/systemd/system` existuje, jako `sd_booted(3)`). Pokud ne,
**systemctl vůbec nevolají**, vypíšou „systemd neběží jako init … pracuji přímo s procesem (PID soubor)“
a start/stop/restart jdou přes PID soubor (`setsid nohup`, SIGINT → SIGTERM) – kontrola stavu stroje
(exit 2 / 3) platí stejně. Displej: bez `DISPLAY` nebo z SSH se použije první lokální X server
(`/tmp/.X11-unix/X<n>` → `DISPLAY=:<n>`, `XAUTHORITY=~/.Xauthority`, pokud existuje). Automatický start
jen varianta A (XDG autostart, `deploy/install.sh --autostart`); `install.sh --systemd` na takovém
systému odmítne.

## Notebook u Carvery (MX Linux 25.1, Xfce, lightdm)

**Varianta A – XDG autostart + ikony na ploše** (`deploy/install.sh --autostart --desktop
--move-old-controller`, podrobně [`INSTALL.md`](INSTALL.md) krok 9). Důvod: Xfce standardně neaktivuje
`graphical-session.target`, na kterém visí systemd jednotka (`WantedBy=`/`Requisite=`), a hub je GUI
aplikace, která potřebuje `DISPLAY` relace. Autostart spouští samo Xfce uvnitř relace; `start.sh --autostart`
počká na X displej, loguje do `carvera_web/logs/autostart.log`, je idempotentní a souběžné starty řadí
zámkem. Restart po pádu / zamrznutí obstará obsluha ikonou **Carvera HUB – restartovat** (níže).

Po startu / restartu se Controller ke stroji připojí sám jen s `reconnect_method = usb` (Controller:
Settings → Controller → *Preferred reconnection method* = usb; výchozí je `wifi`) a zapamatovaným
`usb_device_id` (uloží se při prvním ručním připojení přes USB) – viz INSTALL.md krok 7.

## Ikony na ploše (`carvera-web-gui.sh`)

| Ikona | Příkaz | Chování |
|---|---|---|
| Carvera HUB | `carvera-web-gui.sh open` | neběží → `carvera-web-start.sh` (okno s průběhem), pak prohlížeč na `CARVERA_WEB_OPEN_URL` (výchozí `http://localhost:<port>`); běží → jen prohlížeč; běží, ale web neodpovídá → rada „restartovat“ |
| Carvera HUB – restartovat | `carvera-web-gui.sh restart` | `carvera-web-restart.sh` |
| Carvera HUB – zastavit | `carvera-web-gui.sh stop` | `carvera-web-stop.sh` |

Výsledek restart / stop: **0** → informace; **2** (stroj pracuje) → chyba s důvody, vynutit nejde;
**3** (stav nelze ověřit – typicky zamrzlý Controller: web neodpovídá nebo `ts` je starší než 10 s) →
varování „podívej se na stroj“ s tlačítky **Zrušit** (výchozí) / **Vynutit restart|zastavení**; jen po
kliknutí na „Vynutit …“ se skript spustí znovu s `--force`. To je výslovný souhlas obsluhy u stroje
(pravidlo „`--force` jen se souhlasem uživatele“); bez okna s dotazem (`notify-send`, nic) se `--force`
nepoužije. Jiný kód → chyba s koncem výstupu. Naráz běží jen jedna akce (`carvera_web/run/gui.lock`,
spouštěné skripty zámek nedědí). Okna: `CARVERA_GUI_DIALOG=zenity|yad|notify|xmessage|none` (výchozí
autodetekce v tomto pořadí). Instalace `install.sh --desktop` (plocha z `xdg-user-dir DESKTOP`, menu
`~/.local/share/applications`, `chmod 755` + best-effort `gio set metadata::xfce-exe-checksum` pro Xfce 4.18+).

## Vývojový notebook (GNOME)

Zjištěno: **GNOME na X11** (`XDG_CURRENT_DESKTOP=GNOME`, `XDG_SESSION_TYPE=x11`, Debian 13),
`systemd --user` běží, `graphical-session.target` je aktivní a user manager už zná `DISPLAY=:0`
i `XAUTHORITY` (GNOME je importuje sám).

**Na vývojovém notebooku (GNOME) doporučeno: B – systemd `--user` jednotka.** Oproti autostartu navíc:
automatický restart po pádu (ne po zavření okna Controlleru), `journalctl`, čisté
`systemctl --user stop/restart`, se kterým skripty níže samy spolupracují.
Varianta A (autostart) je jednodušší a funguje taky – použij jen jednu z nich.

## Varianta B – systemd --user (GNOME)

Instalace (z kořene repozitáře `CarveraPCBWorkflow`):

```bash
cp deploy/carvera-web.conf.example deploy/carvera-web.conf    # volitelné: port / LAN
mkdir -p ~/.config/systemd/user
ln -sf "$PWD/deploy/carvera-web.service" ~/.config/systemd/user/carvera-web.service
systemctl --user daemon-reload
systemctl --user enable --now carvera-web.service
```

Jednotka předpokládá repozitář v `~/Documents/CarveraPCB/CarveraPCBWorkflow` (`%h/...`); jinak uprav cesty
v `carvera-web.service` (`install.sh --systemd` je přepíše sám). `pcb2gcode` v `~/.local/bin` systemd user
manager v `PATH` nevidí – dej `PCB2GCODE=/home/<uživatel>/.local/bin/pcb2gcode` do `deploy/carvera-web.conf`
(`EnvironmentFile`). Kdyby okno Controlleru nenaběhlo (`cannot open display`), zkontroluj
`systemctl --user show-environment | grep -E 'DISPLAY|XAUTH'` a případně jednou za přihlášení
`systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XAUTHORITY`.

Chování:
- startuje po přihlášení do grafické relace (`WantedBy=graphical-session.target`), končí s ní,
- **zavření okna Controlleru** = exit 0 → systemd ho znovu nespouští (spustíš `carvera-web-start.sh`
  nebo `systemctl --user start carvera-web`),
- **pád** → restart po 10 s (max. 5× za 5 min), stop posílá SIGINT (stejná cesta jako Ctrl+C),
- po pádu Controller znovu připojí USB (`auto_reconnect_enabled`); úloha na stroji běží z SD karty dál.

Ovládání:

```bash
systemctl --user status carvera-web
deploy/carvera-web-restart.sh          # bezpečný restart (sám použije systemctl)
deploy/carvera-web-stop.sh             # bezpečné zastavení
journalctl --user -u carvera-web -f    # výstup procesu (stdout/stderr)
```

Odinstalace:

```bash
systemctl --user disable --now carvera-web.service
rm ~/.config/systemd/user/carvera-web.service
systemctl --user daemon-reload
```

## Varianta A – XDG autostart

```bash
deploy/install.sh --autostart     # vygeneruje ~/.config/autostart/carvera-web.desktop
```

`install.sh` zkopíruje `deploy/carvera-web.desktop` a v `Exec=` nastaví absolutní cestu k tomuto
repozitáři (XDG nezná `~`; šablona má cestu vývojového notebooku). Ručně (jen při stejné cestě):
`ln -sf "$PWD/deploy/carvera-web.desktop" ~/.config/autostart/carvera-web.desktop`. Po přihlášení GNOME spustí `carvera-web-start.sh`,
který launcher odpojí (`setsid nohup`) a výstup zapisuje do `carvera_web/logs/launcher.out`.
Po pádu se nic samo nerestartuje – spusť `deploy/carvera-web-start.sh`.

Odinstalace: `rm ~/.config/autostart/carvera-web.desktop`.

`--autostart` v `Exec=`: výstup jde do `carvera_web/logs/autostart.log`, skript počká
`CARVERA_WEB_AUTOSTART_DELAY` (3 s) a pak max. `CARVERA_WEB_DISPLAY_WAIT` (60 s) na displej
(`$CARVERA_WEB_X11_DIR/X<n>`, jinak `xset q`), při chybě pošle notifikaci. Když hub už běží, nic nespustí;
souběžné starty (autostart + ikona) se řadí přes `flock` na `<PID soubor>.startlock` (launcher ho nedědí).

## Bezpečný restart / stop

```bash
deploy/carvera-web-restart.sh            # po opravě kódu
deploy/carvera-web-restart.sh --dry-run  # jen kontrola a výpis, co by se stalo
deploy/carvera-web-stop.sh
deploy/carvera-web-start.sh
```

Restart i stop se nejdřív zeptají `http://127.0.0.1:<port>/api/state` (+ `/api/jobs`); kontrolu dělá
`deploy/safety_check.py` (jen standardní knihovna, těla odpovědí dostává jako soubory). Kontrola je
**fail-safe**: za bezpečné se považuje jen to, co výslovně odpovídá seznamu povolených stavů.

**Odmítnou s exit 2** (česká hláška s důvody), pokud:
- běží úloha (`playing`),
- stroj je připojený a jeho stav **není** `Idle`, `Alarm` ani `Sleep` (tj. i Run / Hold / Pause / Home /
  Door / cokoliv neznámého); stav **Tool** = čeká na výměnu nástroje (potvrzuje se v Controlleru),
- probíhá **přenos souboru** do Carvery (`upload_in_progress`, `upload.state == "uploading"`) nebo
  Controller něco přenáší / načítá (`busy`),
- Controller se právě připojuje / načítá (`controller_loading`),
- generuje se G-code (pcb2gcode, job ve stavu `generating`).

Odpojený stroj (`connected: false`, stav `N/A`) je bezpečný.

**Odmítnou s exit 3** („nelze ověřit stav stroje“), když:
- web **neodpovídá** (`/api/state` nebo `/api/jobs` – chyba spojení / HTTP chyba),
- odpověď je **neplatná**: není to JSON objekt, `ready` není `true`, `ts` chybí nebo je starší / novější
  než 10 s, chybí klíče `state` / `playing` / `connected` nebo mají špatný typ, `/api/jobs` není seznam.

`--force` kontrolu přeskočí (na vlastní riziko). Těsně před odesláním signálu (nebo `systemctl stop /
restart`) se stav kontroluje ještě jednou.

**Exit 1 (odmítnuto, nic se nespustí ani nezastaví)**, když:
- na portu běží něco, co skripty neumí zastavit – web odpovídá, ale není tu launcher se zamčeným PID
  souborem ani aktivní jednotka (např. ručně spuštěný fake server). Restart/start by jinak spustil druhou
  instanci = skutečný Controller, který se připojí ke stroji. Platí i s `--force`.
- restart, když `/api/state` hlásí `"fake": true` (spravovaný fake server): restart by místo něj spustil
  skutečný Controller. Povolí jen `CARVERA_WEB_ALLOW_FAKE=1` (testy, spolu s `CARVERA_WEB_PYTHON` wrapperem).
- chybí python launcheru (`carvera_web/.venv/bin/python` / `CARVERA_WEB_PYTHON`) – žádný tichý fallback
  na systémový `python3`.
- neplatné volby (`--timeout` musí být celé číslo 1–3600, port 1–65535, volba bez hodnoty).

Za „náš“ proces se považuje jen PID ze zamčeného PID souboru, který je živý, má v příkazové řádce přesně
`-m carvera_web.launcher` (nebo `-m carvera_web.fake_server`) a sám ten PID soubor drží otevřený.

Zastavení: se systemd jednotkou `systemctl --user stop`, jinak podle PID souboru
`carvera_web/run/launcher.pid`: SIGINT (jako Ctrl+C – launcher odpojí adapter, zastaví Controller
a web), po `--timeout` (30 s) SIGTERM, po dalších 15 s (`CARVERA_WEB_TERM_TIMEOUT`) chyba exit 4
(s `--force` SIGKILL).
Systemd větev se použije, jen když je jednotka aktivní a její `MainPID` je proces z PID souboru (nebo
PID soubor zatím nikdo nedrží). **`--port` nebo `--pid-file` na příkazové řádce znamenají `--no-systemd`**
(skript pak pracuje jen s procesem z daného PID souboru, produkční jednotky se nedotkne).
Start: se systemd jednotkou `systemctl --user start`, jinak `setsid nohup` s venv pythonem a
**normálním prostředím uživatele** (běžný `~/.kivy`, tedy i auto-reconnect USB). Bez `DISPLAY` – nebo
spuštěno z SSH (`SSH_CONNECTION`), kde by přesměrovaný `DISPLAY` poslal okno na vzdálený stroj – si skript
vezme `DISPLAY`/`XAUTHORITY` ze `systemctl --user show-environment`. `--dry-run` vypíše, který displej
by použil. Čekání na start skončí hned, když spuštěný proces (nebo jednotka) mezitím umře.

Volby: `--port N`, `--pid-file F`, `--force`, `--dry-run`, `--no-systemd`, `--timeout S`,
`-- ARGY` (další argumenty launcheru, jen start/restart bez systemd).
Konfigurace (příkazová řádka > prostředí > `deploy/carvera-web.conf` > výchozí):

| Proměnná | Výchozí | Význam |
|---|---|---|
| `CARVERA_WEB_PORT` | 8765 | port webu |
| `CARVERA_WEB_HOST`, `CARVERA_WEB_ALLOW_HOSTS` | 127.0.0.1 | pro launcher (bind, povolené Host) |
| `CARVERA_WEB_CHECK_HOST` | 127.0.0.1 | kam se skripty ptají na `/api/state` a testují obsazený port |
| `CARVERA_WEB_PID_FILE` | `carvera_web/run/launcher.pid` | PID soubor launcheru |
| `CARVERA_WEB_LOG_DIR` | `carvera_web/logs` | kam jde `launcher.out` |
| `CARVERA_WEB_CONF` | `deploy/carvera-web.conf` | konfigurační soubor (`/nonexistent` = žádný) |
| `CARVERA_WEB_PYTHON` | `carvera_web/.venv/bin/python` | python launcheru (musí existovat) |
| `CARVERA_WEB_UNIT` | `carvera-web.service` | jméno systemd `--user` jednotky |
| `CARVERA_WEB_TERM_TIMEOUT` | 15 | čekání po SIGTERM (s) |
| `CARVERA_WEB_ALLOW_FAKE` | – | `1` = restart smí nahradit fake server (jen testy) |
| `CARVERA_WEB_SYSTEMD_RUNDIR` | `/run/systemd/system` | test „je systemd init?“ (testy: neexistující cesta = host bez systemd) |
| `CARVERA_WEB_X11_DIR` | `/tmp/.X11-unix` | X sockety pro volbu displeje bez systemd a pro čekání při autostartu |
| `CARVERA_WEB_AUTOSTART_DELAY`, `CARVERA_WEB_DISPLAY_WAIT` | 3, 60 | jen `start.sh --autostart`: počáteční čekání, max. čekání na displej (s) |
| `CARVERA_WEB_OPEN_URL` | `http://localhost:<port>` | co otevře ikona „Carvera HUB“ (připraveno na budoucí hlavní server platformy jinde) |
| `CARVERA_WEB_JOBS`, `CARVERA_WEB_BUGREPORTS` | `carvera_web/jobs`, `carvera_web/bugreports` | pro launcher: adresář jobů a bugreportů |
| `CARVERA_WEB_UPLINK` | 0 | pro launcher: `1` = uplink k relay (níže) |
| `CARVERA_WEB_UPLINK_URL`, `CARVERA_WEB_UPLINK_TOKEN_FILE` | – | pro launcher: `wss://<relay>/uplink`, soubor s tokenem (`chmod 600`) |
| `CARVERA_WEB_RELAY_PHASE` | full | pro launcher: `read` = přes relay jen čtení (GET/HEAD) |

Návratové kódy: 0 OK, 1 chyba / odmítnuto (cizí proces na portu, fake, volby), 2 odmítnuto (stroj
pracuje), 3 stav nelze ověřit (web neodpovídá / neplatná odpověď), 4 proces nejde zastavit.

Jedna instance: launcher drží po celou dobu běhu `flock` na PID souboru; druhý launcher skončí
s exit 3 („už běží“). Zastaralý PID soubor po pádu (nikdo nedrží zámek) start neblokuje. Při ukončení
launcher PID soubor smaže jen tehdy, když na cestě pořád leží jím zamčený soubor (stejný inode); nový
launcher po zamčení ověří, že zamkl soubor, který na cestě skutečně je (jinak to zkusí znovu).

Kontrola skriptů: `shellcheck deploy/*.sh` (bez `-x` i s ním; `# shellcheck source-path=SCRIPTDIR`),
testy `carvera_web/tests/test_deploy_scripts.py` a `test_logsetup_pidfile.py` (fake/dummy servery na
volných portech, `systemctl` nahrazený stubem, launcher nahrazený fake serverem – stroje se nedotknou;
host bez systemd simuluje `CARVERA_WEB_SYSTEMD_RUNDIR`; `install.sh` se testuje v kopii repozitáře
s falešným `HOME` a stuby `sudo`/`systemctl`/`id`/`python3`/venv pythonu). Bez shellcheck v `PATH` se jeho test
přeskočí; jinak `SHELLCHECK=/cesta/shellcheck` (např. z `pip install shellcheck-py` ve vlastním venvu).

## Logy

```bash
tail -f carvera_web/logs/carvera_web.log      # web + Controller + Kivy (rotace 5 × 2 MB)
less carvera_web/logs/launcher.out            # stdout/stderr při startu přes carvera-web-start.sh
less carvera_web/logs/autostart.log           # start.sh --autostart (XDG autostart po přihlášení)
less carvera_web/logs/gui.log                 # ikony na ploše: akce, odpovědi v oknech, výstup skriptů
journalctl --user -u carvera-web -f           # varianta B (systemd)
```

## Vzdálený přístup přes relay (uplink)

Volitelné, **výchozí vypnuto**. Relay server (samostatný projekt) dělá přihlášení, HTTPS a veřejnou adresu;
hub, data a Controller zůstávají na notebooku. Hub sám otevře **odchozí** WebSocket na relay
(`carvera_web/uplink.py`), na notebooku nic nového neposlouchá a lokální web `http://localhost:8765` funguje
dál beze změny (záloha). Přes relay jde stejné API jako lokálně (kromě `/api/fake/*`), tedy i odeslání na SD
(ve fázi `full`); úlohu dál spouští člověk v Controlleru u stroje. Podrobnosti:
[`carvera_web/README.md`](../carvera_web/README.md#vzdálený-přístup-přes-relay-uplinkpy).

**Zapnutí** (na notebooku u stroje, z kořene repozitáře):

1. Token od správce relay (stejná hodnota musí být nastavená na relay) ulož do souboru jen pro sebe –
   mimo repozitář, bez dalšího textu:

   ```bash
   install -d -m 700 ~/.config/carvera-web
   ( umask 077; read -rs -p 'token: ' t; printf '%s\n' "$t" > ~/.config/carvera-web/uplink.token )
   chmod 600 ~/.config/carvera-web/uplink.token; ls -l ~/.config/carvera-web/uplink.token   # -rw-------
   ```

2. Do `deploy/carvera-web.conf` (absolutní cesty, bez `$HOME` a uvozovek – soubor čte i systemd):

   ```bash
   CARVERA_WEB_UPLINK=1
   CARVERA_WEB_UPLINK_URL=wss://<adresa relay>/uplink
   CARVERA_WEB_UPLINK_TOKEN_FILE=/home/<uživatel>/.config/carvera-web/uplink.token
   CARVERA_WEB_RELAY_PHASE=full      # read = přes relay jen čtení
   ```

3. Restart **jen** přes `deploy/carvera-web-restart.sh` (nejdřív `--dry-run`), **jen když stroj nic nedělá**
   a jen na pokyn obsluhy / vlastníka. **Nikdy `--force`.** Uplink se zapne až s novým procesem; když restart
   odmítne (exit 2 / 3), počkej a zkus znovu.

**Kontrola:**

```bash
curl -s http://127.0.0.1:8765/api/health     # "uplink": {"enabled": true, "connected": true, "pod": …, "rtt_ms": …}
grep uplink carvera_web/logs/carvera_web.log | tail   # "uplink enabled: …", "uplink connected pod=…"
```

Chyby v logu: `uplink connect to … failed: …` (adresa, síť, odmítnutý token → zkontroluj, že je token stejný
na obou stranách), `uplink NOT started: CARVERA_WEB_UPLINK_URL is …` (prázdná / špatná adresa),
`uplink token file … is readable by group/others` (`chmod 600`), `relay does not support protocol` (jiná verze
relay; další pokus za 10 min). Agent se po výpadku připojuje sám (1 → 60 s). Požadavky přes relay jsou v logu
jako `relay <METODA> <cesta> rid=… user=<e-mail>`, odeslání na SD `relay SEND job=… by=<e-mail>`.

**Vypnutí:** `CARVERA_WEB_UPLINK=0` v `deploy/carvera-web.conf` a restart podle bodu 3 (stejná pravidla).
Jen omezit na čtení: `CARVERA_WEB_RELAY_PHASE=read` + restart. Bez restartu lze uplink odříznout jen na
straně relay (správce relay změní token; agent pak jen zkouší znovu a lokální web běží dál). Rotace tokenu = nová hodnota na relay i v souboru + restart.

**Lokální přístup jako záloha.** I se zapnutým uplinkem hub dál funguje na své adrese v LAN
(`http://<IP notebooku>:8765` při `CARVERA_WEB_HOST=0.0.0.0` / IP notebooku, u stroje `http://localhost:8765`)
úplně stejně jako bez relay: bez přihlášení, může ho použít kdokoli v lokální síti, jméno se zadává přes
„Kdo jsi?“ (jen jméno, bez e-mailu). Pravidla relay (tajemství procesu, limit 95 MiB, identita z přihlášení,
zákaz `/api/fake/*`) platí jen pro požadavky, které opravdu přišly přes uplink. Když relay nejede, použij
lokální adresu; stránka otevřená lokálně pak pod hlavičkou ukazuje nenápadný řádek „Vzdálený přístup (relay)
je offline – hub běží lokálně“ (kontroluje se při připojení a každých 30 s, po připojení relay zmizí). Kdo
používá hub střídavě přes relay a lokálně, má v datech dvě identity (e-mail / jen jméno) – je to v pořádku.

## Oprava chyby s Claude Code

1. V prohlížeči **Nahlásit problém** → popis → Uložit. Vznikne `carvera_web/bugreports/<název>/`.
2. Řekni Claudovi „oprav bugreport `<název>`“ (složka obsahuje popis, verze, stav ~15 min zpět,
   události, sériovou linku, log a případně soubory jobu).
3. Po opravě a testech `deploy/carvera-web-restart.sh` (počká, až stroj nic nedělá).
