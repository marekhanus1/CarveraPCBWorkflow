# deploy – automatický start, bezpečný restart, logy

Skripty a soubory pro provoz `carvera_web` (Carvera Controller Community + webový hub v jednom procesu)
na notebooku u CNC. Controller je Kivy GUI, takže musí běžet **uvnitř grafické relace** přihlášeného
uživatele – ne jako systémová služba.

| Soubor | K čemu |
|---|---|
| `carvera-web-start.sh` | spustí launcher, pokud neběží (jedna instance: PID soubor + `flock`) |
| `carvera-web-stop.sh` | bezpečně zastaví (odmítne, pokud stroj pracuje) |
| `carvera-web-restart.sh` | bezpečný restart (kontrola → stop → start) |
| `common.sh` | sdílený kód skriptů |
| `carvera-web.desktop` | varianta A: XDG autostart (GNOME po přihlášení) |
| `carvera-web.service` | varianta B: systemd `--user` jednotka (restart po pádu, journald) |
| `carvera-web.conf.example` | vzor lokální konfigurace (port, host); kopie `carvera-web.conf` je v `.gitignore` |

## Doporučení pro tento notebook

Zjištěno: **GNOME na X11** (`XDG_CURRENT_DESKTOP=GNOME`, `XDG_SESSION_TYPE=x11`, Debian 13),
`systemd --user` běží, `graphical-session.target` je aktivní a user manager už zná `DISPLAY=:0`
i `XAUTHORITY` (GNOME je importuje sám).

**Doporučená varianta: B – systemd `--user` jednotka.** Oproti autostartu navíc:
automatický restart po pádu (ne po zavření okna Controlleru), `journalctl`, čisté
`systemctl --user stop/restart`, se kterým skripty níže samy spolupracují.
Varianta A (autostart) je jednodušší a funguje taky – použij jen jednu z nich.

## Varianta B – systemd --user (doporučeno)

Instalace (z kořene repozitáře `CarveraPCBWorkflow`):

```bash
cp deploy/carvera-web.conf.example deploy/carvera-web.conf    # volitelné: port / LAN
mkdir -p ~/.config/systemd/user
ln -sf "$PWD/deploy/carvera-web.service" ~/.config/systemd/user/carvera-web.service
systemctl --user daemon-reload
systemctl --user enable --now carvera-web.service
```

Jednotka předpokládá repozitář v `~/Documents/CarveraPCB/CarveraPCBWorkflow` (`%h/...`); jinak uprav cesty
v `carvera-web.service`. Kdyby okno Controlleru nenaběhlo (`cannot open display`), zkontroluj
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
mkdir -p ~/.config/autostart
ln -sf "$PWD/deploy/carvera-web.desktop" ~/.config/autostart/carvera-web.desktop
```

`Exec=` v `.desktop` obsahuje absolutní cestu `/home/marek/Documents/CarveraPCB/CarveraPCBWorkflow/...`
(XDG nezná `~`); při přesunu repozitáře ji uprav. Po přihlášení GNOME spustí `carvera-web-start.sh`,
který launcher odpojí (`setsid nohup`) a výstup zapisuje do `carvera_web/logs/launcher.out`.
Po pádu se nic samo nerestartuje – spusť `deploy/carvera-web-start.sh`.

Odinstalace: `rm ~/.config/autostart/carvera-web.desktop`.

## Bezpečný restart / stop

```bash
deploy/carvera-web-restart.sh            # po opravě kódu
deploy/carvera-web-restart.sh --dry-run  # jen kontrola a výpis, co by se stalo
deploy/carvera-web-stop.sh
deploy/carvera-web-start.sh
```

Restart i stop se nejdřív zeptají `http://127.0.0.1:<port>/api/state` (+ `/api/jobs`) a **odmítnou**
(exit 2, česká hláška s důvody), pokud:
- běží úloha (`playing`) nebo je stroj ve stavu Run / Hold / Pause / Home,
- stroj čeká na **výměnu nástroje** (stav Tool – potvrzuje se v Controlleru, restart by ji přerušil),
- probíhá **přenos souboru** do Carvery nebo Controller něco přenáší / načítá,
- generuje se G-code (pcb2gcode).

Když web neodpovídá a stav nejde ověřit → exit 3. `--force` kontrolu přeskočí (na vlastní riziko).

Zastavení: se systemd jednotkou `systemctl --user stop`, jinak podle PID souboru
`carvera_web/run/launcher.pid`: SIGINT (jako Ctrl+C – launcher odpojí adapter, zastaví Controller
a web), po `--timeout` (30 s) SIGTERM, po dalších 15 s chyba (s `--force` SIGKILL).
Start: se systemd jednotkou `systemctl --user start`, jinak `setsid nohup` s venv pythonem a
**normálním prostředím uživatele** (běžný `~/.kivy`, tedy i auto-reconnect USB). Spuštěno z SSH
bez `DISPLAY` si skript vezme `DISPLAY`/`XAUTHORITY` ze `systemctl --user show-environment`.

Volby: `--port N`, `--pid-file F`, `--force`, `--dry-run`, `--no-systemd`, `--timeout S`,
`-- ARGY` (další argumenty launcheru, jen start/restart bez systemd).
Konfigurace: proměnné `CARVERA_WEB_PORT`, `CARVERA_WEB_HOST`, `CARVERA_WEB_ALLOW_HOSTS`,
`CARVERA_WEB_PID_FILE`, `CARVERA_WEB_LOG_DIR`, nebo soubor `deploy/carvera-web.conf`.
Návratové kódy: 0 OK, 1 chyba, 2 odmítnuto (stroj pracuje), 3 stav nelze ověřit, 4 proces nejde zastavit.

Jedna instance: launcher drží po celou dobu běhu `flock` na PID souboru; druhý launcher skončí
s exit 3 („už běží“). Zastaralý PID soubor po pádu (nikdo nedrží zámek) start neblokuje.

## Logy

```bash
tail -f carvera_web/logs/carvera_web.log      # web + Controller + Kivy (rotace 5 × 2 MB)
less carvera_web/logs/launcher.out            # stdout/stderr při startu přes carvera-web-start.sh
journalctl --user -u carvera-web -f           # varianta B (systemd)
```

## Oprava chyby s Claude Code

1. V prohlížeči **Nahlásit problém** → popis → Uložit. Vznikne `carvera_web/bugreports/<název>/`.
2. Řekni Claudovi „oprav bugreport `<název>`“ (složka obsahuje popis, verze, stav ~15 min zpět,
   události, sériovou linku, log a případně soubory jobu).
3. Po opravě a testech `deploy/carvera-web-restart.sh` (počká, až stroj nic nedělá).
