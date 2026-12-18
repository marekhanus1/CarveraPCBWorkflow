# Instalace na notebook u Carvery (MX Linux / Debian 13)

Návod pro **ruční** instalaci webového hubu `carvera_web` (Carvera Controller Community 2.3.0 + web
v jednom procesu), knihovny `pcbcam` a desktopového GUI na notebook, který je trvale připojený
USB kabelem ke **Makera Carvera AIR**. Cílový systém: **MX Linux na Debianu 13 (trixie)**; platí i pro
čistý Debian 13. Všechny příkazy spouštěj v terminálu **jako běžný uživatel** (ne root), z grafické
relace (přihlášená plocha). Kde je potřeba `sudo`, je to výslovně napsané.

> **Zásady:** USB port ke stroji smí mít otevřený jen **jeden** program. Starý Controller a hub
> nikdy nespouštěj současně. Veškeré ovládání stroje (připojení, homing, origin, probe, start úlohy,
> výměna nástroje, alarm/Unlock, odsávání) zůstává **v okně Controlleru** – web jen informuje a umí
> nahrát soubor na SD kartu.

Přehled kroků:

1. [Systémové balíčky](#1-systémové-balíčky)
2. [Stažení repozitáře](#2-stažení-repozitáře)
3. [pcb2gcode](#3-pcb2gcode)
4. [Přístup k sériovému portu (dialout)](#4-přístup-k-sériovému-portu-dialout)
5. [Zálohy a starý Controller](#5-zálohy-a-starý-controller)
6. [Instalace (`deploy/install.sh`)](#6-instalace-deployinstallsh)
7. [První spuštění](#7-první-spuštění)
8. [Web z telefonu v LAN](#8-web-z-telefonu-v-lan)
9. [Automatický start po přihlášení a ikony na ploše](#9-automatický-start-po-přihlášení-a-ikony-na-ploše)
10. [Každodenní provoz, restart, aktualizace](#10-každodenní-provoz-restart-aktualizace)
    (včetně [Controller zamrzl](#controller-zamrzl--ikona-carvera-hub--restartovat))
11. [Logy a hlášení chyb](#11-logy-a-hlášení-chyb)
12. [Firmware stroje](#12-firmware-stroje)
13. [Odinstalace / návrat ke starému Controlleru](#13-odinstalace--návrat-ke-starému-controlleru)

---

## 1. Systémové balíčky

```bash
sudo apt update
sudo apt install git curl python3 python3-venv python3-dev \
    libgl1 libmtdev1t64 libhidapi-hidraw0 xclip \
    libegl1 libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
    libxcb-render-util0 libxcb-shape0 libxcb-xkb1
```

- `python3` + `python3-venv`: Debian 13 má Python 3.13 (vývoj probíhá na 3.13.5). `python3-venv` na čerstvém
  MX Linuxu 25.1 **chybí** (bez něj není `ensurepip`/pip a `install.sh` nevytvoří venv) – nevynechávej ho.
- `python3-dev` (hlavičky `Python.h`): **povinný** – závislost Controlleru 2.3.0 `pyquicklz` nemá wheel pro
  Python 3.13 a pip ji sestavuje ze zdrojů (bez `python3-dev` skončí chybou překladače `Python.h: No such file`).
  `install.sh` to zkontroluje předem.
- `libgl1`: okno Controlleru (Kivy). Ostatní Kivy knihovny (SDL2 …) jsou přibalené v pip balíčku.
- `libmtdev1t64`, `xclip`: doporučené (bez nich jen varování v logu / nefunkční schránka),
  `libhidapi-hidraw0`: jen pro USB pendant WHB04.
- `libegl1`, `libxcb-*`, `libxkbcommon-x11-0`: jen pro desktopové PyQt6 GUI (`main.py`).
  Bez GUI je můžeš vynechat a instalovat s `--no-gui`.

`deploy/install.sh --check` (krok 6) vypíše přesně to, co na daném stroji chybí, včetně řádku `sudo apt install …`.

## 2. Stažení repozitáře

```bash
mkdir -p ~/Documents/CarveraPCB
git clone -b feature/web-hub https://github.com/marekhanus1/CarveraPCBWorkflow.git \
    ~/Documents/CarveraPCB/CarveraPCBWorkflow
cd ~/Documents/CarveraPCB/CarveraPCBWorkflow
git log -1 --oneline        # pro kontrolu: poslední commit větve feature/web-hub
```

Cesta je stejná jako na vývojovém notebooku (dokumentace ji používá v příkladech), ale funguje jakákoli
cesta **bez mezer a diakritiky** (např. `~/CarveraPCBWorkflow`); `install.sh --autostart` / `--systemd`
cesty přepíše na skutečné umístění. Všechny další příkazy spouštěj z tohoto adresáře.

## 3. pcb2gcode

Potřeba jen pro PCB joby (Gerber → G-code); obecné G-code joby fungují i bez něj.
**Debian 13 balíček `pcb2gcode` nemá** (`apt-cache policy pcb2gcode` nic nenajde), proto ze zdrojů.
Na vývojovém notebooku (Debian 13, Boost 1.83, GEOS 3.13, gerbv 2.10) běží `pcb2gcode 3.0.4`,
přesně commit `4004ea18` (= `v3.0.4-20-g4004ea18`). Postup ověřený na čerstvém MX Linuxu 25.1 (Debian 13 trixie):

Balíčky (na čerstvém MX Linuxu 25.1 jsou `build-essential`, `git`, `curl` už nainstalované; tento řádek
pokrývá i Python z kroku 1):

```bash
sudo apt update && sudo apt install python3-venv python3-dev cmake pkgconf libboost-program-options-dev \
    gerbv libgtk2.0-dev librsvg2-dev libgeos-dev libgeos++-dev
# jinde navíc: sudo apt install build-essential git
```

- `libgeos-dev` dodává `geos-config` (zapne podporu GEOS), `libgeos++-dev` C++ hlavičky
  (`geos/operation/buffer/BufferOp.h` …) – **samotné `libgeos-dev` nestačí**, překlad pak selže.
- Balíček `libgerbv-dev` v Debianu 13 není – `gerbv` dodává `libgerbv` včetně `libgerbv.pc`.
- `libboost-test-dev` je potřeba jen pro sestavení testů pcb2gcode (níže vypnuté `-DBUILD_TESTING=OFF`).

**Oprava `libgerbv.pc` (Debian 13 trixie / MX 25.1):** `/usr/lib/x86_64-linux-gnu/pkgconfig/libgerbv.pc` má
prázdné pole `Version:`, takže `cmake` odmítne požadavek `libgerbv>=2.1.0`. Bez sudo – opravená kopie
v `~/src/pkgconfig-fix` s verzí z balíčku `gerbv` (např. `2.10.0`), kterou `cmake` dostane přes `PKG_CONFIG_PATH`:

```bash
mkdir -p ~/src/pkgconfig-fix && sed "s/^Version:.*/Version: $(dpkg-query -W -f='${Version}' gerbv | sed 's/^[0-9]*://; s/-.*//')/" \
    /usr/lib/x86_64-linux-gnu/pkgconfig/libgerbv.pc > ~/src/pkgconfig-fix/libgerbv.pc
grep '^Version' ~/src/pkgconfig-fix/libgerbv.pc   # musí ukázat např. Version: 2.10.0
```

(Pokud tam `Version:` vyplněné je, kopie nevadí – je stejná.) Sestavení (doporučeno, bez sudo, do `~/.local`):

```bash
git clone https://github.com/pcb2gcode/pcb2gcode.git ~/src/pcb2gcode
cd ~/src/pcb2gcode && git checkout 4004ea18 && rm -rf build && \
    PKG_CONFIG_PATH=$HOME/src/pkgconfig-fix cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_TESTING=OFF -DPCB2GCODE_COMPILE_WARNING_AS_ERROR=OFF -DCMAKE_INSTALL_PREFIX=$HOME/.local && \
    cmake --build build -j4 && cmake --install build      # -> ~/.local/bin/pcb2gcode
~/.local/bin/pcb2gcode --version                         # první řádek musí být 3.0.4
cd ~/Documents/CarveraPCB/CarveraPCBWorkflow
```

- `4004ea18` je ověřená verze; čistý tag `v3.0.4` by měl fungovat taky – ověř.
- `-DBUILD_TESTING=OFF`: bez testů pcb2gcode (jinak je potřeba `libboost-test-dev` / unit_test_framework).
- `-DPCB2GCODE_COMPILE_WARNING_AS_ERROR=OFF`: GCC v trixie hlásí falešné `maybe-uninitialized` z Boost.Geometry
  ve `wkt_to_svg.cpp`, které by s `-Werror` zastavilo překlad.
- Pokud `cmake` hlásí chybějící balíček, doinstaluj odpovídající `…-dev` a zopakuj (`rm -rf build` vyčistí
  výsledky předchozího pokusu).

**Varianta do `/usr/local`** (pak je `pcb2gcode` v `PATH` všude a `PCB2GCODE` v conf netřeba): stejný `cmake`
bez `-DCMAKE_INSTALL_PREFIX=$HOME/.local` a místo `cmake --install build` spusť `sudo cmake --install build`
(→ `/usr/local/bin/pcb2gcode`).

**Po instalaci do `~/.local`:** web `~/.local/bin` v `PATH` nenajde: user manager systemd `--user` ho v `PATH` nemá a v přihlašovací
relaci je jen tehdy, když adresář existoval už při přihlášení. Proto zadej plnou cestu do
`deploy/carvera-web.conf` (načte ji `deploy/common.sh` přes `set -a` i systemd jednotka přes
`EnvironmentFile`; hodnota musí být absolutní, bez `$HOME` a bez uvozovek; soubor vznikne v kroku 6
z `carvera-web.conf.example`):

```bash
echo 'PCB2GCODE=/home/<uživatel>/.local/bin/pcb2gcode' >> deploy/carvera-web.conf
```

`deploy/install.sh --check` hledá pcb2gcode stejně jako hub: `PCB2GCODE` z `deploy/carvera-web.conf`
(soubor jen čte, nespouští), jinak z prostředí, jinak `pcb2gcode` v `PATH`; vypíše, odkud ho vzal.
Hodnota v conf má přednost i před `PCB2GCODE` z prostředí.

## 4. Přístup k sériovému portu (dialout)

Carvera AIR se hlásí jako `/dev/ttyUSB0` (převodník CH340) s právy `root:dialout`.

```bash
id -nG | grep -qw dialout && echo "OK – už jsi v dialout" || sudo usermod -aG dialout "$USER"
```

Po přidání do skupiny se **odhlas a znovu přihlas** (nebo restartuj) – jinak to běžící relace neví.
`deploy/install.sh --check` to pozná („je v dialout, ale tato relace o tom ještě neví“).

Pokud se po připojení kabelu `/dev/ttyUSB0` vůbec neobjeví: `sudo dmesg | grep -i -e ch34 -e brltty`.
Na některých distribucích převodník CH340 zabere služba `brltty` (Braillův řádek) – pokud ji
nepoužíváš, `sudo apt remove brltty` (jestli se to týká MX Linuxu, ověř).

## 5. Zálohy a starý Controller

Na notebooku nejspíš běží starší samostatný **Carvera Controller 2.1.0** (AppImage nebo .deb) a stroj
má firmware **2.1.0c**.

### Kde Controller ukládá nastavení

Ověřeno ve zdrojích Controlleru 2.3.0: nastavení je v Kivy konfiguraci **`~/.kivy/config.ini`**
(přesněji `$KIVY_HOME/config.ini`, bez `KIVY_HOME` tedy `~/.kivy`), sekce `[carvera]` – mimo jiné
poslední spojení (`address`, `last_connection_method`, `usb_device_id`, `usb_serial`),
`auto_reconnect_enabled` (výchozí zapnuto) a `reconnect_method` (výchozí **`wifi`**) – viz
[automatické připojení po startu](#automatické-připojení-ke-stroji-po-startu-reconnect_method). Do `~/.kivy/` patří i logy Kivy (`~/.kivy/logs`),
nastavení probe (`~/.kivy/*-settings.json`) a seznam podložek (`beds.json`) – tyto soubory Controller
2.3.0 bere vždy z `~/.kivy`. Starý Controller 2.1.0 je také Kivy aplikace a podle všeho používá **tentýž**
`~/.kivy/config.ini` (ověř: `ls -la ~/.kivy` – změní se čas souboru po zavření starého Controlleru).
Oba tedy sdílejí nastavení a nový Controller do něj může přidat klíče. Proto nejdřív záloha:

```bash
cp -a ~/.kivy ~/.kivy.zaloha-$(date +%F)
```

### Záloha konfigurace stroje (`config.txt`)

Ještě ve **starém** Controlleru stáhni ze stroje `config.txt` (soubor na SD kartě stroje, správce
souborů v Controlleru; přesný postup ověř v Controlleru) a ulož ho mimo notebook. Je potřeba hlavně
před pozdějším upgradem firmwaru (krok 12).

### Zavřít starý Controller a vypnout jeho autostart

1. Zavři okno starého Controlleru. Jeho AppImage z plochy (`carveracontroller-community-2.1.0-x86_64.appimage`)
   později přesune `deploy/install.sh --move-old-controller` (krok 9) – nic nemaže.
2. Vypni jeho automatický start: v MX Linuxu (Xfce) *Nastavení → Relace a spouštění (Session and
   Startup) → Automatické spouštění aplikací* – odškrtni Carvera Controller. Ručně: najdi soubor
   `grep -il carvera ~/.config/autostart/*.desktop` a do sekce `[Desktop Entry]` přidej řádek
   `Hidden=true` (nebo soubor přesuň jinam). **Neodinstalovávej ho** – je to cesta zpět (krok 13).
3. Kontrola, že nic nedrží port: `deploy/install.sh --check` (sekce „Běžící Controller / hub“ a
   „Sériový port“; skript port neotevírá, jen se dívá do `/proc`).

## 6. Instalace (`deploy/install.sh`)

```bash
deploy/install.sh --check     # jen kontrola, nic nemění; exit 1 = něco povinného chybí
deploy/install.sh             # instalace
```

`install.sh` (idempotentní, lze spouštět opakovaně – když skončí chybou, např. selže `pip` bez internetu nebo
chybí `python3-dev`, oprav příčinu a spusť ho znovu):

- vytvoří `carvera_web/.venv` (Controller 2.3.0 + aiohttp) a `.venv` (pcbcam + PyQt6 GUI + pytest)
  a nainstaluje do nich balíčky v **přesných verzích** ověřených na vývojovém notebooku
  (`deploy/constraints-web.txt`, `deploy/constraints-gui.txt`; potřebuje internet),
- vytvoří `deploy/carvera-web.conf` z `carvera-web.conf.example`, jen pokud chybí (jinak ho nemění),
- obnoví `tool_library.json` z gitu, jen pokud chybí (obojí ještě před `pip`, takže to vznikne i při jeho selhání),
- před `pip` ověří `python3-dev` (`Python.h`, kvůli sestavení `pyquicklz`) – bez něj skončí srozumitelnou chybou,
- zkontroluje pcb2gcode, skupinu dialout, systémové knihovny, běžící starý Controller a jeho autostart,
- **nikdy** nespouští launcher ani Controller, nesahá na `/dev/ttyUSB*` a nepoužívá `sudo`
  (chybějící systémové balíčky vypíše jako `sudo apt install …`).

Volby: `--no-gui` (bez `.venv` pro desktopové GUI), `--autostart`, `--desktop`, `--move-old-controller`
(krok 9), `--systemd` (jen když systém běží se systemd; pro GNOME, viz `deploy/README.md`). Rozbitý venv (např. zkopírovaný z jiného stroje) skript nemaže – řekne,
co smazat.

Volitelně testy (nepotřebují stroj ani GUI; web testy s dočasným `KIVY_HOME`, aby se nesahalo na `~/.kivy`):

```bash
.venv/bin/python -m pytest tests -q
KIVY_HOME=$(mktemp -d) carvera_web/.venv/bin/python -m pytest carvera_web/tests -q
```

## 7. První spuštění

Starý Controller musí být zavřený (krok 5). Stroj zapni a připoj USB. Pak z terminálu v grafické relaci:

```bash
deploy/carvera-web-start.sh
```

Co čekat:

- Na systému se sysvinit skript vypíše „systemd neběží jako init … pracuji přímo s procesem (PID soubor)“
  – to je v pořádku (se systemd jako init se použije `systemctl --user`, pokud je jednotka nainstalovaná). Spustí launcher na pozadí (`setsid nohup`, výstup do
  `carvera_web/logs/launcher.out`) a počká, až web odpoví: `běží: PID …, http://127.0.0.1:8765`.
- Otevře se **normální okno Controlleru 2.3.0**. Při prvním spuštění se připoj v Controlleru ručně
  (USB, `/dev/ttyUSB0`) a hned nastav automatické připojení přes USB (níže) – jinak se Controller po
  autostartu / restartu ke stroji sám nepřipojí.
- Všechno ovládání stroje dál děláš **v okně Controlleru**. Zavření okna Controlleru ukončí i web.
- Nejde to? `tail -n 50 carvera_web/logs/launcher.out` a `carvera_web/logs/carvera_web.log`.
  „python launcheru … neexistuje“ = nedoběhl krok 6. „není dostupná grafická relace“ = spouštíš
  mimo plochu (např. přes SSH bez přihlášeného uživatele na notebooku). Tip k SSH: jméno uživatele
  rozlišuje velikost písmen (např. `Trilab`, ne `trilab`).

### Automatické připojení ke stroji po startu (`reconnect_method`)

Ověřeno ve zdrojích Controlleru 2.3.0 (`carveracontroller/controller_config.json`, `main.py`): po startu
aplikace se Controller sám připojí, jen když `auto_reconnect_enabled` je zapnuté (výchozí ano), a to
metodou z **`reconnect_method`** – platné hodnoty jsou jen **`wifi`** (výchozí!) a **`usb`**. Poslední
použitá metoda (`last_connection_method`) platí jen pro tlačítko Reconnect / opětovné připojení po výpadku,
**ne pro start aplikace**. Pro USB navíc musí být zapamatovaný převodník stroje (`usb_device_id` = VID:PID,
u CH340 typicky `1A86:7523`, + `usb_serial`) – Controller ho uloží sám při prvním ručním připojení přes USB;
bez něj zapíše do logu „Startup USB auto-connect skipped“ a nepřipojí se.

Nastavení v okně Controlleru: menu (☰) → **Settings** (ozubené kolo) → panel **Controller**:

- **Auto-Reconnection** = zapnuto (`auto_reconnect_enabled = 1`),
- **Preferred reconnection method** = **usb** (`reconnect_method = usb`),
- (volitelně) **Reconnection Wait Time** / **Reconnection Attempts** – čekání a počet pokusů po výpadku.

Výsledek je v `~/.kivy/config.ini`, sekce `[carvera]`. `deploy/install.sh --check` ho jen čte a vypíše
(`reconnect_method = usb` = OK, jinak varování); soubor nikdy nemění.

Web: na notebooku otevři **http://localhost:8765** a klikni **Povolit notifikace** (odemkne i zvuk).
Ověření:

- záložka **Stav**: stroj připojený a jeho stav (`Idle` …) odpovídá tomu, co ukazuje Controller,
- „Nahlásit problém“ funguje (vznikne složka v `carvera_web/bugreports/`) – lze smazat.

Zkušební nahrání souboru na SD kartu stroje dělej **jen když chceš**: web nahraje soubor do
`/sd/gcodes` a vybere ho v Controlleru; úlohu spouštíš vždy ty v Controlleru. Upload web dovolí jen
když je stroj připojený, v Idle a nic neběží.

## 8. Web z telefonu v LAN

Výchozí je jen tento notebook (`127.0.0.1`). Pro přístup z telefonu uprav `deploy/carvera-web.conf`:

```bash
CARVERA_WEB_PORT=8765
CARVERA_WEB_HOST=0.0.0.0
# volitelně další jména v hlavičce Host (čárkami), např. jméno notebooku v LAN:
#CARVERA_WEB_ALLOW_HOSTS=dilna.local
```

Pak `deploy/carvera-web-restart.sh` a na telefonu `http://<IP notebooku>:8765` (IP: `hostname -I`).
Web přijme jen požadavky s hlavičkou `Host` = localhost, vlastní IP adresy a hostname notebooku a jména
z `CARVERA_WEB_ALLOW_HOSTS` (ochrana proti DNS rebinding), měnící požadavky navíc vyžadují CSRF token
stránky. **Web nemá přihlášení** – kdokoli v síti může nahrávat joby a posílat soubory do Carvery;
používej jen v důvěryhodné síti. Systémové notifikace fungují jen na `http://localhost`; na telefonu
přes HTTP jen banner + zvuk, dokud je stránka otevřená. Pokud je zapnutý firewall (MX Linux má `gufw`/`ufw`
– ověř `sudo ufw status`), povol port jen z domácí sítě, např.
`sudo ufw allow from 192.168.1.0/24 to any port 8765 proto tcp` (rozsah uprav podle své sítě).

### Vzdálený přístup přes relay (volitelné)

Místo otevírání LAN jde hub zpřístupnit přes relay server (samostatný projekt s přihlášením a HTTPS):
hub sám otevře **odchozí** spojení, na notebooku se nic nového neotevírá a bind zůstává `127.0.0.1`
(s relay LAN bind nedoporučuji). Výchozí vypnuto (`CARVERA_WEB_UPLINK=0`). Token do souboru `chmod 600`,
klíče `CARVERA_WEB_UPLINK*` do `deploy/carvera-web.conf`, restart jen přes `deploy/carvera-web-restart.sh`,
když stroj nic nedělá – postup, kontrola (`/api/health`, `uplink connected` v logu) a vypnutí v
[`deploy/README.md`](README.md#vzdálený-přístup-přes-relay-uplink).

## 9. Automatický start po přihlášení a ikony na ploše

Až první spuštění funguje (a Controller má `reconnect_method = usb`, krok 7):

```bash
deploy/install.sh --autostart --desktop --move-old-controller
```

- `--autostart` – `~/.config/autostart/carvera-web.desktop` → `deploy/carvera-web-start.sh --autostart`
  (Xfce ho ukáže v *Nastavení → Relace a spouštění → Automatické spouštění aplikací* jako
  „Carvera HUB (automatický start)“).
- `--desktop` – tři ikony na plochu (`xdg-user-dir DESKTOP`, jinak `~/Desktop`) a do menu aplikací
  (`~/.local/share/applications`, kategorie Příslušenství / Utility); viz níže.
- `--move-old-controller` – přesune AppImage starého Controlleru z plochy (viz níže).

`install.sh` cesty v `Exec=` / `Icon=` přepíše na skutečné umístění repozitáře (šablony v `deploy/` mají
cestu vývojového notebooku) a nic nespouští. Lze ho spustit opakovaně.

### Proč XDG autostart, ne systemd jednotka

Hub je **GUI aplikace** (okno Controlleru, Kivy) a musí běžet v přihlášené grafické relaci. Xfce
(MX Linux, lightdm) – na rozdíl od GNOME – standardně **neaktivuje `graphical-session.target`** systemd user manageru,
takže jednotka s `WantedBy=/After=graphical-session.target` by se po přihlášení vůbec nespustila
a `DISPLAY`/`XAUTHORITY` by user manager znal jen díky skriptům relace. XDG autostart spouští samo Xfce
uvnitř relace (s jejím `DISPLAY`), funguje se systemd i bez něj a je to stejná cesta jako ruční
`deploy/carvera-web-start.sh` (PID soubor), se kterou hub na tomto notebooku už běží. `start.sh --autostart`:

- zapisuje do `carvera_web/logs/autostart.log` (při přihlášení není terminál),
- počká 3 s (`CARVERA_WEB_AUTOSTART_DELAY`) a pak až 60 s (`CARVERA_WEB_DISPLAY_WAIT`), než je X displej
  připravený (`/tmp/.X11-unix/X<n>`),
- je idempotentní: když hub už běží, druhou instanci nespustí; souběžné starty (autostart + kliknutí na
  ikonu) se řadí přes zámek `carvera_web/run/launcher.pid.startlock`,
- při chybě ukáže notifikaci „Carvera HUB se nespustil“ s cestou k logu.

Automatický restart po pádu (jen systemd jednotka) tu není – nahrazuje ho ikona „Carvera HUB“ /
„Carvera HUB – restartovat“. **systemd varianta** (`deploy/install.sh --systemd`) zůstává pro GNOME
(viz `deploy/README.md`); použij vždy jen **jednu** variantu, `install.sh` kombinaci odmítne.

### Ikony na ploše

| Ikona | Co udělá |
|---|---|
| **Carvera HUB** | když hub neběží, spustí ho (`carvera-web-start.sh`, okno s průběhem) a otevře web v prohlížeči; když běží, jen otevře web. Když hub běží, ale web neodpovídá (zamrzlý Controller), poradí ikonu restart. |
| **Carvera HUB – restartovat** | bezpečný restart (`carvera-web-restart.sh`) s výsledkem v okně – hlavně když **Controller zamrzne** (níže). Když hub neběží, jen ho spustí. |
| **Carvera HUB – zastavit** | bezpečné zastavení (`carvera-web-stop.sh`), stejné dotazy jako restart. |

Okna ukazuje `deploy/carvera-web-gui.sh` (zenity, na MX Linuxu `yad`, nouzově `notify-send` / `xmessage`),
bez terminálu. Akce zapisuje do `carvera_web/logs/gui.log`; naráz běží jen jedna (druhé kliknutí ohlásí
„ještě probíhá“). Adresu, kterou ikona otevře, mění `CARVERA_WEB_OPEN_URL` v `deploy/carvera-web.conf`
(výchozí `http://localhost:8765`; připraveno pro budoucí hlavní server platformy jinde).

Xfce 4.18+ spouští ikony z plochy jen „důvěryhodné“: `install.sh` jim nastaví spustitelný bit
a `gio set … metadata::xfce-exe-checksum` (SHA-256 souboru). Když se to nepovede (např. instalace přes SSH
bez relace), Xfce se při prvním dvojkliku zeptá – zvol **Označit jako spustitelné** (Mark executable),
nebo spusť `deploy/install.sh --desktop` znovu z terminálu na ploše.

### Starý Controller 2.1.0 z plochy

`--move-old-controller` přesune `carvera*controller*.AppImage` z plochy do **`~/Applications/carvera-old/`**
a vypíše kam. **Nic nemaže** a nic nepřepisuje (když cíl existuje, soubor nechá na ploše); běžící AppImage
nepřesune; upozorní na zástupce v menu / autostartu, které ukazují na starou cestu. Bez té volby se nic
nepřesouvá (`--check` jen hlásí, že na ploše je).

Nouzové spuštění starého Controlleru – **nikdy současně s hubem** (USB port smí mít jen jeden program):
ikona **Carvera HUB – zastavit** (nebo `deploy/carvera-web-stop.sh`), pak dvojklik na
`~/Applications/carvera-old/carveracontroller-community-2.1.0-x86_64.appimage` ve správci souborů. Po
zavření starého Controlleru zase ikona **Carvera HUB**. Zpět na plochu:
`mv ~/Applications/carvera-old/*.appimage "$(xdg-user-dir DESKTOP)"/`.

MX Linux umí bootovat se **sysvinit i se systemd**. Skripty `deploy/carvera-web-*.sh` rozdíl poznají samy
(`/run/systemd/system`); XDG autostart a ikony fungují v obou případech (PID soubor
`carvera_web/run/launcher.pid`).

## 10. Každodenní provoz, restart, aktualizace

```bash
deploy/carvera-web-start.sh             # spustí, pokud neběží
deploy/carvera-web-stop.sh              # bezpečné zastavení
deploy/carvera-web-restart.sh           # bezpečný restart
deploy/carvera-web-restart.sh --dry-run # jen kontrola, co by se stalo
```

Stop i restart se nejdřív zeptají webu na stav stroje a **odmítnou** (exit 2), když běží úloha, stroj
není v Idle / Alarm / Sleep (např. čeká na výměnu nástroje), probíhá přenos souboru nebo generování
G-code; exit 3, když stav nejde ověřit. `--force` jen vědomě – Controller ztratí spojení se strojem.
Totéž bez terminálu dělají ikony na ploše (krok 9).

### Controller zamrzl – ikona „Carvera HUB – restartovat“

1. Dvojklik na **Carvera HUB – restartovat**. Okno s průběhem (restart trvá až ~2 min).
2. Výsledek:
   - **„Carvera HUB byl restartován“** (exit 0) – otevře se nové okno Controlleru; s `reconnect_method = usb`
     se sám připojí ke stroji (jinak připoj ručně).
   - **„Restart ODMÍTNUT – stroj právě pracuje“** (exit 2) – běží úloha / pauza / výměna nástroje / přenos
     souboru / generování G-code (důvody jsou v okně). Vynutit to tady **nejde**: počkej, až stroj skončí
     (Idle), a zkus to znovu.
   - **„Stav stroje nelze ověřit – Controller nejspíš ZAMRZL“** (exit 3) – web neodpovídá nebo hlásí
     zastaralý stav (typické pro zamrzlý Controller). Okno nabídne **Zrušit** (výchozí) a **Vynutit restart**.
     **Podívej se na stroj**: vynutit je bezpečné jen tehdy, když neběží úloha, vřeteno stojí, osy se
     nehýbou a stroj nečeká na výměnu nástroje. Pak **Vynutit restart** = `carvera-web-restart.sh --force`
     (SIGINT → SIGTERM → SIGKILL a nový start). Když stroj pracuje, zvol **Zrušit** a počkej.
     Kliknutí na „Vynutit restart“ je výslovný souhlas obsluhy u stroje s `--force` (pravidlo projektu:
     `--force` nikdy bez souhlasu uživatele); bez okna s dotazem (jen `notify-send`) se `--force` nepoužije nikdy.
   - jiná chyba (exit 1 / 4) – okno s koncem výstupu a cestou k `carvera_web/logs/gui.log`.
3. Když nepomůže nic: `tail -n 50 carvera_web/logs/gui.log carvera_web/logs/launcher.out` a
   `deploy/carvera-web-restart.sh --dry-run` v terminálu.

Stejně se chová **Carvera HUB – zastavit** (místo „Vynutit restart“ je „Vynutit zastavení“).

**Aktualizace** (nová verze z GitHubu):

```bash
cd ~/Documents/CarveraPCB/CarveraPCBWorkflow
git status                       # tool_library.json mění web (knihovna nástrojů) – je v gitu!
cp tool_library.json ~/tool_library.zaloha-$(date +%F).json
git pull                         # při konfliktu s tool_library.json: git stash; git pull; git stash pop
deploy/install.sh                # doinstaluje případně změněné verze balíčků
deploy/carvera-web-restart.sh    # odmítne, dokud stroj pracuje – zkus znovu, až bude Idle
```

## 11. Logy a hlášení chyb

```bash
tail -f carvera_web/logs/carvera_web.log   # web + Controller + Kivy (rotace 5 × 2 MB)
less carvera_web/logs/launcher.out         # výstup při startu přes carvera-web-start.sh
ls ~/.kivy/logs                            # vlastní logy Kivy / Controlleru
```

**Nahlásit problém** (tlačítko v hlavičce webu) vytvoří `carvera_web/bugreports/<RRRRMMDD-HHMMSS>-<název>/`
(popis, verze, stav ~15 min zpět, sériová linka, log, volitelně soubory jobu). Na tomto notebooku
Claude Code není: složku zabal a přenes na vývojový notebook do stejného místa v repozitáři:

```bash
tar czf ~/bugreport.tgz -C carvera_web/bugreports <RRRRMMDD-HHMMSS>-<název>
```

Tam řekni Claudovi „oprav bugreport `<název>`“; opravu pak stáhneš podle kroku 10.

## 12. Firmware stroje

Doporučené pořadí: **nejdřív Controller, potom firmware**. Hub s Controllerem 2.3.0 nejdřív provozuj
s dosavadním firmwarem **2.1.0c**, upgrade firmwaru (cíl Community **2.3.1c** – s ním je hub odzkoušený
v simulátoru) až později:

- Před upgradem firmwaru zálohuj `config.txt` stroje (krok 5).
- Firmware 2.2.0c a novější **odmítne spustit úlohu na nezhomovaném stroji**.
- **Auto Ext. Out** (`M331.3`, odsávání se zapíná s frézou) potřebuje firmware **≥ 2.2.0c**; firmware
  2.1.0c řádek ignoruje. Volba je u nového jobu výchozí zapnutá; na 2.1.0c ji můžeš vypnout.
- Zprávy **`M118`** před výměnou nástroje (název nástroje v konzoli Controlleru) mají podle zdrojů
  firmwaru fungovat i na 2.1.0c, ale ověřené jsou jen v simulátoru s 2.3.1c – **na skutečném stroji
  s 2.1.0c otestuj** (např. malý PCB job, sleduj konzoli Controlleru před výměnou nástroje). Kdyby
  dělaly potíže, generování je umí vypnout (`--no-m118` v CLI `pcbcam`; volbu ve webu ověř).

## 13. Odinstalace / návrat ke starému Controlleru

```bash
cd ~/Documents/CarveraPCB/CarveraPCBWorkflow
deploy/carvera-web-stop.sh                       # (nebo zavři okno Controlleru)
rm -f ~/.config/autostart/carvera-web.desktop    # autostart hubu
rm -f "$(xdg-user-dir DESKTOP)"/carvera-hub*.desktop ~/.local/share/applications/carvera-hub*.desktop  # ikony
# jen při --systemd: systemctl --user disable carvera-web.service; rm ~/.config/systemd/user/carvera-web.service
```

Volitelně vrať původní nastavení Controlleru ze zálohy:

```bash
mv ~/.kivy ~/.kivy.hub-$(date +%F)
cp -a ~/.kivy.zaloha-RRRR-MM-DD ~/.kivy
```

Pak vrať AppImage starého Controlleru na plochu (`mv ~/Applications/carvera-old/*.appimage "$(xdg-user-dir DESKTOP)"/`,
krok 9), případně znovu povol jeho autostart (odstraň `Hidden=true`, krok 5) a spusť ho. Pokud už byl
mezitím upgradovaný firmware, ověř, že ho starý Controller 2.1.0 podporuje. Repozitář (venvy jsou uvnitř)
lze smazat celý; `pcb2gcode` odstraníš `xargs rm < ~/src/pcb2gcode/build/install_manifest.txt` (varianta `/usr/local` přes `sudo xargs rm …`).
