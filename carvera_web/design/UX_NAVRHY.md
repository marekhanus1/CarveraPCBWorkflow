# UX návrhy – webový hub Carvera

Cíl: běžná cesta „export z KiCadu → G-code na SD kartě Carvery“ má být co nejkratší a bez rozhodování. Pokročilé
volby (parametry izolace, panel, oboustranná deska, knihovna nástrojů) zůstávají dostupné, ale začátečníkovi nepřekážejí
(progressive disclosure: sbalené sekce, „Podrobnosti pro pokročilé“). Metodika: v iteraci 1 prošli aplikaci čtyři
revizoři (ST, JQ, JA, LH), v iteraci 2 další tři (KA, FT, ER), vždy ve **fake režimu** (`carvera_web.fake_server`,
desktop / tablet 768×1024 / mobil 320–390 px). Nic se neposílalo na skutečný stroj. Nálezy jsou doložené
screenshoty a odkazy do kódu a dokument se doplňuje po iteracích. **Pravidlo: web stroj neovládá.** Všechny návrhy jen informují (výměnu nástroje, start, pauzu, Ext Out
ani work origin ovládá jen Controller). Jediná akce se strojem zůstává nahrání souboru na SD.

**Legenda**

- Priorita: **P1** = blokuje nebo vážně zdržuje běžnou práci, případně vede k chybnému výsledku · **P2** = výrazně zlepší
  práci nebo srozumitelnost · **P3** = drobnost, kosmetika.
- Náročnost: **S** = hodiny, jen frontend nebo text · **M** = den až dva, frontend i backend · **L** = větší přestavba,
  infrastruktura.
- Stav návrhu: **nový** · **v implementaci** · **implementováno – čeká na validaci** · **částečně implementováno**
  (část návrhu je hotová, zbytek nový; co přesně, říká pole Stav) · **ověřeno částečně** (validace v prohlížeči prošla
  jen zčásti; pole Stav říká, co chybí nebo co vyžaduje ruční kontrolu) · **✅ ověřeno v prohlížeči** · **sloučeno** (návrh
  je součástí jiného, viz odkaz). Když se do už rozpracovaného návrhu sloučí nová položka, pole Stav uvádí stav
  původní části a stav doplňku zvlášť.
- ID zachovávají předponu revizora: **ST** = Stav a rámec aplikace, **JQ** = Joby (běžná cesta), **JA** = Joby
  (pokročilé), **LH** = Nástroje, Kalkulačka, Historie, Chyby a nápady; iterace 2: **KA** = konzistence a
  přístupnost, **FT** = první použití a návratové cesty, **ER** = chybové a hraniční stavy; **VAL** = nové nálezy
  z validace implementace v prohlížeči.
- Screenshoty jsou v `ux_screens/`. Pozor: čísla v názvech souborů neodpovídají ID návrhů (např. `JQ-08-…png` patří
  k návrhu JQ-17, `ER-04-…png` k návrhu ER-06, `KA-11-…png` k návrhu KA-15).

## Spolupráce

- Návrhy a jejich validaci vede **výzkumná session** a jejím výstupem je tento soubor.
- Implementaci dělá session **„Implementace UX vylepšení webového hubu“**. Její průběh je v
  `carvera_web/design/UX_IMPLEMENTACE.md`.
- Hotová položka má stav „implementováno – čeká na validaci“. Na **✅ ověřeno v prohlížeči** se změní až po
  úspěšné validaci v Claude in Chrome.

---

## 1. TOP návrhy

Seřazeno podle priority, potom podle dopadu na hlavní průchod „KiCad ZIP → G-code na SD“ (import → kontrola →
generování → odeslání), potom od nejnižší náročnosti. Aktualizováno po validaci kola 1: položky ✅ ověřené
v prohlížeči z tabulky vypadly (seznam pod tabulkou), částečně ověřené zůstávají se zbývající prací.

| # | ID | Název | Oblast | P | Náročnost | Stav | Proč / co zbývá |
|---|----|-------|--------|---|-----------|------|------|
| 1 | ER-01 | Chyba „Vygenerovat G-code“ u tlačítka, ne 2600 px nahoře | Joby – běžná | P1 | S | nový | Po neúspěšném kliku uživatel nevidí nic a kliká znovu. |
| 2 | ER-06 | Chyba generování říká, kde ji opravit (krok 2/3/4 vs. KiCad) | Joby – běžná | P1 | S | nový | Každá chyba dnes posílá do KiCadu, i když jde o rozmístění nebo vrtáky ve webu. |
| 3 | ER-04 | Složka KiCad projektu se 3D modely neshodí import | Joby – běžná | P1 | S–M | částečně implementováno (pcbcam, čeká na validaci) | Výběr celé složky projektu skončí 413 a nic se neimportuje. Chybí napojení ve webu. |
| 4 | FT-02 | Návod k exportu z KiCadu v kroku 1 + ukázková deska | Joby – běžná | P1 | M | nový | Pravidla exportu zná jen README a validace. Uživatel se je dozví až po chybě. |
| 5 | JQ-04 | Po vygenerování i při návratu k hotovému jobu dát do popředí „Odeslat“ | Joby – běžná | P1 | M | ověřeno částečně | Souhrn hotový. Zbývá pořadí nástrojů (VAL-01) a Odeslat na mobilu 1055 px pod začátkem detailu (doplněk FT-06). |
| 6 | JQ-05 | Doplnění souboru nebo opakovaný import nevytvoří další desku [BUG] | Joby – běžná | P1 | M | nový | Doplněný soubor dnes vytvoří druhou neúplnou desku, stejný ZIP podruhé tichou kopii desky. |
| 7 | ER-05 | Neuložené rozmístění nesmí projít do generování [BUG] | Joby – pokročilé | P1 | S–M | nový | G-code vznikne pro starý cuprextit a deska se vyfrézuje jinde, než uživatel vidí. |
| 8 | FT-03 | Tlačítko Zpět (gesto zpět na Androidu) nesmí opustit hub [BUG] | Rámec | P1 | S | nový | Všude `replaceState`, takže Zpět z detailu jobu zavře aplikaci. |
| 9 | ST-04 | Karta výměny nástroje říká, co přesně udělat | Stav / globální | P1 | S | ověřeno částečně | Texty ✅. Větev „Zapnout pípání“ při zamčeném zvuku – ruční kontrola. |
| 10 | ST-02 | Upozornění na telefonu (výměna, konec, alarm) | Stav / globální | P1 | S (C) / M (A) / L (B) | částečně implementováno | Varianta C hotová, stav oprávnění – ruční kontrola (ST-10). Varianty A/B čekají na R1. |
| 11 | LH-06 | „Nastavit jako výchozí“ u nástroje, ukládat hned | Nástroje | P1 | S–M | nový | Neuložená volba výchozí role se tiše ztratí. |
| 12 | JA-01 | Srozumitelné otočení oboustranné desky + kontrola | Joby – pokročilé | P1 | M | nový | Popisek „osa X“ je zavádějící a špatné otočení kolíky nezastaví (zmetek). |
| 13 | LH-03 | Opotřebení od poslední výměny, ne podle období | Historie | P1 | M | nový | Na otázku „mám měnit frézu?“ dává stránka zavádějící číslo. |
| 14 | LH-05 | Přidání nástroje: typ + průměr, zbytek předvyplnit | Nástroje | P1 | M | nový | Formulář má 13 polí včetně interního ID ve formátu regexu. |
| 15 | LH-07 | Nástroje na mobilu jako karty | Nástroje | P1 | M | ověřeno částečně | Karty < 600 px fungují. Zbývá VAL-08 (nepopsané hodnoty) a VAL-09 (600–900 px). |
| 16 | VAL-01 | „Pořadí nástrojů“ v souhrnu podle skutečného programu | Joby – běžná | P2 | S | nový | Souhrn řadí podle čísla T, program jde T3 → T4 → T1 → T2. Uživatel podle toho chystá výměny. |
| 17 | VAL-02 | Mobil: po výběru / založení jobu posunout na detail | Joby – běžná | P2 | S | nový | Na 390 px po „Nový PCB job“ uživatel nevidí, že se něco stalo. |
| 18 | ER-02 | Zahozené soubory z importu ukázat s důvodem [BUG] | Joby – běžná | P2 | S | nový | „Soubory jsou mezi nepoužitými“, ale seznam nepoužitých chybí. |
| 19 | ER-03 | Prázdný (0 B) soubor = srozumitelná hláška [BUG] | Joby – běžná | P2 | S | nový | Dnes přijde nepravdivé „Chybí soubory (pole 'files').“ |
| 20 | JQ-09 | Česky názvy operací a stavů | Joby – běžná | P2 | S | ověřeno částečně | PCB job ✅. Zbývá G-code job (typy „VBit/Endmill/Drill“, hlavičky „TOOL/TOOLY“). |
| 21 | ER-07 | Deska na výšku, která se vejde po otočení o 90°, nesmí být odmítnutá [BUG] | pcbcam / Joby | P2 | S | implementováno – čeká na validaci | Deska 200 × 280 mm dnes nejde vyfrézovat vůbec. |
| 22 | JQ-12 | Seznam jobů – názvy kopií, stav „odesláno“, řazení, úklid | Joby – běžná | P2 | M | ověřeno částečně | Hotový jen název klonu. Zbývá čip „na SD“, filtry, řazení, úklid (R9). |
| 23 | VAL-08 | Karty knihovny bez nepopsaných hodnot | Nástroje | P2 | S | nový | V kartách „– –“ / „– 150“ vedle čísla T. |
| 24 | VAL-09 | Nástroje na 600–900 px: akce na obrazovce | Nástroje | P2 | S–M | nový | Na tabletu jsou Upravit/Smazat mimo obraz bez náznaku. |

**✅ Ověřeno v prohlížeči (validace kola 1), z TOP vyřazeno:** JQ-02 (vč. JQ-03, JA-02 a jádra FT-04), JQ-01 (+ JA-06),
ST-01, ST-07, LH-01, LH-08, JQ-07, JQ-15, JA-11, JQ-16 / ST-14 (původní část), ST-17. Mimo TOP zůstávají také JQ-14
(rozhodnutí R2), JQ-08, ER-08 (rozhodnutí R10), KA-01 a LH-02 (ověřeno částečně, zbývá gramatika).

---

## 2. Rychlé výhry (P1/P2, náročnost S)

Iterace 1:
- **ST-04** (P1) – karta výměny nástroje: název a typ nástroje, 3 kroky, „pípání“ jen při odemčeném zvuku.
  *ověřeno částečně – „Zapnout pípání“ ruční kontrola*
- **LH-01** (P1, bug) – chybu mazání nástroje neschovávat a dát do ní, co udělat. *✅ ověřeno*
- **ST-02 varianta C** (P1) – jedno tlačítko „Zapnout zvuk a upozornění“, `navigator.vibrate`, poctivá věta o http.
  *částečně implementováno (ST-10), stav oprávnění – ruční kontrola*
- **JQ-02 část (a)** (P1) – krok 5 přebírá stav kroku 1, chybějící obrys = „warn“. *✅ ověřeno*
- **JQ-01 část z JA-06** (P1) – u hlášky o B_Cu dvě skutečná tlačítka „Nepoužít zadní měď“ / „Zapnout oboustrannou
  desku“. *✅ ověřeno*
- **JQ-07** – zrušit modál s názvem (a sloučené JA-16: Enter v poli názvu). *✅ ověřeno*
- **JQ-09** – překlad operací, typů nástrojů a textu „pcb2gcode běží…“. *ověřeno částečně – zbývá G-code job*
- **JQ-10** – varování „jen PTH“ snížit na info.
- **JQ-15** – fit náhledu přes ResizeObserver. *✅ ověřeno*
- **JQ-16** – hlavička na 640–1024 px bez přetékání. *✅ ověřeno (původní část)*
- **JA-07** – oboustranná volba aktivní, rozměr cuprextitu inline.
- **JA-09** – text o work originu podle stavu (deska vs. cuprextit).
- **JA-11** – zoom kolečkem jen s Ctrl/⌘. *✅ ověřeno*
- **JA-12** – oboustranná deska: „1 ze 2 stran odesláno“, čipy odeslání, název na SD.
- **LH-02** – překlad chyby „Tool … is the default for ['isolation']“. *ověřeno částečně – „pro izolace“ → „pro izolaci“*
- **LH-10** – prázdný stav Historie.
- **LH-11 (a, c)** – pořadí v detailu položky (komentáře před stavem), toast po nahlášení.
- **ST-06, ST-07, ST-08, ST-09** – alarm česky, „Později“ si pamatovat, průběh v chipu mimo Stav, sjednotit „nástroj“.
  *ST-07 ✅ ověřeno, ST-09 částečně implementováno*

Iterace 2:
- **ER-01** (P1) – chyba z „Vygenerovat G-code“ inline pod tlačítkem (`role="alert"`), ne v banneru mimo obrazovku.
- **ER-06** (P1) – mapa `code` nálezu → krok, kde se chyba opravuje, s tlačítkem „Otevřít krok N“.
- **FT-03** (P1 mobil, bug) – `pushState` / `location.hash` pro uživatelskou navigaci, `replaceState` jen pro normalizaci.
- **ER-02** (bug) – ukázat zahozené soubory z `import_report.ignored` s důvodem.
- **ER-03** (bug) – 0B soubor: hláška `empty_file` místo „Chybí soubory (pole 'files')“, stará chyba importu pryč.
- **ER-07** (bug) – kontrola velikosti desky v obou orientacích, `board_too_large` v panelové cestě přeskočit.
  *implementováno – čeká na validaci*
- **ER-09 (1, 2)** – běžící čas generování, „můžeš odejít“, ohlášení konce generování na jiné stránce.
- **ER-11** – lidské texty chyb podle `err.code` („Job mezitím někdo smazal.“, ZIP v G-code jobu → PCB job).
- **FT-01** – karta „Jak se frézuje deska“ místo prázdného detailu jobu.
- **FT-06** (sloučeno do JQ-04) – u hotového jobu primární „Odeslat do Carvery“ v hlavičce, kroky sbalit.
- **FT-07** – hledání i podle autora a souboru, řazení „naposledy použité“, řádek „Pokračovat“.
- **FT-10** – „jako *Jméno* · [Nejsem to já]“ u Odeslat a Nový job, posledních 5 jmen v „Kdo jsi?“.
- **KA-04** (sloučeno do ST-09) – slovník job / úloha / odeslat do Carvery, drobeček „PCB a G-code joby“.
- **KA-06** (sloučeno do LH-14) – `confirmDialog` / `promptDialog` místo `confirm()` / `prompt()`.
- **KA-07, KA-08** – okraj polí ≥ 3 : 1, jeden vzhled fokusu, tmavší `--faint`.
- **KA-09, KA-11** – dotykové cíle 44 px na mobilu, pole 16 px proti zoomu na iPhonu.
- **KA-15 (c, d)** (sloučeno do JQ-16) – „Nový G-code job“ na 320 px bez přetékání, `scrollbar-gutter: stable`.

Validace kola 1 (vše nové, náročnost S):
- **VAL-01, VAL-02** (P2) – pořadí nástrojů podle programu; na mobilu po výběru jobu `scrollIntoView` na detail.
- **VAL-08** (P2) – v kartách knihovny skrýt nebo popsat Zanoření / Krok.
- **VAL-03, VAL-04, VAL-06, VAL-07, VAL-10 až VAL-13** (P3) – `scroll-margin-top`, texty oboustranné desky, šířka
  sloupce souborů, potvrzení odeslání ve viewportu, banner jen na své stránce, jedno zaokrouhlení „trvalo“, text po
  zavřeném promptu notifikací, kratší chip ve stavu Tool.

---

## 3. Bugy nalezené při revizi

| ID | Popis | Soubor:řádek | Stav |
|----|-------|--------------|------|
| JQ-02 | Krok 5 ukazuje „Připraveno ke generování“ a tlačítko je aktivní, i když krok 1 hlásí „! oprav“ / „! chybí“. Chybějící obrys = „✓ hotovo“, zpráva „✓ Přidána 1 deska“ i u nevyrobitelné desky. | `carvera_web/static/jobs-board.js:574-583` (větev `else` → „Připraveno ke generování.“), `jobs-board.js:540-541` | ✅ ověřeno v prohlížeči |
| JA-02 | Změna voleb (Auto Ext. Out, M118) nebo vrtáků po vygenerování: krok 5 zůstane „✓ hotovo“ a odeslat jde starý G-code (např. bez M331.3). Výběr se ukládá až při generování, takže se po odchodu z jobu ztratí. | `carvera_web/static/app.js:1478-1492`, `jobs-board.js:669`, `jobs-board.js:576-586` | sloučeno do JQ-02, ✅ ověřeno v prohlížeči |
| FT-04 | Volby v krocích 2 a 4 (nástroje, vrtáky, M118, Auto Ext. Out) se bez varování zahodí po F5, po přepnutí na jiný job a zpět nebo v jiném tabu. Rozmístění a oboustranná volba se přitom ukládají hned. | `jobs-board.js:669-671`, `app.js:1636` (`/generate` s výběrem), `jobs-board.js:650` (`/options`) | sloučeno do JQ-02; ukládání voleb ✅ ověřeno, pamatování rozbalených kroků nové |
| ER-05 | Neúspěšné uložení rozmístění (cuprextit 150 × 5000, výpadek, X/Y mimo ±2000): plátno kreslí novou hodnotu, krok 3 „✓ hotovo“ se starou, G-code vznikne se starým rozmístěním bez varování. `flush()` nikdo nevolá. | `carvera_web/static/layout-editor.js:446-466`, `:488-495`, `:571`; `app.js:1480-1492` | nový |
| JQ-05 | Doplnění chybějícího souboru přes „Přidat další desku“ vytvoří druhou desku („2 desky: test, test“). Soubory nejde přesouvat mezi deskami. | `carvera_web/static/jobs-board.js:163` a dál, `carvera_web/static/index.html:312` | nový |
| FT-03 | Tlačítko Zpět / gesto zpět na Androidu opustí hub: `showView` i `openJob` volají `history.replaceState` (`history.length` zůstane 2). Odkazy na Chyby a nápady historii přidávají, záložky a joby ne. Neznámý hash `#foo` zůstane v adrese. | `carvera_web/static/app.js:1165`, `app.js:1309`, `app.js:2393` | nový |
| ER-02 | Po nahrání obrázku nebo ZIPu bez Gerberů krok 1 píše „soubory jsou mezi nepoužitými“, sekce „Nepoužité soubory“ se ale neukáže: server soubory mimo `KEEP_UNASSIGNED_EXT` zahodí a frontend dá přednost prázdnému `unassigned` před `import_report.ignored`. | `carvera_web/static/jobs-board.js:182`, `:230`; `carvera_web/jobs.py:1433-1438` | nový |
| ER-03 | Prázdný (0 B) soubor → „✗ Chybí soubory (pole 'files').“ Server 0B soubory potichu přeskočí a pak hlásí, že nic nepřišlo. Pod tím zůstane stará chyba předchozího importu. | `carvera_web/server.py:284-288`, `:305` | nový |
| ER-07 | Deska 200 × 280 mm je odmítnutá jako větší než pracovní prostor, i když se vejde po otočení o 90°. Totéž s `placement.rot = 90` v panelové cestě (`board_too_large` není v `skip_codes`). | `pcbcam/validate.py:513-515`, `pcbcam/job.py:887` | implementováno – čeká na validaci |
| JQ-15 | Náhled dráhy po vygenerování je ~120 px uprostřed rámečku. Fit se počítá dřív, než má kontejner rozměr. | `carvera_web/static/preview.js` (inicializace view/fit) | ✅ ověřeno v prohlížeči |
| JA-11 | Kolečko myši nad náhledem zachytí scroll stránky a jen oddaluje (past). | `carvera_web/static/preview.js:90-92` | ✅ ověřeno v prohlížeči |
| JQ-16 | Tablet 768 px: `scrollWidth` 830 px, podnadpis se láme po slabikách, „Nahlásit problém“ je uříznuté. Aktivní job v seznamu se nenaroluje do zobrazení. | `carvera_web/static/style.css` (breakpointy hlavičky), `app.js:1046-1060` | ✅ ověřeno v prohlížeči (původní část) |
| ST-14 | Tablet 768 px: drobečková navigace „Carvera · přehled“ se láme do tří řádků (stejná příčina jako JQ-16). | `carvera_web/static/style.css:107`, `style.css:444` (crumb skrytý jen ≤ 720 px) | ✅ ověřeno v prohlížeči (s JQ-16) |
| KA-15c | Při 320 px přetéká tlačítko „Nový G-code job“ o 17 px vpravo. | `carvera_web/static/style.css:434-500`, `:603-606` | nový (sloučeno do JQ-16 jako rozšíření) |
| LH-01 | Chyba při mazání výchozího nástroje: `removeTool` ukáže banner, hned potom `loadLibrary()` zavolá `hideBanner("library")`. | `carvera_web/static/app.js:1660-1661`, `app.js:1758-1760` | ✅ ověřeno v prohlížeči |
| LH-02 | Chyba serveru „Tool 'vbit-0.2' is the default for ['isolation']; …“ zůstane anglicky (regex `^Tool (...): ` vyžaduje dvojtečku), role se ukáže jako pythonový seznam. | `pcbcam/tool_library.py:434`, `carvera_web/static/app.js:1627-1656` | ověřeno částečně – překlad hotový, „pro izolace“ → „pro izolaci“ |

Kosmetické, revizorem neoznačené jako BUG: ST-17 (tlačítko ve fake kartě přetéká na 390 px, týká se jen fake režimu)
– ✅ ověřeno v prohlížeči. Validace kola 1 nenašla žádný nový nález označený jako BUG (nálezy VAL-01 až VAL-13 jsou
v sekci 5.12). Čísla řádků u iterace 2 platí pro pracovní strom v době revize (kód mezitím
mění implementační session).

---

## 4. Otevřená rozhodnutí pro uživatele

**R1 – Upozornění na telefon (ST-02).** Telefon otevírá hub přes `http://<IP>:8765`, takže prohlížeč nepovolí
notifikace a zvuk se odemkne až klepnutím.
- A) Externí push z hubu (self-hosted ntfy / Telegram bot / webhook v `carvera-web.conf`) při výměně nástroje, alarmu,
  konci a výpadku USB. + funguje na zamčeném telefonu i bez HTTPS, je config-driven (sedí i na budoucí přesun na
  hlavní server). − nová závislost, odchozí síťový provoz, nutná konfigurace. Náročnost M.
- B) HTTPS na hubu (mkcert / vlastní CA) → Notification API, Wake Lock, případně PWA. + standard. − certifikát na
  každý telefon, složitější deploy. Náročnost L.
- C) Jen lepší výzva: jedno tlačítko „Zapnout zvuk a upozornění“, vibrace, poctivý text. + hned a levně. − v kapse
  dál nic. Náročnost S. *Doporučení revizora: C hned, A/B jako volitelná konfigurace.*

**R2 – Automatika v běžné cestě (JQ-01, JQ-14).**
- Zadní měď: automaticky „nepoužít“ vždy, jen když je na zadní straně skoro nic, nebo nechat rozhodnutí na uživateli
  (dnešní stav)? Automatika = rychlejší začátečník, riziko, že někdo nevšimne chybějících spojů (proto varování
  „Na zadní straně jsou spoje (12 čar)“).
- Generovat G-code hned po bezchybném importu (výchozí zapnuto, jen jednostranná deska s jednou deskou)? + o jeden
  krok a ~15 s čekání méně. − běh pcb2gcode i u jobů, které uživatel chce ještě upravit (zátěž, „zbytečné“ výstupy).

**R3 – Podoba průvodce jobu (JQ-04, JQ-13, JQ-19).** Ponechat 6 rozbalovacích kroků a jen sbalit expertní tabulky,
nebo přestavět běžnou cestu na „Přetáhni ZIP → souhrn (čas, nástroje, náhled, varování) → Odeslat“ a kroky 2–4 nechat
jen jako „Upravit nastavení“? Přestavba = cíl 2 kliky a 0 rozhodnutí, ale větší zásah (M–L) a nutnost ověřit panel a
oboustrannou desku, které rozmístění potřebují. Na mobilu navíc otázka, zda seznam a detail rozdělit na dvě obrazovky.

**R4 – Parametry izolace ve webu (JA-03, JA-04, JA-05).** Zpřístupnit `DEFAULT_SETTINGS` (šířka izolace, překrytí,
extra průchody, tolerance vrtáků, hloubka frézovaných děr, Z výšky) ve sbaleném „Pokročilé“? + pokročilí nemusí na
CLI a mohou zkrátit job (izolace 23 z 33 min u panelu). − víc možností udělat chybu na sdíleném stroji, nutná
validace přes `SETTING_VALIDATORS`. Navazující otázky: předvolby sdílené vedle knihovny nástrojů (JA-04), výchozí Auto
Ext. Out v `carvera-web.conf`, tloušťka polotovaru jen u oboustranné desky nebo vždy v Pokročilých.

**R5 – Asymetrické zarovnávací kolíky (JA-01 d).** Změna v `pcbcam/double.py` (např. kolíky 3 a 4 mm nebo třetí
kolík mimo osu), aby šlo desku nasadit jen správně otočenou. + fyzicky vyloučí zrcadlový zmetek. − mění G-code
oboustranné desky, která **zatím nebyla ověřena na skutečném stroji**, a vyžaduje druhý průměr kolíků v dílně.
Alternativa: jen popisky a obrázky (S).

**R6 – Data hubu, která nejsou ovládání stroje (LH-03, LH-13, LH-11, LH-12).**
- Záznam „Vyměnil jsem za nový kus“ (`replaced_at` u nástroje) jako základ opotřebení – jen záznam v hubu, ne povel.
- Vyžadovat jméno (`X-CW-User`) i pro zápisy do knihovny nástrojů a ukládat `updated_by/updated_at`?
- Kdo smí měnit stav položky v Chybách a nápadech (dnes kdokoli) a zda autor smí upravit název a popis.
- Fotka k nahlášení chyby = nový multipart endpoint (musí projít `security_middleware`, test v `test_security.py`).
- Sdílený notebook u stroje (FT-10): má jméno na zařízení, kde hub běží na `localhost`, po ~4 h nečinnosti
  „vypršet“ (zašednout a při další zapisující akci se zeptat znovu)? Na osobních zařízeních by platilo trvale.

**R7 – Pravidla zpětné vazby (LH-14, sloučené ST-03).** Je potřeba rozhodnout, kam patří „Soubor … je v Carveře“.
ST-03 ho nechává jako banner (jednorázová událost stroje), LH-14 by výsledky akcí přesunul do toastu. Návrh na
sjednocení: událost viditelná pro všechny (SSE) = banner, výsledek vlastní akce uživatele = toast.
Iterace 2 pravidlo zpřesňuje: chyba akce se ukazuje **u prvku, který ji vyvolal** (ER-01), banner zůstává jen pro
stav stroje a spojení (design systém, pravidlo 5).

**R8 – Informační architektura navigace (FT-12).** Dnes 6 rovnocenných záložek: Stav · Joby · Nástroje · Kalkulačka
(V-bit) · Historie · Chyby a nápady. Používají se ale velmi různě často. Na 390 px je dole 6 ikon po ~60 px.
- A) **Zachovat 6 záložek, jen seskupit a přejmenovat** (navazuje na LH-15): Práce (Stav, Joby) / Nástroje (Nástroje,
  V-bit, Historie) / Zpětná vazba (Chyby a nápady). + nulové riziko, žádné rozbité odkazy. − mobilní lišta zůstane
  přeplněná a Kalkulačka s Historií dál vypadají jako hlavní funkce. Náročnost S.
- B) **4 záložky, Kalkulačka pod Nástroji:** Stav · Joby · Nástroje (podzáložky Knihovna | Kalkulačka V-bitu |
  Opotřebení) · Historie. Chyby a nápady jen z hlavičky („Nahlásit problém“ + odkaz „Všechny chyby a nápady“).
  + kalkulačka je vedle nástroje, který nastavuje (řeší LH-08/LH-09), na mobilu 4 pohodlné položky. − nástěnka
  zpětné vazby je méně vidět (škoda pro hlasování), deep linky `#kalkulacka` a `#chyby/<id>` je nutné přesměrovat.
  Náročnost M.
- C) **3 záložky podle úkolu:** Stroj (Stav + Historie běhů a statistika) · Joby · Nástroje (knihovna + V-bit +
  opotřebení), zbytek v menu „⋯“. + nejjednodušší mentální model („co dělá stroj / co chci vyrobit / čím“).
  − Historie se statistikou je pro vedoucího dílny hlavní pohled a ve „Stroji“ zapadne. Stav při běhu úlohy nesmí
  zapadnout pod grafy. Nejvíc práce (sloučení stránek). Náročnost L.
- Společná podotázka: má být výchozí stránkou Joby pro uživatele, když je stroj Idle? Dnes je výchozí vždy Stav. Při
  stavu Tool/Alarm musí Stav vyhrát.

**R9 – Úklid jobů a mazání dat (FT-09, navazuje JQ-12).** Dnes jde smazat jen otevřený job a natrvalo (bez koše).
Ve scratch datech má 18 jobů 59 MB, panel se 7 deskami 18 MB, z toho 17 MB mezisoubory pcb2gcode v
`out/_pcbcam_boards/bN/`. Rozhodnout:
- Má být výchozí akcí **Archivovat** (job zmizí ze seznamu, zůstanou vstupy, finální `.nc` a meta) a trvalé smazání
  jen z archivu nebo s potvrzením?
- Smí server po úspěšném generování (nebo při archivaci) **mazat mezisoubory pcb2gcode a `.preview/`**? Dají se znovu
  vygenerovat, ale zmizí podklady, které dnes může obsahovat bugreport (`job/`).
- Hromadný úklid „Rozpracované a chybné starší 14 dní: 9 jobů · 41 MB [Archivovat vše]“: hranice stáří, a kdo ho smí
  spustit na sdíleném stroji (souvisí s R6).
- Hlídat volné místo na disku a varovat na Stavu (např. pod 1 GB)?

**R10 – Souběžná práce na jednom jobu (ER-08, sloučené FT-05).** Server dnes rozesílá jen `job_generated` a mutace
nekontrolují verzi (`meta["updated"]` se zapisuje, nikdo ho nečte), takže platí poslední zápis.
- Stupeň 1 (M): SSE `job_updated` / `job_deleted` / `job_generating`. Seznam a otevřený detail se obnoví samy, při
  rozepsaných změnách lišta „Petr právě změnil tento job – [Načíst změny]“. Na nic se neptá, chování mění jen u
  souběhu.
- Stupeň 2 (M–L): **verzování mutací** – klient posílá `if_updated` / `rev`, server při nesouladu vrátí **409** s tím,
  kdo job změnil („[Načíst jeho verzi] [Přepsat mou]“). Mění API všech zapisujících endpointů jobu (nové testy,
  včetně `test_security.py` u nových endpointů).
- Stupeň 3 (L): přítomnost „Taky tu: Petr“ přes SSE. Bez zámků.
- Otázka: stačí stupeň 1, nebo je u sdíleného stroje nutná i ochrana 409?

**R11 – Slovník aplikace (ST-09, sloučené KA-04).** Job = práce v hubu (soubory → G-code → odeslání) zůstává. Pro běh
programu na stroji ale aplikace dnes střídá „úloha“ (Stav) a „běh“ (Historie). Rozhodnout jedno slovo pro celou
aplikaci (revizor nechává volbu otevřenou). Dál potvrdit: „odeslat do Carvery“ jako jediné sloveso pro upload na SD,
„nahrát“ jen pro soubory do jobu; „cuprextit“ ponechat a při prvním výskytu doplnit „(polotovar)“, nebo sjednotit
obráceně (pcbcam hlášky dnes používají „polotovar“, viz ER-06).

---

## 5. Podrobné návrhy po oblastech

### 5.1 Rámec aplikace a Stav

#### ST-01: Po doběhnutí úlohy chybí trvalé „Hotovo“ (dlaždice, titulek tabu, po reloadu)
- **Oblast:** Stav – dlaždice stroje, titulek tabu, banner.
- **Problém:** Po `job_finished` se dlaždice hned přepne na „VYBRANÝ SOUBOR / Připraveno ke spuštění“ se starým
  „Uplynulo 0:00:25 · Řádek 3000“, jako by úloha neproběhla. Jediný doklad je zelený banner „Úloha dokončena:
  /sd/gcodes/demo_pcb.nc“ bez času. Titulek tabu se vrátí na „Carvera Hub“. Po reloadu (telefon tab často zahodí)
  banner zmizí (`banner: null`) a zbude jen řádek v Událostech. Totéž platí pro „Úloha zastavena“ a pro alarm po
  `clear_alarm` (o přerušení ve 30 % už nic).
  Screenshoty: `ux_screens/ST-07-finished-mobile.png`, `ux_screens/ST-08-idle-after-finish-desktop.png`,
  `ux_screens/ST-15-stopped-mobile.png`, `ux_screens/ST-10-alarm-cleared-desktop.png`.
- **Návrh:** Ve stavu Idle ukázat v dlaždici poslední běh z `/api/history?limit=1` (`result`, `ended_at`, `duration_s`,
  `progress_pct`, `operator`, `job_name`):
  - completed: prstenec plný zeleně, ✓ „Hotovo“, nadpis „Dokončeno v 18:28“, pod tím „trvalo 0:25 · Test operator ·
    UX test“, stats „Uplynulo/Řádek“ schovat;
  - stopped / alarm / unknown: „Zastaveno ve 42 % v 18:30“ / „Přerušeno alarmem ve 30 %“ / „Skončilo během výpadku
    USB – výsledek neznámý“ (oranžově/červeně);
  - po výběru jiného souboru nebo po 30–60 min přejít na „Připraveno ke spuštění“;
  - titulek tabu `✓ Hotovo – Carvera` (resp. `■ Zastaveno`), dokud uživatel tab neaktivuje (`visibilitychange`);
  - banner s časem: „Úloha dokončena v 18:28 (0:25): Test operator“ (název jobu místo SD cesty, pokud je znám).
- **Priorita:** P1 · **Náročnost:** M (frontend + čtení existujícího history API)
- **Jednoduchost vs. volnost:** začátečník hned vidí výsledek, detail zůstává v Historii.
- **Důkaz v kódu:** `carvera_web/static/app.js:741-742` (Idle → „Připraveno ke spuštění“), `:808` (titulek),
  `:530-533` (`job_finished` jen banner/notify), `:600-611` (catch-up po reloadu je `quiet`).
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1). Souvisí s ST-13 (místo nul ve stavu Idle ukázat „Poslední běh“). Při validaci nalezeno VAL-11
  (zaokrouhlení „trvalo“).

#### ST-02: Na telefonu přes LAN se uživatel o výměně ani o konci nedozví
- **Sloučeno z:** ST-02, ST-10.
- **Oblast:** globální upozornění, karta „Upozornění“, spodek sidebaru.
- **Problém:** Telefon otevírá `http://<IP>:8765`, což není secure context, takže Notification API je nedostupné
  (UI to přizná jen šedým „jen localhost/HTTPS“). Web Audio se odemkne až klepnutím a se zhasnutým displejem telefon
  nepípá. Karta „Upozornění“ je na mobilu až 5. v pořadí. Ukazuje „Notifikace prohlížeče: nepovoleno“ a „Zvuk:
  zamčen“ (žargon) a dvě tlačítka. Na 721–1280 px jsou zvonek/reproduktor/téma v sidebaru ikony bez popisku. Nic
  uživatele při prvním otevření nevyzve.
  Screenshoty: `ux_screens/ST-04-status-idle-mobile-full.png`, `ux_screens/ST-02-status-idle-desktop.png`.
- **Návrh:** varianty viz rozhodnutí **R1**:
  - A) externí push (ntfy / Telegram / webhook v `carvera-web.conf`) při `tool_change`, `alarm`, `job_finished`,
    `job_connection_lost`;
  - B) HTTPS na hubu (mkcert / vlastní CA) → notifikace, Wake Lock, PWA;
  - C) minimum hned: jeden přepínač/CTA „Upozorňovat mě na výměnu nástroje, alarm a konec“ (odemkne zvuk a požádá
    o notifikace, kde to jde), souhrnný stav „Zapnuto: zvuk + notifikace“ / „Jen zvuk (na tomto zařízení notifikace
    nejdou)“ / „Vypnuto“. „Test zvuku“ jako sekundární odkaz. Dokud není zapnuto, malá lišta nad dlaždicí na Stavu:
    „Chceš vědět, až bude potřeba vyměnit nástroj? [Zapnout zvuk a upozornění]“. `navigator.vibrate` při výměně a
    alarmu. Na http věta „Na telefonu přes síť upozornění chodí jen při otevřené stránce.“
- **Priorita:** P1 · **Náročnost:** C = S, A = M, B = L
- **Jednoduchost vs. volnost:** C nic nekomplikuje, A/B jsou volitelná konfigurace pro pokročilé.
- **Důkaz v kódu:** `app.js:430` (insecure context), `app.js:425-445`, `app.js:197` (audio až po kliknutí),
  `index.html:196-207` (karta Upozornění), `index.html:79-83`, `carvera_web/README.md:260`.
- **Stav:** částečně implementováno. Část převzatá z ST-10 (jedno tlačítko „Zapnout upozornění“ + Test zvuku, varianta
  C) je hotová, ale ověřená jen částečně: stav „Upozornění zapnutá ✓“ se ukáže až při povolení/zamítnutí notifikací
  a oprávnění prohlížeče validace nenastavuje → **ruční kontrola**. Navazuje VAL-12 (zavřený prompt). Varianty A/B
  nové (rozhodnutí R1).

#### ST-03 → viz LH-14
- **Stav:** sloučeno do LH-14 (jeden stav = jedna karta, pravidla banner/toast).

#### ST-04: Karta výměny nástroje neříká, CO udělat, a slibuje pípání, i když je zvuk zamčený
- **Oblast:** `tool-card` (všechny stránky).
- **Problém:** Text „Proveď v Controlleru u stroje. Web stroj neovládá.“ je obecný. Carvera AIR (`has_atc: false`)
  má ruční výměnu. Uživatel potřebuje vědět, jaký nástroj vzít (typ, Ø – knihovna to zná, karta to neukáže), že má
  v Controlleru potvrdit a že pak proběhne měření délky. „Pípnutí každých 30 s“ se ukazuje i při zamčeném audiu.
  Screenshot: `ux_screens/ST-06-tool-change-mobile.png`.
- **Návrh (jen informování):**
  - nadpis „Vyměň nástroj: T2 – End mill 0.8 mm“ + řádek „Fréza, Ø 0.8 mm · vyjmi T1 – V-bit 0.2 mm“;
  - kroky pro AIR bez ATC: „1. Vlož T2 do kleštiny · 2. V Controlleru klikni na potvrzení výměny · 3. Stroj změří
    délku nástroje a pokračuje.“ (u modelu s ATC jiný text);
  - „Čeká 2:15“ ponechat. „Pípnutí každých 30 s“ ukazovat jen při odemčeném zvuku, jinak tlačítko „Zapnout pípání“.
- **Priorita:** P1 · **Náročnost:** S
- **Jednoduchost vs. volnost:** začátečník ví, co dělat. Kroky jsou krátké a šedé, takže pokročilého neruší.
- **Důkaz v kódu:** `index.html:106-113`, `app.js:781-788` (`libraryToolDesc` se používá jen ve slotu, `:772`).
- **Stav:** implementováno, **ověřeno částečně**: texty karty (název, typ, Ø, 3 kroky, titulek „⚠ Vyměň T2“) jsou
  ✅ na desktopu i 390 px. Větev „Zapnout pípání“ při zamčeném zvuku nešla vyvolat (v automatizovaném prohlížeči běží
  AudioContext i bez gesta) → **ruční kontrola** v běžném Chrome.

#### ST-05: Výpadky spojení (USB i web) – dlaždice zahodí průběh a po obnovení chybí vysvětlení
- **Sloučeno z:** ST-05, ST-15.
- **Oblast:** Stav – dlaždice, titulek tabu, offline banner.
- **Problém:**
  - Výpadek USB (`disconnect_mid_job`): prstenec „Odpojeno“, „Čekám na připojení…“, průběh (38 %) a ETA zmizí,
    titulek tabu zůstane „Carvera Hub“ (bez ⚠), přitom banner správně říká „úloha možná pořád běží“. Název stroje
    spadne z „Carvera AIR“ na „Carvera“. Poloha a „Uplynulo“ nejsou zašedlé, takže vypadají živě. Po `disconnect_end`
    je ~3 s rozpor: banner „možná pořád běží“ × dlaždice „Připraveno ke spuštění“.
  - Výpadek webu je řešený dobře (sticky banner, šedé hodnoty, `⚠ Web nedostupný`). Při něm ale z prstence zmizí
    poslední % („Stav neznámý“). Po návratu banner prostě zmizí a log říká jen „Web server byl restartován /
    Bezpečnostní token obnoven“. Události starší než 5 min (konec, výměna) se ukážou jen v logu (catch-up je quiet).
  Screenshoty: `ux_screens/ST-11-usb-lost-mid-job-tablet.png`, `ux_screens/ST-12-usb-resumed-tablet.png`,
  `ux_screens/ST-13-job-ended-during-outage-tablet.png`, `ux_screens/ST-14-web-offline-desktop.png`.
- **Návrh:**
  - při `connected=false` po `job_connection_lost` ukázat poslední známý průběh šedě: „Naposledy 38 % v 18:29 · úloha
    možná dál běží ze SD karty – zkontroluj stroj a USB kabel“, titulek `⚠ USB odpojeno – Carvera`, polohu a otáčky
    šedě (jako `body.offline`), držet poslední známý model;
  - během výpadku webu nechat v prstenci poslední % šedě s „naposledy v 18:30“;
  - po obnovení webu krátký banner bez zvuku „Spojení obnoveno – během výpadku: Úloha dokončena 18:31“ (souhrn
    zmeškaných událostí stroje, i starších než 5 min).
- **Priorita:** P2 (část „po obnovení webu“ P3) · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** srozumitelnější kritická situace, na pokročilé nemá vliv.
- **Důkaz v kódu:** `app.js:728-730`, `:805-808`, `:617-619` (`machineName` bez modelu → „Carvera“), `:600-611`
  (`CATCHUP_NOTIFY_S = 300`), `:652-654`, `style.css:480-482` (šednutí jen pro offline web).
- **Stav:** nový.

#### ST-06: Alarm karta – anglická hláška, chybí „kde se to zastavilo“ a co dál s obrobkem
- **Oblast:** `alarm-card`, dlaždice.
- **Problém:** „ALARM — Fake: limit switch triggered“, v logu „(Aborted by halt)“, tedy firmware text bez překladu.
  Karta neříká, v kolika % / na kterém řádku úloha skončila (dlaždice „Stroj je v alarmu“, prstenec prázdný). Chybí
  důsledek: úlohu nejde navázat, nové spuštění jede od začátku.
  Screenshot: `ux_screens/ST-09-alarm-desktop.png`.
- **Návrh:** malá mapa častých hlášek → česky (limit switch, soft endstop, not homed, abort during cycle, E-stop),
  originál v `title` nebo menším písmem. Řádek „Přerušeno ve 30 % (řádek 960) v 18:29:04 · obrobek je nedokončený“.
  Prstenec nechat na posledním % v červené. U „Machine has not been homed“ / „Soft Endstop“ textový tip („nejdřív
  Home v Controlleru“, „nastav work origin“). Je to jen text, web nic neovládá.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** začátečník rozumí, pokročilý vidí originál.
- **Důkaz v kódu:** `index.html:115-122`, `app.js:731-733`. Texty hlášek jsou v CLAUDE.md, „Poznatky ze simulace“.
- **Stav:** nový.

#### ST-07: Dialog „Kdo jsi?“ se po „Později“ ptá při každém načtení
- **Oblast:** globální – identita (`X-CW-User`).
- **Problém:** vymazat jméno → „Později“ → reload → dialog znovu (desktop i mobil). Divákovi na telefonu překryje
  právě průběh nebo výměnu nástroje.
  Screenshoty: `ux_screens/ST-01-first-run-desktop.png`, `ux_screens/ST-03-first-run-mobile.png`.
- **Návrh:** „Později“ zapamatovat (sessionStorage, nebo localStorage s datem, např. 7 dní). Identitu vyžádat až při
  akci, která ji potřebuje (už funguje přes `requireUser`). Ve stavu Tool/Alarm dialog při prvním načtení neotvírat.
  Chip „Kdo jsi?“ v hlavičce zůstane jako tichá připomínka.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** méně přerušení. Identita se dál vynutí tam, kde je potřeba.
- **Důkaz v kódu:** `app.js:2299-2300`.
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1). Souvisí s FT-10 (opačný problém: cizí jméno na sdíleném notebooku).

#### ST-08: Mimo Stav není vidět průběh běžící úlohy
- **Oblast:** globální hlavička (Joby, Nástroje, Historie …).
- **Problém:** Mimo Stav ukazuje hlavička jen chip „Běží“. Procenta a konec jsou jen v titulku tabu, který na
  telefonu není vidět.
- **Návrh:** chip během úlohy „Běží 42 % · ≈ 18:31“ (na mobilu „42 %“), klik = přechod na `#status`. Případně tenký
  progress pruh pod hlavičkou.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** pomůže všem, do ovládání nic nepřidává.
- **Důkaz v kódu:** `app.js:694-699` (chip `#state` jen `ms.label`).
- **Stav:** nový.

#### ST-09: Míchání „tool“ / „nástroj“, dvojí „hotovo“ a chybějící slovník aplikace
- **Sloučeno z:** ST-09, KA-04 (iterace 2).
- **Oblast:** globální texty.
- **Problém:**
  - (ST-09) navigace „Nástroje“, ale „Je potřeba vyměnit tool T2“, „Čeká na výměnu toolu“, „Potvrdit výměnu
    toolu“. Prstenec „16 % HOTOVO“ a pod ním „hotovo ≈ 18:31“, tedy stejné slovo pro dokončenou část i pro čas konce.
  - (KA-04) **job** = projekt v hubu a **úloha** = běh programu na stroji je rozumné rozlišení, nikde ale není
    vysvětlené. Drobeček Jobů ho porušuje („PCB a G-code úlohy“) a Historie říká „běhy“. Pro upload jsou čtyři
    výrazy: „Nahrál na SD“ (Stav), „Odeslat do Carvery“ (Joby), karta „Přenos do Carvery“, „odesláno 2×“. „Odeslat“
    je i tlačítko hlášení chyby. „cuprextit“ (rozmístění) vs. „polotovar“ (README, hlášky pcbcam). Osoby: „vytvořil …“
    (Joby) vs. „Přidal(a) …“ (Chyby).
  Screenshot: `ux_screens/KA-07-job-result-dark.png` (drobeček „PCB a G-code úlohy“).
- **Návrh:**
  - všude „nástroj“ („Čeká na výměnu nástroje“, „Vyměň nástroj T2“; titulek tabu „⚠ Vyměň T2“ může zůstat). Pod
    procenty „dokončeno“, u ETA „konec ≈ 18:31“;
  - krátký slovník v `carvera_web/README.md` a konstanty v kódu: **job** (drobeček „PCB a G-code joby“), **úloha /
    běh** = co běží na stroji, jedno slovo pro celou aplikaci (R11); **odeslat do Carvery** = jediné sloveso pro
    upload („Odeslání do Carvery“, „Naposledy odeslal(a)“, „odesláno 2×“), „nahrát“ jen pro soubory do jobu;
    **cuprextit** ponechat a při prvním výskytu v kroku 3 doplnit „(polotovar)“;
  - osoby neutrálně: „Vytvořeno: Jan (QA)“, „Přidáno: …“, „Odesláno: …“.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** jen konzistence. Začátečník se méně ptá „je job a úloha totéž?“.
- **Důkaz v kódu:** `index.html:109`, `app.js:519`, `:629`, `:656`, `:737`; (KA-04) `app.js:929`, `app.js:546-592`,
  `app.js:1038`, `:1226`, `:1236`, `:2178`, `index.html:189`.
- **Stav:** částečně implementováno (kolo implementace 1, původní část ST-09 – čeká na validaci). Rozšíření z KA-04
  (slovník) nové, volba slov viz R11. Související terminologie: JQ-09 (Joby), LH-15 (názvy stránek), KA-02
  (hlavičky sloupců).

#### ST-10 → viz ST-02
- **Stav:** sloučeno do ST-02 (varianta C). Implementováno, ověřeno částečně – stav oprávnění notifikací nejde
  automaticky ověřit (ruční kontrola), viz ST-02.

#### ST-11: Na telefonu se při běhu ukazuje SD cesta místo názvu jobu a chybí „další výměna nástroje“
- **Oblast:** Stav – dlaždice.
- **Problém:** „/sd/gcodes/Test_operator_20261217-183126.nc“ se zalamuje na 2 řádky a název jobu je jen v řádku
  operátora. Dlaždice neukáže, kolik výměn nástroje ještě zbývá, i když to historie a hlavička G-code znají (`tools`).
  Screenshot: `ux_screens/ST-16-operator-running-mobile.png`.
- **Návrh:** hlavní řádek = název jobu (pokud ho hub zná), SD cestu menším písmem bez „/sd/gcodes/“. Pod ETA řádek
  „Nástroje: T1 ✓ → **T2** → T3 · další výměna ≈ za 4 min“ (odhad jen pokud je, jinak jen pořadí).
- **Priorita:** P2 · **Náročnost:** M (pořadí nástrojů z jobu nebo hlavičky do snapshotu)
- **Jednoduchost vs. volnost:** jen informace navíc, žádné ovládání.
- **Důkaz v kódu:** `app.js:747` (`file` celé), `:872-883` (operator).
- **Stav:** nový.

#### ST-12: Události mísí stroj s interními hláškami webu
- **Oblast:** Stav – karta Události.
- **Problém:** „Bezpečnostní token obnoven“, „Spojení s web serverem OK“, „Fake scénář: start“ (ten je až za „Úloha
  spuštěna“) stojí vedle událostí stroje. Podtitulek „tato relace prohlížeče“ neplatí, protože po reloadu se log
  naplní ze serveru.
- **Návrh:** výchozí filtr „Stroj“ (úlohy, výměny, alarmy, USB, nahrání), přepínač „Vše“. Podtitulek „posledních
  ~15 min“. Odkaz „Celá historie →“ na `#historie`.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** čistší pro běžného uživatele, technické zprávy zůstanou dostupné.
- **Důkaz v kódu:** `index.html:212`, `app.js:2256`, `:486-488` (onServerRestart).
- **Stav:** nový.

#### ST-13: Ve stavu Idle zbytečné nuly a technické karty nad důležitým obsahem
- **Oblast:** Stav – rozložení.
- **Problém:** Idle dlaždice ukazuje „Uplynulo 0:00:00 · Řádek 0 · Otáčky 0 · Posuv 0“, „Přenos do Carvery“ je
  většinou „–“ a WPos/MPos je pro běžného uživatele žargon. Na mobilu (stránka 2445 px) jsou proto „Upozornění“ a
  „Chyby a nápady“ daleko dole.
  Screenshoty: `ux_screens/ST-02-status-idle-desktop.png`, `ux_screens/ST-04-status-idle-mobile-full.png`.
- **Návrh:** stats ukazovat jen při běhu, ve stavu Idle místo nich „Poslední běh“ (ST-01). „Přenos do Carvery“ jen
  při `upload.state != idle`, jinak sloučit do existujícího řádku „Naposledy nahrál …“. Polohu sbalit do `<details>`
  „Poloha (WPos/MPos)“ a otevřený stav pamatovat.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** progressive disclosure. Pokročilý si polohu rozbalí jednou a zůstane rozbalená.
- **Důkaz v kódu:** `index.html:159-166`, `172-181`, `183-191`.
- **Stav:** nový.

#### ST-14 → viz JQ-16
- **Stav:** sloučeno do JQ-16 (přetékání hlavičky na tabletu 768 px), ✅ ověřeno v prohlížeči (validace kola 1). Bug evidovaný v sekci 3.

#### ST-15 → viz ST-05
- **Stav:** sloučeno do ST-05 (výpadky spojení).

#### ST-16: Mobilní hlavička – přepínač tématu zabírá místo, ikony nemají popisky
- **Oblast:** hlavička ≤ 720 px.
- **Problém:** Na 390 px je v hlavičce TEST, stav, téma, uživatel a bug. Nadpis se při delším stavu zkrátí na „S…“
  („Čeká na výměnu toolu“). Přepínač tématu (3 stavy, bez popisku) je umístěný stejně výrazně jako stav. Ikona
  uživatele neukazuje, kdo je přihlášený.
  Screenshoty: `ux_screens/ST-05-running-mobile.png`, `ux_screens/ST-06-tool-change-mobile.png`,
  `ux_screens/ST-16-operator-running-mobile.png`.
- **Návrh:** na mobilu přesunout téma a „Nahlásit problém“ do menu pod ikonou uživatele („UX test ▾“: změnit jméno,
  vzhled, nahlásit problém, upozornění). Kratší text stavu („Výměna T2“). Iniciály v kolečku místo ikony.
- **Priorita:** P3 · **Náročnost:** M
- **Jednoduchost vs. volnost:** čistší hlavička, všechny funkce zůstanou o klik dál.
- **Důkaz v kódu:** `index.html:91-98`, `style.css:441-446`, `590-596`.
- **Stav:** nový. Souvisí s JQ-16 a LH-15; iterace 2: KA-15 (a) (nadpis „S…“ na 320 px), KA-13 (2) (duplicitní téma v tab pořadí), KA-16 (téma jako segment v menu uživatele).

#### ST-17: Karta „Testovací režim“ na mobilu přetéká (jen fake)
- **Oblast:** Stav – fake karta (390 px).
- **Problém:** tlačítko „Spustit vybraný soubor (výměna toolu ve 40 %)“ přesahuje pravý okraj karty. Týká se jen
  dema a testů. Screenshot: `ux_screens/ST-04-status-idle-mobile-full.png`.
- **Návrh:** `white-space: normal` / `max-width: 100%` pro tlačítka ve `#fake-btns`.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:226-238`.
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (všech 9 tlačítek fake karty uvnitř karty na 390 px).

**Dobré, zachovat:** karta výměny a alarmu na všech stránkách, titulek tabu při výměně a alarmu, odhad konce
„≈ 18:31“, řádek „Na Carveře pracuje: … — job … [Otevřít job]“, offline režim se šednutím a sticky bannerem, obnova
CSRF po restartu serveru bez reloadu, spodní navigace na mobilu s tečkou stavu.

---

### 5.2 Joby – běžná cesta „KiCad ZIP → G-code na SD“

Naměřeno dnes (KiCad ZIP `tests/data/import/kicad`, 9 souborů vč. B_Cu): **7 kliků + 4 rozhodnutí + 2× dlouhé
scrollování** a jedno neúspěšné generování. Ideál jsou 3 kliky (Nový PCB job → ZIP → Odeslat). Tlačítko Odeslat
u hotového jobu je na mobilu 375×812 na y = 3828 px, na tabletu 768×1024 na y = 3993 px.

| # | Akce | Rozhodnutí / zádrhel |
|---|------|------|
| 1 | „Nový PCB job“ | nad tlačítkem pole „Název nového jobu (nepovinné)“ – vyplnit? |
| 2 | „Nahrát ZIP“ + výběr souboru | OK |
| 3 | modál „Název desky“ → Ponechat | přeruší tok, název už je mezitím použitý |
| – | krok 1 „! oprav“: Zadní měď | „nepoužít“, nebo „oboustranná v kroku 4“? |
| – | krok 2: „1.001 mm – není v knihovně ☑“, „3.2 mm – není v knihovně ☐“ | co to znamená? |
| 4 | scroll dolů, „Vygenerovat G-code“ | krok 5 tvrdil „Připraveno“ → chyba B.Cu |
| 5 | scroll nahoru, „nepoužít“ | |
| 6 | scroll dolů, „Vygenerovat znovu“, ~15 s | |
| 7 | scroll přes ~4 tabulky, „Odeslat do Carvery“ | |

**Cílový průchod:** (1) přetáhnu ZIP na Joby → job se založí a pojmenuje sám, B_Cu se odloží a kontrola vstupů
proběhne hned (JQ-01, JQ-02, JQ-07, JQ-13); (2) když je vše v pořádku, G-code se vygeneruje rovnou (JQ-14), jinak krok 1
ukáže konkrétní nález a „Nahrát opravený export“ (JQ-06); (3) souhrn „✓ hotovo · 5 min · 4 nástroje“ + náhled + velké
„Odeslat do Carvery“ (JQ-04). Pro běžnou jednostrannou desku to jsou 2 kliky a 0 rozhodnutí. Všechny dnešní volby
zůstanou v krocích 2–4 a v „Podrobnostech“.

#### JQ-01: Zadní měď z běžného KiCad exportu blokuje první generování
- **Sloučeno z:** JQ-01, JA-06.
- **Oblast:** Joby → krok 1 „Podklady z KiCadu“, krok 4, krok 5.
- **Problém:** KiCad standardně exportuje F_Cu i B_Cu. Po nahrání ZIPu je krok 1 „! oprav“ („Jednostranná deska:
  zadní měď nepoužij, nebo zapni oboustrannou desku v kroku 4.“), ale kroky 2–5 svítí „✓ hotovo / Připraveno ke
  generování“ a tlačítko je aktivní. Až pcb2gcode skončí chybou „zadní měď (B.Cu) se zpracuje jen u oboustranné
  desky…“. Oprava je v kroku 1 (scroll nahoru), pak znovu dolů. Volba „nepoužít“ vypadá jako odkaz. Začátečník nemá
  podle čeho rozhodnout.
  Screenshoty: `ux_screens/JQ-02-zip-imported-bcu-error.png`, `ux_screens/JQ-05-generate-bcu-error.png`,
  `ux_screens/JA-04-zadni-med-jednostranna.png`.
- **Návrh:**
  - výchozí chování u jednostranné desky: B_Cu rovnou mezi nepoužité (vždy, nebo když na zadní straně skoro nic není,
    viz R2) a v kroku 1 neblokující řádek „Zadní měď (blink-B_Cu.gbr) nepoužito – deska se frézuje jen z přední
    strany. **[Frézovat obě strany]**“;
  - tlačítko zapne oboustrannou desku (krok 4) a otevře krok 3, kde chybí cuprextit;
  - pokud B_Cu obsahuje spoje (podle počtu objektů), varování „Na zadní straně jsou spoje (12 čar) – bez oboustranné
    desky nebudou“, ale neblokovat;
  - dokud se automatika nezavede, ukázat u hlášky dvě skutečná tlačítka „Nepoužít zadní měď“ / „Zapnout oboustrannou
    desku“ a blokovat generování ve stavu „oprav“ (viz JQ-02).
- **Priorita:** P1 · **Náročnost:** S–M (tlačítka S, automatika a počítání objektů M)
- **Jednoduchost vs. volnost:** začátečník projde bez rozhodování, pokročilý zapne oboustrannou desku jedním klikem.
- **Důkaz v kódu:** `carvera_web/static/jobs-board.js:431` (tlačítko „nepoužít“), `jobs-board.js:536-541`
  (srcState fix), `app.js:1324` (`btn-generate.disabled` jen podle vstupů).
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (vč. JA-06: „Frézovat obě strany“ → krok 3, krok 5 blokovaný). Automatika podle
  rozhodnutí R2 zůstává otevřená. Navazuje VAL-03 (hlavička kroku pod sticky lištou) a VAL-04 (texty u oboustranné).

#### JQ-02: Generování a odeslání podle skutečného stavu kroků, volby se neztrácí [BUG]
- **Sloučeno z:** JQ-02 [BUG], JQ-03, JA-02 [BUG], FT-04 [BUG] (iterace 2). Navazuje i JA-08 (c) a ER-05
  (neuložené rozmístění).
- **Oblast:** Joby → kroky 1–6.
- **Problém:**
  - (a) Při „! oprav“ (B_Cu) i „! chybí“ (nahraný jen obrys) ukazuje krok 5 „Připraveno ke generování.“ a tlačítko je
    aktivní. Generování pak skončí chybou. Chybějící obrys = krok 1 „✓ hotovo“, přestože řádek Obrys má „!“ („deska
    se nevyřízne“). Pod tím je zelená zpráva „✓ Přidána 1 deska.“ i u desky, kterou nejde vyrobit.
  - (b) Otevřený obrys, díry mimo obrys (jiný počátek), vrtání v palcích, deska 400 × 15 mm a prázdná F_Cu ukážou
    v kroku 1 „✓ hotovo“. Chyba se objeví až po ~15 s běhu pcb2gcode v kroku 5. Samotné hlášky jsou výborné (např.
    „V KiCadu musí mít Gerbery i vrtání stejný počátek: v dialogu Vrtací soubory nastav …“). Rozměr 400 × 15 mm je
    přitom v kroku 1 vidět v odznaku a otevřený obrys v náhledu, nic je ale nezvýrazní.
  - (c) Změna voleb (Auto Ext. Out) nebo vrtáků (odškrtnutí 0,8 mm) po vygenerování: shrnutí kroků 2/4 se změní,
    krok 5 ale dál ukazuje „✓ hotovo / G-code vygenerován“ a „Odeslat do Carvery“ je aktivní. Uživatel odešle program
    **bez** M331.3 a myslí si, že ho obsahuje. Volby se ukládají až při generování, takže po odchodu z jobu se ztratí.
  - (d, FT-04) Ověřeno: izolace přepnutá na `endmill-0.8`, odškrtnutý vrták 0,8 mm a vypnuté M118 přežijí jen do F5,
    do přepnutí na jiný job a zpět, nebo do otevření jobu v jiném tabu či na telefonu. Pak se bez varování vrátí
    výchozí hodnoty nebo `selection` z posledního generování. Rozmístění (krok 3) a oboustranná volba se přitom ukládají
    na server hned (`/layout`, `/options`), takže uživatel nemůže vědět, co se uložilo a co ne.
  Screenshot: `ux_screens/JQ-12-validation-error-after-generate.png`.
- **Návrh:**
  - (a) Krok 5 přebírá stav kroku 1: při `miss`/`fix` text „Nejdřív oprav krok 1: chybí přední měď“ (odkaz skočí na
    řádek) a tlačítko neaktivní (případně s potvrzením „Přesto generovat“). Chybějící obrys = „warn“ (žlutý), ne
    „✓ hotovo“. Zpráva „Přidána 1 deska – chybí přední měď“. Stejně tak chyba rozmístění blokuje krok 5 („Oprav
    rozmístění (krok 3)“, viz JA-08).
  - (b) `validate.check_inputs` (rychlá, bez pcb2gcode) spouštět hned po importu nebo po změně souborů a nálezy
    ukázat v kroku 1 u příslušného řádku (Obrys / Vrtání) a v hlavičce kroku („! oprav – vrtání nesedí na desku“).
    Generování `error` nálezy jen potvrdí. Do hlášky dát „Nahrát opravený export“ (JQ-06).
  - (c) Výběr (nástroje, vrtáky, volby) ukládat hned při změně (PATCH jako u `/options` a `/layout`). Když se liší od
    `selection` použité pro G-code, krok 5 = „! Nastavení se změnilo – vygeneruj znovu“ a tlačítka odeslání zablokovat
    s titulkem „G-code neodpovídá aktuálnímu nastavení“ (stejně jako dnes „Vstupy se změnily – vygeneruj znovu.“).
  - (d, FT-04) Řeší ho (c): volby se uloží jako koncept jobu (`selection_draft` přes `POST /options` nebo nový
    `PATCH`). Minimální varianta, než bude (c) hotové: `beforeunload` a potvrzení při přepnutí jobu, když se formulář
    liší od `j.selection`. Navíc si pamatovat rozbalené kroky (`JB.open`) v `sessionStorage` podle id jobu, aby po F5
    uživatel neskočil jinam.
- **Priorita:** P1 · **Náročnost:** S (a) / M (b – endpoint nebo `findings` v meta jobu po importu; c, d)
- **Jednoduchost vs. volnost:** méně slepých pokusů a žádné tiché chyby. Pokročilý může dál generovat i bez obrysu
  (jen varování).
- **Důkaz v kódu:** `jobs-board.js:574-583` (větev `else` → „Připraveno ke generování.“; revizor uváděl 584–585,
  opraveno podle kódu), `jobs-board.js:540-541`, `jobs-board.js:669` (změna volby jen přepočítá shrnutí),
  `app.js:1478-1492` (selection se posílá jen v `btn-generate`), `pcbcam/validate.py` (`check_inputs` se volá jen
  při generování), `carvera_web/jobs.py` (bez validace při importu); (FT-04) `jobs-board.js:669-671`, `app.js:1636`,
  `jobs-board.js:650` (`/options` existuje).
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) – (a) až (c) vč. JQ-03 a JA-02 a jádra FT-04 (volby kroků 2 a 4 se ukládají hned,
  stav „Nastavení se změnilo“ drží i po reloadu). Doplněk z FT-04 (pamatovat rozbalené kroky, `beforeunload`) nový –
  po reloadu je krok 4 sbalený.

#### JQ-03 → viz JQ-02
- **Stav:** sloučeno do JQ-02 (b) – kontrola vstupů hned po importu.

#### JQ-04: Po vygenerování i při návratu k hotovému jobu dát do popředí „Odeslat“ a expertní tabulky sbalit
- **Sloučeno z:** JQ-04, FT-06 (iterace 2).
- **Oblast:** Joby → kroky 5 a 6, hlavička detailu hotového jobu.
- **Problém:** Po generování je v kroku 5 pod sebou varování, info, tabulka nástrojů, „Sekce programu“ s čísly řádků
  (93–9013), velký náhled, 4 dlaždice statistiky, čas po nástrojích, stderr a tools.json/ZIP. Krok 6 s „Odeslat do
  Carvery“ je až pod tím (mobil y = 3828 px, tablet 3993 px). Nejvýraznější tlačítko je oranžové „Vygenerovat znovu“,
  takže na mobilu vypadá jako hlavní akce.
  (FT-06) Při návratu „pošli včerejší job znovu“ je problém ostřejší, protože kroky 1–5 uživatel nepotřebuje vůbec.
  V hlavičce je „Opakovat“ (= kopie jobu a nové generování), v kroku 5 oranžové „Vygenerovat znovu“ a „Odeslat do
  Carvery“ je na 1280×900 až na y = 2503 px. Není jasné, kdy job klonovat a kdy upravit na místě: změna v kroku 2 a
  „Vygenerovat znovu“ přepíše původní G-code.
  Screenshoty: `ux_screens/JQ-06-result-tables-english.png`, `ux_screens/JQ-13-mobile-regenerate-primary.png`,
  `ux_screens/FT-05-returning-ready-job.png`.
- **Návrh:** hotový krok 5 jako souhrn: „✓ G-code hotový · odhad 5 min · 4 nástroje (T1 V-bit 0.2, T2 fréza 0.8,
  T3 vrták 0.8, T4 vrták 1.0)“ + náhled dráhy + varování. „Sekce programu“, čas po nástrojích, stderr a tools.json pod
  „Podrobnosti pro pokročilé“. „Vygenerovat znovu“ jako sekundární (ghost) tlačítko. Hned pod souhrnem (na mobilu
  ve sticky liště dole) primární „Odeslat do Carvery“ a „Stáhnout“ (viz JA-14).
  (FT-06) U jobu ve stavu `ready` primární „Odeslat do Carvery“ přímo v hlavičce (u oboustranné desky „Odeslat stranu
  A ▾“) a vedle souhrn „naposledy na SD 17. 12. 18:29 · odhad 5 min“. Kroky 1–5 u hotového jobu sbalit (dnes je krok 5
  rozbalený). V kroku 2 hotového jobu nápověda: „Změníš-li nástroj, původní G-code se přepíše. Chceš původní zachovat?
  → Kopie s jinými nástroji“.
- **Priorita:** P1 · **Náročnost:** M (doplněk z FT-06: S)
- **Jednoduchost vs. volnost:** začátečník vidí čas, nástroje a Odeslat, pokročilý má vše o klik dál. Opakované
  frézování stejné desky stojí 1 klik místo 6 scrollů, klon a úpravy zůstávají.
- **Důkaz v kódu:** `index.html:418-440` (job-result), `jobs-board.js:615` („Vygenerovat znovu“ na primárním tlačítku);
  (FT-06) `index.html:283-285` (akce v hlavičce), `jobs-board.js:594` (rozbalení kroků podle stavu).
- **Stav:** implementováno, **ověřeno částečně** (validace kola 1). Hotovo: souhrn „✓ G-code hotový · odhad · N
  nástrojů“, primární „Odeslat do Carvery“ + „Stáhnout“, sekundární „Vygenerovat znovu“, Podrobnosti česky. Chybí:
  (1) „Pořadí nástrojů“ v souhrnu neodpovídá programu (VAL-01); (2) na mobilu 390×844 je Odeslat 1055 px pod
  začátkem detailu (tablet 741 px, na 1280×800 o 6 px pod ohybem). Doplněk z FT-06 (Odeslat v hlavičce hotového
  jobu) nový – řešil by bod 2. Přejmenování „Opakovat“ je v JQ-17.

#### JQ-05: Doplnění zapomenutého souboru nebo opakovaný import vytvoří další desku [BUG]
- **Sloučeno z:** JQ-05, ER-10 (iterace 2).
- **Oblast:** Joby → krok 1.
- **Problém:** Nahrál jsem jen `test-Edge_Cuts.gbr` („! chybí – přední měď“). Výběr souborů už není vidět, je jen
  „Přidat další desku“. Nahraný `test-F_Cu.gbr` vytvoří **druhou desku „test“**, takže job má „2 desky: test, test“
  a obě jsou neúplné. Totéž se stane v ZIPu s různými předponami (`open-Edge_Cuts.gbr` + `test-F_Cu.gbr`). Soubor
  nejde přesunout mezi deskami, zbývá „Odebrat“ a nahrát znovu. Správná cesta (malé „nahrát“ u řádku Přední měď)
  není vidět.
  (ER-10) Stejný ZIP nahraný podruhé (překliknutí, „pro jistotu ještě jednou“) přidá bez upozornění druhou desku
  **stejného názvu** „Můj návrh“ vedle první. Soubory dostanou názvy „…F_Cu.gbr (2)“, takže přípona už není na konci.
  Generování pak vyfrézuje dvě desky.
  Screenshot: `ux_screens/JQ-15-partial-upload-two-boards.png`.
- **Návrh:** (a) Když nové soubory doplňují chybějící role (stejná předpona nebo jediná neúplná deska), doplnit je do
  ní a ukázat „Doplněno do desky test: Přední měď“. (b) Pod neúplnou deskou zóna „Přetáhni sem chybějící soubory“.
  (c) Když import přesto vytvoří víc neúplných desek, nabídnout „Sloučit do jedné desky“. (d) „Přidat další desku“
  zvýraznit, až když jsou všechny desky kompletní. (e, ER-10) Novou desku porovnat podle hashe obsahu s existujícími.
  Při shodě se zeptat: „Deska ‚Můj návrh‘ už v jobu je (stejné soubory). [Přidat další kus] (= Počet kusů 2, kopie se
  nezpracovává znovu) · [Přidat jako samostatnou desku] · [Zrušit]“. Když se shoduje jen název (nový export),
  nabídnout „Nahradit novou verzí“ (JQ-06). Unikátní název dávat před příponu: „Můj návrh-F_Cu (2).gbr“.
- **Priorita:** P1 · **Náročnost:** M (doplněk z ER-10: S–M)
- **Jednoduchost vs. volnost:** běžná chyba „zapomněl jsem .drl“ se opraví přetažením, panel s více deskami zůstane.
  Samostatnou kopii desky si pokročilý může vědomě zvolit.
- **Důkaz v kódu:** `jobs-board.js:163` a dál (přidání desek), `index.html:312`; (ER-10) `carvera_web/jobs.py:1395-1403`
  (`uniq_name` přidá „ (2)“ za příponu), `jobs.py:1419-1431` (deska se přidá vždy).
- **Stav:** nový.

#### JQ-06: Po chybě chybí „Nahrát opravený export“
- **Oblast:** Joby → krok 1 / chyba v kroku 5.
- **Problém:** Hláška říká „Oprav chyby v KiCadu a nahraj soubory znovu.“, v kroku 1 ale už není volba
  ZIP/složka/soubory. Nabízí se jen „změnit“ u jednotlivých souborů, nebo „Přidat další desku“. Kdo exportuje znovu
  celý ZIP, musí desku smazat, nebo založit nový job. Seznam se pak plní joby „test / chyba“ (JQ-12).
- **Návrh:** v hlavičce karty desky tlačítko „Nahradit novým exportem…“ (ZIP / složka / přetažení). Vymění soubory
  a zachová počet kusů, umístění a nastavení. Do textu chyby přidat odkaz „Nahrát opravený export“.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** iterace „oprav v KiCadu → znovu“ na jeden krok.
- **Důkaz v kódu:** `app.js` (text „Oprav chyby v KiCadu a nahraj soubory znovu“), `jobs-board.js:496`
  (`jbRemoveBoard`).
- **Stav:** nový. Souvisí s ER-06 (chyba říká, kde se opravuje) a JQ-05 (ER-10: „Nahradit novou verzí“).

#### JQ-07: Modál „Název desky/jobu“ přerušuje tok
- **Sloučeno z:** JQ-07, JA-16.
- **Oblast:** Joby → po prvním nahrání (PCB i G-code), seznam.
- **Problém:** Po každém prvním nahrání (i neúplném nebo chybném) vyskočí modál s navrženým názvem, který už je
  použitý v hlavičce. Uživatel musí kliknout „Ponechat“. Nad seznamem je navíc pole „Název nového jobu (nepovinné)“,
  takže se na název ptáme dvakrát. Enter v tomto poli job nevytvoří (JA-16).
  Screenshoty: `ux_screens/JQ-03-name-modal.png`, `ux_screens/JQ-09-gcode-name-modal.png`.
- **Návrh:** Modál vypustit. Navržený název použít a v hlavičce ukázat inline „Pojmenováno podle souborů: **blink** ·
  [Přejmenovat]“ (tužka už existuje). Pole „Název nového jobu“ odstranit, nebo schovat do menu u „Nový PCB job“.
  Pokud pole zůstane, Enter = „Nový PCB job“ (případně Ctrl+Enter = G-code job).
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** o klik a jedno rozhodnutí méně, přejmenování zůstane.
- **Důkaz v kódu:** `app.js:1585-1591` (`maybeSuggestName`), `index.html:254-260`.
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (bez modálu, řádek „Pojmenováno podle souborů z KiCadu · Přejmenovat“). *Nekonzistence:*
  JQ-07 navrhuje pole odstranit, JA-16 v něm chce Enter. Platí JA-16, jen pokud pole zůstane.

#### JQ-08: Vrtáky – „díra → čím se udělá“ místo matoucích zaškrtávátek
- **Sloučeno z:** JQ-08, JA-10.
- **Oblast:** Joby → krok 2 „Vrtáky a nástroje“.
- **Problém:** KiCad export má díry 0.8 / 1 / 1.001 / 3.2 mm. UI nabízí čipy „0.8 mm – Drill 0.8 mm ☑“, „1 mm – Drill
  1.0 mm ☑“, „1.001 mm – není v knihovně ☑“ (oranžově, **předem zaškrtnuté**, v panelu i „2 mm – není v knihovně ☑“)
  a „3.2 mm – není v knihovně ☐“. Není jasné, co zaškrtnutí vrtáku mimo knihovnu znamená. Souhrn píše „vrtáky 0.8 mm,
  1 mm, 1.001 mm“. Výsledek je správný (1.001 → T4 1.0 mm, 3.2 → frézuje T2), jen to UI neřekne. Nápověda „Díry se
  zaokrouhlí na nejbližší dostupný vrták; větší díry se frézují.“ neodpovídá pravidlům (přichycení jen v ±0,15 mm,
  frézování od 1,7 mm, jinak chyba). Počty děr nezohledňují kopie (6× test).
  Screenshoty: `ux_screens/JQ-04-drill-chips-1001.png`, `ux_screens/JA-10-dire-vrtaky.png`.
- **Návrh:** tabulka „Díra → čím se udělá“: `0.8 mm ×3 → vrták T3 0.8 mm`, `1 mm ×3 (vč. 1.001) → vrták T4 1.0 mm`,
  `3.2 mm ×1 → frézuje T2 (fréza 0.8 mm)`, `⚠ žádný vrták v toleranci ±0,15 mm`. Průměry v toleranci sloučit do
  jednoho řádku. Zaškrtávátka „mám tento vrták“ jen pro vrtáky z knihovny, pod „Upravit dostupné vrtáky“ (pokročilé).
  Pro průměry mimo knihovnu odkaz „Přidat vrták do knihovny“. Počty celkem za všechny kusy („7 (×6 kopií = 42)“).
  Hint: „Díra se vyvrtá vrtákem do ±0,15 mm, díry od 1,7 mm se frézují, jinak chyba.“ Čísla brát z nastavení (JA-03).
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník vidí výsledek, pokročilý si dál vybírá vrtáky a vidí přesná pravidla.
- **Důkaz v kódu:** `app.js:1415-1431` (`cands` přidá průměry děr mimo knihovnu, `def` je zaškrtne přes
  `sameDiameter`), `app.js:1027-1029`, `index.html:337-339`, `pcbcam/settings.py:33`, `:49`.
- **Stav:** nový. Navazuje VAL-05 (drážka v NPTH jako „1.001 mm – není v knihovně“).

#### JQ-09: Výsledek míchá angličtinu a interní názvy
- **Sloučeno z:** JQ-09, JA-13.
- **Oblast:** Joby → krok 5 (PCB), G-code job.
- **Problém:** Operace „Isolation (front)“, „Milled holes“, „Alignment pin holes“, „Drilling“, „Outline“, typy „VBit“ a
  „Endmill“, stav „pcb2gcode běží…“. Varování obsahují interní cestu „no_outline.zip/test-PTH.drl“. Sloupec „Operace“
  je u G-code jobu prázdný. U oboustranné desky popisuje „Sekce programu“ jen stranu A (chybí izolace zadní mědi a
  obrys). Náhled a statistika se mezi stranami přepínají, sekce ne.
  Screenshoty: `ux_screens/JQ-06-result-tables-english.png`, `ux_screens/JQ-10-gcode-job-no-preview.png`.
- **Návrh:** přeložit ve frontendu: Vrtání, Izolace – přední/zadní měď, Frézované díry, Díry pro kolíky, Obrys;
  V-bit / Fréza / Vrták. „pcb2gcode běží…“ → „Generuji G-code… (obvykle 10–30 s)“. V hláškách jen název souboru bez
  „xxx.zip/“. Prázdný sloupec Operace u G-code jobu skrýt. Tabulky „Nástroje“ a „Sekce programu“ dát pod přepínač
  stran. Sekci programu sbalit do „Podrobnosti programu“ (JQ-04).
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** jen texty a přepínač, detail zůstane.
- **Důkaz v kódu:** `app.js:1335`, `jobs-board.js:576` („pcb2gcode běží…“), `app.js:1615` (TYPE_LABELS jen pro
  knihovnu), `index.html:426-434`, `jobs-board.js:744-755`.
- **Stav:** implementováno, **ověřeno částečně**: PCB job je česky (operace, typy, statistika). Chybí G-code job:
  v Podrobnostech sloupec Typ ukazuje „VBit / Endmill / Drill“, Operace prázdné a hlavičky „TOOL/TOOLY“ jsou anglicky
  (hlavičky viz i KA-02). Text průběhu generování ER-09.

#### JQ-10: Varování „obsahuje jen PTH díry“ téměř u každé desky
- **Oblast:** Joby → krok 5, varování.
- **Problém:** Kdykoli je nahraný jen `*-PTH.drl`, přijde dlouhé žluté varování o NPTH, i když deska montážní díry
  nemá. Uživatel se naučí varování přeskakovat a pak přehlédne důležitá (např. měď přesahuje obrys).
- **Návrh:** snížit na `info`, nebo varovat jen tam, kde obrys / F_Cu naznačují montážní díry (kruh na Edge_Cuts,
  pad bez mědi). Text: „Nahrán jen PTH soubor vrtání – montážní díry (NPTH) se nevyvrtají. Pokud je deska má, přidej
  *-NPTH.drl.“ + tlačítko „nahrát NPTH“.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** méně šumu, informace zůstane.
- **Důkaz v kódu:** `pcbcam/validate.py:468-471`.
- **Stav:** nový.

#### JQ-11: Deska kreslená jen na B.Cu (jediná měď je zadní) končí slepou uličkou
- **Oblast:** Joby → krok 1.
- **Problém:** `test-F_Cu.gbr` s X2 atributem spodní mědi (typická jednostranná THT deska kreslená na B.Cu) se zařadí
  jako „Zadní měď“. U „Přední měď“ je „chybí – frézuje se zadní měď“ a u zadní mědi zároveň „Jednostranná deska:
  zadní měď nepoužij…“. Po „nepoužít“ nezbude žádná měď. Není vidět, proč se soubor pojmenovaný F_Cu bere jako zadní.
- **Návrh:** rozpoznat „jediná měď je zadní“ a nabídnout „Deska má měď jen na spodní straně → frézovat ji zrcadleně
  jako jednostrannou“ (pokud to pcbcam umí, jinak jasně říct, že to nejde a co změnit v KiCadu). Do řádku přidat důvod:
  „podle obsahu souboru (X2: Copper,L2,Bot) je to zadní měď, i když se jmenuje F_Cu“.
- **Priorita:** P2 · **Náročnost:** M (záleží na podpoře v pcbcam)
- **Jednoduchost vs. volnost:** odstraní slepou uličku.
- **Důkaz v kódu:** `jobs-board.js` (texty řádků rolí), `pcbcam/importer.py` (klasifikace X2).
- **Stav:** nový. Souvisí s JQ-01.

#### JQ-12: Seznam jobů – stejné názvy, chybí stav „odesláno“, řazení a úklid
- **Oblast:** Joby → seznam.
- **Problém:** Po pár pokusech je v seznamu 6× „test / chyba“ a 2× „blink“. Klon z „Opakovat“ má stejný název (jen
  detail říká „Kopie jobu blink“). Odeslaný job má stav pořád „připraveno“ (jen meta „odesláno 1×“). Řazení je pevné
  od nejnovějšího. Filtr je jen podle typu. Nepovedené pokusy jde mazat jen po jednom (detail → Smazat → confirm).
  Hledání i prázdný výsledek „Žádný job neodpovídá filtru.“ jsou OK.
  Screenshot: `ux_screens/JQ-11-clone-same-name.png`.
- **Návrh:** klon „blink (2)“ nebo značka „kopie“ v seznamu. Po odeslání čip „na SD 18:29“ (modrý). Filtr čipy
  „Moje · Chyba · Neodeslané“ a řazení (nejnovější / název). Prázdné a chybové joby starší než N dní nabídnout k úklidu
  („Smazat 6 nepovedených pokusů“). Zvážit zakládání jobu až s prvními soubory (JQ-13).
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** přehled na sdíleném stroji s více lidmi.
- **Důkaz v kódu:** `app.js:1025` (STATUS_LABELS), `app.js:1035` (pevné řazení), `jobs.py:1896` (`clone` bez úpravy
  názvu).
- **Stav:** implementováno, **ověřeno částečně**: hotový je jen název klonu („blink (kopie)“, SD „blink_kopie_…“).
  Chybí čip „na SD“, filtry „Moje · Chyba · Neodeslané“, řazení a úklid. Navazuje FT-07 a FT-09 (rozhodnutí R9).

#### JQ-13: Rychlá cesta „přetáhni ZIP kamkoli na Joby“
- **Oblast:** Joby → seznam / prázdný stav.
- **Problém:** Nejdřív „Nový PCB job“ (job vznikne hned jako prázdná „Deska“), pak způsob nahrání. O PCB vs. G-code
  rozhoduje uživatel, i když typ jde poznat z přípony. Prázdný detail na úzkém layoutu píše „Vyber job **vlevo**“,
  ale seznam je nad ním.
  Screenshot: `ux_screens/JQ-01-empty-stacked.png`.
- **Návrh:** velká zóna „Přetáhni sem export z KiCadu (ZIP/složka) nebo G-code (.nc)“ + „Vybrat…“ nad seznamem. Job
  se založí až s prvními soubory a typ se určí z obsahu (`.nc` → G-code job). „Nový PCB job / Nový G-code job“ jako
  menší sekundární volby. Text prázdného stavu „Vyber job v seznamu“.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** o 1–2 kliky a jedno rozhodnutí méně, ruční založení zůstane.
- **Důkaz v kódu:** `index.html:254-266`, `app.js:1279`.
- **Stav:** nový (R3). Souvisí s FT-01 (prázdný stav = „Jak se frézuje deska“) a FT-11 (popisky nových jobů).

#### JQ-14: Automaticky generovat po bezchybném importu
- **Oblast:** Joby → krok 5.
- **Problém:** Po bezchybném importu jsou kroky 2–4 „✓ hotovo“ s výchozími hodnotami, přesto je potřeba sjet ke kroku 5
  a kliknout. Generování trvá ~15 s, čeká se tedy dvakrát.
- **Návrh:** volba (výchozí zapnutá) „Vygenerovat G-code hned po nahrání“: při kroku 1 bez chyb a jedné jednostranné
  desce spustit generování hned, krok 5 ukáže průběh. Změna v krocích 2–4 = „vstupy se změnily – vygenerovat znovu“
  (už existuje). U více desek nebo oboustranné desky ruční spuštění (je potřeba rozmístění).
- **Priorita:** P2 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** běžný případ ZIP → počkat → Odeslat. Pokročilý volbu vypne.
- **Důkaz v kódu:** `app.js:1474` (`btn-generate` jen ručně).
- **Stav:** nový (R2).

#### JQ-15: Náhled dráhy se na začátku nevejde do rámečku [BUG]
- **Oblast:** Joby → krok 5 → „Náhled dráhy nástroje“.
- **Problém:** Po vygenerování je náhled ~120 px uprostřed velkého černého rámečku a legenda je nečitelná. Roztáhne se
  až po „Celá“. Fit se pravděpodobně počítá dřív, než má kontejner rozměr.
  Screenshot: `ux_screens/JQ-07-gcode-preview-not-fit.png`.
- **Návrh:** fit po rozbalení kroku, nebo přes ResizeObserver při první změně velikosti kontejneru. Legendu dát mimo
  SVG (HTML pod náhledem) a česky („T1 V-bit 0.2 – izolace“).
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `carvera_web/static/preview.js` (inicializace view/fit).
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (náhled se po vygenerování vejde do rámečku). Souvisí s JA-11 (stejný modul).

#### JQ-16: Hlavička přetéká a láme se (tablet 768 px, 320 px, zoom 200 %) [BUG]
- **Sloučeno z:** JQ-16 [BUG], ST-14 [BUG], KA-15 (iterace 2, část c [BUG]).
- **Oblast:** hlavička všech stránek (ověřeno na Jobech a Stavu, 721–~1024 px).
- **Problém:** `scrollWidth` 830 px při šířce 768 px. Podnadpis „PCB a G-code úlohy“ se láme po slabikách („PCB / a /
  G- / cod / úlohy“), drobeček „Carvera · přehled“ do tří řádků („Carvera / · / přehled“), „Nahlásit problém“ je
  uříznuté a stránka jde posunout do strany. Vybraný job (`active`) se v seznamu s vlastním scrollem nenaroluje do
  zobrazení.
  Screenshoty: `ux_screens/JQ-14-tablet-header-overflow.png`, `ux_screens/ST-11-usb-lost-mid-job-tablet.png`,
  `ux_screens/ST-12-usb-resumed-tablet.png`.
  Rozšíření z KA-15 (jiné šířky):
  - (a) při 320 px (≈ zoom 400 % / malý telefon) je H1 zkrácený na „S…“, ikony v hlavičce mají přednost před
    nadpisem (stejný problém jako ST-16);
  - (b) při 640×450 (zoom 200 % na notebooku) zabere hlavička + spodní navigace ~28 % výšky;
  - (c) [BUG] při 320 px přetéká „Nový G-code job“ o 17 px vpravo;
  - (d) stránky bez scrollbaru (Historie, Chyby) mají obsah posunutý o šířku scrollbaru, takže hlavička při přepínání
    záložek „poskakuje“.
  Screenshoty: `ux_screens/KA-11-320px-status.png` (a), `ux_screens/KA-03-zoom200-jobs.png`,
  `ux_screens/KA-04-zoom200-status.png` (b); pro (d) srovnej `ux_screens/KA-09-historie-empty.png` a
  `ux_screens/KA-01-library-desktop-light.png`.
- **Návrh:** na 640–1024 px skrýt textové popisky čipů a „Nahlásit problém“ (jen ikona jako na mobilu).
  `.topbar .titles { min-width: 0 }`, pro `.crumb` a podnadpis `white-space: nowrap; text-overflow: ellipsis`, případně
  crumb skrýt už pod 900 px. Po načtení `scrollIntoView({block:"nearest"})` na aktivní položku seznamu.
  Rozšíření z KA-15: (a) na mobilu má nadpis přednost (`min-width`, ikony do menu uživatele, viz ST-16), případně
  vlastní řádek; (b) spodní navigaci při scrollu dolů skrývat a při scrollu nahoru ukázat, nebo při výšce < 500 px
  hlavičku nedělat sticky; (c) tlačítka „Nový …“ pod 360 px pod sebe (`flex-wrap` / `width: 100%`);
  (d) `html { scrollbar-gutter: stable; }`.
- **Priorita:** P2 (rozšíření z KA-15: P3) · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `style.css:107`, `style.css:444` (crumb skrytý jen ≤ 720 px), breakpointy hlavičky,
  `app.js:1046-1060` (render seznamu); (KA-15) `style.css:434-500`, `:603-606`.
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) – původní část (640–1024 px vč. ST-14; hlavička bez zalomení na 1280/1024/901/768/390,
  `scrollWidth` ≤ šířka na všech 6 stránkách). Rozšíření z KA-15 (a–d) nové. Při validaci nalezeno VAL-13 (nadpis
  „S…“ ve stavu Tool na 390 px, stejná příčina jako KA-15 a). Souvisí s LH-15 a ST-16.

#### JQ-17: Drobnosti v kroku 6 a v hlavičce detailu
- **Oblast:** Joby → detail, krok 6.
- **Problém:**
  - Během nahrávání je „Probíhá nahrávání … počkej na dokončení.“ tučně červeně, jako chyba. Pomůcka nad tlačítkem
    má oranžové pozadí varování, i když jde jen o informaci.
  - Hlavička i po odeslání ukazuje „Soubor na SD: blink_RRRRMMDD-HHMMSS.nc“ (šablonu), ne skutečné jméno. Mono řádek
    s ID jobu běžného uživatele nezajímá.
  - Info banner „Kopie jobu „blink“ vytvořena – G-code se generuje.“ zůstane i po dokončení generování a po přechodu
    na jiný job.
  - Z názvu „Opakovat“ / „Upravit a opakovat“ není jasné, že jde o kopii jobu, ne o opakování úlohy na stroji. Znovu
    odeslat stejný G-code jde i tlačítkem „Odeslat“.
  Screenshot: `ux_screens/JQ-08-sending-red-text.png`.
- **Návrh:** stav nahrávání neutrální/modrý se spinnerem a procenty. Pomůcka šedě: „Nahraje se jako nový soubor do
  /sd/gcodes a Controller ho vybere. Spustíš ho v Controlleru.“ Po odeslání „Na SD: /sd/gcodes/blink_20261217-182912.nc
  (17. 12. 18:29)“. ID jobu do „Podrobnosti“. Banner klonu schovat po dokončení generování nebo při změně jobu (LH-14).
  Přejmenovat na „Kopírovat a vygenerovat“ / „Kopírovat a upravit“ (nebo „Kopie ▾“).
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `app.js:901`, `app.js:1129`, `index.html:274-285`, `index.html:445-450`.
- **Stav:** nový. Souvisí s JA-12 (c) (nápověda ze skutečného `sd_name`).

#### JQ-18: Obecný G-code job bez náhledu a odhadu času
- **Oblast:** Joby → G-code job.
- **Problém:** Po nahrání `.nc` je vidět jen tabulka nástrojů z hlavičky („VBit“/„Endmill“, prázdné Operace). Chybí
  náhled, odhad času i počet výměn, i když backend `preview.gcode_svg` / `gcode_stats` má. U G-code z jiného CAMu (bez
  `@FC|TOOL`) uživatel nevidí nic. Vyskočí i modál s názvem (JQ-07).
  Screenshot: `ux_screens/JQ-10-gcode-job-no-preview.png`.
- **Návrh:** stejný blok „Náhled dráhy + Statistika“ jako u PCB. Řádek „Rozsah X 0…20, Y 0…15 mm, Z −0.1…30“ a
  varování při přesahu pracovní plochy 302 × 212 mm (`check_gcode_bounds`).
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** kontrola před odesláním i pro cizí G-code.
- **Důkaz v kódu:** `index.html:412-419` (gcode-inputs bez náhledu), `pcbcam/preview.py` (`gcode_svg`, `gcode_stats`).
- **Stav:** nový.

#### JQ-19: Mobil – dlouhý průvodce a nevhodný výběr souborů
- **Oblast:** Joby na 375×812.
- **Problém:** Hlavička detailu zabere ~400 px (kicker, název, SD šablona, ID, autor, čip, 3 tlačítka) a krok 1 začíná
  na y ≈ 1046. Seznam jobů má vnitřní scroll uvnitř scrollující stránky. Jména souborů se lámou uprostřed
  („blink-Edge_Cuts.gb / r“). „Vybrat složku“ se nabízí i tam, kde `webkitdirectory` nefunguje.
- **Návrh:** na mobilu seznam a detail jako dvě obrazovky (seznam → tap → detail se šipkou zpět). Hlavička: název +
  čip + menu „⋯“ (Opakovat/Smazat). „Vybrat složku“ skrýt bez podpory `webkitdirectory`. Názvy souborů
  `overflow-wrap:anywhere` / ellipsis uprostřed.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** na desktopu beze změny.
- **Důkaz v kódu:** `index.html:300-306`, `style.css` (joblist max-height).
- **Stav:** nový (R3). Zpět z detailu na seznam předpokládá opravu FT-03.

---

### 5.3 Joby – pokročilé (parametry, panel, oboustranná deska)

Rozmísťování více desek je zvládnuté dobře: kopie se rozmístí samy, kolize se ukážou červeně u konkrétní desky a
funguje automatické rozmístění i přichytávání. Navržené rozložení kroku 4 (progressive disclosure):

```
4  Možnosti                                   Jednostranná · M118 · výchozí frézování
   [ ] Oboustranná deska            → po zaškrtnutí: rozměr+tloušťka cuprextitu, „Jak otočíš“ s obrázky, co budeš potřebovat
   [x] Zprávy M118 při výměně nástroje
   [ ] Auto Ext. Out (M331.3)
   ▸ Pokročilé – izolace, díry, pohyby (2 změny oproti výchozím)   [Předvolba: Výchozí ▾]
```

#### JA-01: Volba „Jak desku otočíš“ je zavádějící a chybu otočení nic nezachytí
- **Oblast:** Joby → krok 4 (oboustranná deska), krok 6 pořadí stran.
- **Problém:** `x` v `pcbcam` znamená „zleva doprava (x → W − x)“, tedy otočení kolem **svislé** osy. Popisek „Otočit
  podle osy X“ čte většina lidí jako nahoru/dolů. Kolíky ⌀3 leží na X 50 / Y 3 a X 50 / Y 67 (stock 100×70): při
  otočení zleva doprava se zobrazí samy na sebe, při otočení nahoru/dolů se vymění. Deska tedy **sedne v obou
  případech** a spodní strana se vyfrézuje zrcadlově špatně. Text kroku 6 („desku otoč podle osy X“) ani náhled
  nemají obrázek.
  Screenshoty: `ux_screens/JA-01-moznosti-desktop.png`, `ux_screens/JA-08-nahled-spodni-strana.png`.
- **Návrh:** (a) Volby „Překlopit zleva doprava (kolem svislé osy)“ / „Překlopit odspodu nahoru (kolem vodorovné
  osy)“, každá s malou SVG ikonou desky, šipkou a označeným rohem („A“ vlevo dole → po otočení vpravo dole).
  (b) Stejný obrázek v kroku 6 nad „Strana B“. (c) V náhledu strany B kolíky a přerušovaně obrys strany A.
  (d) Volitelně v `pcbcam` asymetrické kolíky (např. 3 mm a 4 mm, nebo třetí mimo osu) a text „Po otočení musí roh
  označený ● ležet vpravo dole.“ (viz R5).
- **Priorita:** P1 · **Náročnost:** M (popisky a obrázek S, asymetrické kolíky M)
- **Jednoduchost vs. volnost:** srozumitelné bez manuálu, pokročilý nic neztrácí.
- **Důkaz v kódu:** `pcbcam/panel.py:102-107` (mirror_transform), `pcbcam/double.py:1-17`,
  `carvera_web/static/index.html:378-379`, `jobs-board.js:730-733`.
- **Stav:** nový (R5). Pozn.: oboustranná deska zatím nebyla ověřena na skutečném stroji.

#### JA-02 → viz JQ-02
- **Stav:** sloučeno do JQ-02 (c) – zastaralý G-code po změně voleb nebo vrtáků. Bug evidovaný v sekci 3.

#### JA-03: Parametry izolace a frézování ve webu chybí (sekce „Pokročilé“)
- **Oblast:** Joby → krok 4 Možnosti.
- **Problém:** `DEFAULT_SETTINGS` a `SETTING_VALIDATORS` počítají s nastavením (`isolation-width`, `milling-overlap`,
  `extra-passes`, `zmilldrill`, `min-milldrill-hole-diameter`, `zsafe`, `zchange`, `mill-feed-direction`, `offset`,
  `bridges` …). `validate_generate` ale přijímá jen `tools/drills_available/options` a `generate_job` se volá bez
  `settings` a `drill_tolerance`. Pokročilý nesníží šířku izolace (u panelu 7 desek zabere izolace 23 z 33 min,
  výchozí `isolation-width` 5 mm), nepřidá průchod u hrubé mědi a nezmění toleranci ±0,15 mm, to jde jen přes CLI
  `--set`. Že posuvy, otáčky a hloubka jsou v knihovně nástrojů, UI nikde neříká.
- **Návrh:** v kroku 4 sbalený `<details>` „Pokročilé – frézování a izolace“ (shrnutí v hlavičce „výchozí“ / „2
  změny“). U každého pole jednotka, rozsah a šedá výchozí hodnota:
  - Izolace: „Šířka izolace [mm]“ (0 = jeden průchod, výchozí 5), „Překrytí průchodů [%]“ (20 %), „Extra průchody“
    (0–50), „Směr frézování“ (sousledně / nesousledně / libovolně);
  - Díry: „Tolerance vrtáku ± [mm]“ (0,15), „Frézovat díry od průměru [mm]“ (1,7), „Hloubka frézovaných děr [mm]“ (−2);
  - Pohyby: „Bezpečná výška Z [mm]“ (1,5), „Výška pro výměnu nástroje [mm]“ (30);
  - odkaz „Posuv, otáčky a hloubku řezu má každý nástroj ve své kartě → Nástroje“;
  - změněné hodnoty zvýraznit a přidat „Vrátit výchozí“;
  - backend: `selection.settings` validovat přes `pcbcam.settings.SETTING_VALIDATORS`, chybu ukázat u pole.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečníka sbalený blok nezatíží, pokročilý má plnou kontrolu. Výchozí hodnoty
  zůstanou z `DEFAULT_SETTINGS`.
- **Důkaz v kódu:** `pcbcam/settings.py:18-34`, `:124-160`; `carvera_web/jobs.py:1937-1961`, `:2038-2044`.
- **Stav:** nový (R4).

#### JA-04: Pokročilé nastavení nejde uložit a znovu použít (předvolby)
- **Oblast:** Joby → krok 4 (navazuje na JA-03).
- **Problém:** Nastavení jde zopakovat jen přes „Opakovat / Upravit a opakovat“ celého jobu. Auto Ext. Out je výchozí
  vypnuté i v dílně, která ho používá pořád.
- **Návrh:** (a) „Předvolba: Výchozí ▾ / Uložit jako…“ v Pokročilých. Předvolby (tools + options + settings) se uloží
  vedle knihovny nástrojů jako sdílený soubor. (b) Nový job převezme poslední použitou předvolbu a v hlavičce kroku 4
  je vidět, kterou („Předvolba: Jemná izolace“). (c) Výchozí Auto Ext. Out nastavitelný v `carvera-web.conf`. Jde jen
  o volbu G-code (M331.3), ne o ovládání stroje z webu.
- **Priorita:** P3 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník nic nevolí, pokročilý ušetří klikání.
- **Důkaz v kódu:** `carvera_web/jobs.py:98` (WEB_DEFAULT_OPTIONS), `app.js:1328-1329`.
- **Stav:** nový (R4).

#### JA-05: Oboustranná deska – chybí tloušťka polotovaru a příprava kolíků
- **Oblast:** Joby → krok 3 (cuprextit) a krok 4.
- **Problém:** Hloubka zarovnávacích děr se počítá z tloušťky `t` (výchozí 1,6 mm → −3,6 mm), web ji ale zadat
  nedovolí (`validate_stock` přijímá jen `w`, `h`). U 1,0 nebo 2,0 mm desky je hloubka špatně. Že jsou potřeba kolíky
  ⌀3 mm a že se vrtá 2 mm do podložky, se uživatel dozví až z info po vygenerování. Varování „ověř, že fréza ⌀0.8 mm
  má dostatečnou délku břitu“ přichází pozdě.
- **Návrh:** (a) V kroku 3 pole „Tloušťka [mm]“ (výchozí 1,6; jen u oboustranné desky nebo v Pokročilých). (b) V kroku
  4 pod zaškrtávátkem: „Budeš potřebovat: 2 kolíky ⌀3 mm (ocelové nebo dřevěné), podložku, do které se může vrtat
  2 mm, frézu s břitem ≥ 3,6 mm.“ (c) V Pokročilých průměr kolíků a hloubka do podložky (`DEFAULT_PINS`).
- **Priorita:** P2 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** informace dřív, volby schované.
- **Důkaz v kódu:** `carvera_web/jobs.py:190-196`, `pcbcam/double.py:26-35`, `:52`.
- **Stav:** nový (R4).

#### JA-06 → viz JQ-01
- **Stav:** sloučeno do JQ-01 (zadní měď u jednostranné desky, tlačítka u hlášky).

#### JA-07: Oboustranná volba je zablokovaná bez vysvětlení u zaškrtávátka
- **Oblast:** Joby → krok 4.
- **Problém:** Bez rozměru cuprextitu je „Oboustranná deska“ šedá a vysvětlení je až pod oběma prvky malým písmem.
  „Jak desku otočíš“ zůstává aktivní i při vypnuté volbě. Krok 3 u jedné desky hlásí „✓ hotovo“ a cuprextit
  „nepovinný“, takže není důvod se vracet.
- **Návrh:** zaškrtávátko aktivní. Po zaškrtnutí bez stocku inline výběr rozměru cuprextitu (stejný `<select>` jako
  v kroku 3), nebo otevřít krok 3 se zvýrazněním `attn`. „Jak desku otočíš“ skrýt, dokud volba není zapnutá. Úvod
  kroku 3 u oboustranné desky: „Rozměr cuprextitu je nutný – podle něj se umístí kolíky“.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** méně skákání mezi kroky.
- **Důkaz v kódu:** `jobs-board.js:631-660`, `:616-618`.
- **Stav:** nový.

#### JA-08: Hlášky o kolizích jsou pod dlouhým seznamem desek a generování nezastaví
- **Oblast:** Joby → krok 3 Rozmístění (panel).
- **Problém:** Červený rámeček a „⚠ překrývá ‚test (2)‘“ fungují dobře. Souhrnné chyby („Deska blink leží mimo
  polotovar (88..108 × 43.5..58.5 mm …)“) jsou ale až pod seznamem 7 desek, daleko pod plátnem. Krok 5 přitom hlásí
  „Připraveno ke generování“. Souřadnice nic neřeknou a u kopií je 6× stejný řádek X/Y.
  Screenshoty: `ux_screens/JA-05-kolize-mimo-cuprextit.png`, `ux_screens/JA-06-chyby-rozmisteni-pod-seznamem.png`.
- **Návrh:** (a) Souhrn chyb nad plátno (nebo do sticky lišty plátna) s akcí „Rozmístit automaticky“ přímo v hlášce.
  (b) Text: „Deska blink přečnívá cuprextit vpravo o 8 mm.“ (c) Při chybě rozmístění krok 5 „Oprav rozmístění (krok
  3)“ a tlačítko zablokované (provedení společně s JQ-02 a). (d) Kopie sbalit pod návrh („test ×6 ▸“).
- **Priorita:** P2 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** kratší seznam a jasná akce. Souřadnice uvidí, kdo kopie rozbalí.
- **Důkaz v kódu:** `layout-editor.js:85-91`, `:284-287`; `jobs-board.js:556-560`, `:576-583`.
- **Stav:** nový.

#### JA-09: Počátek (work origin) je v kroku 3 popsaný rozporně
- **Oblast:** Joby → krok 3 (jedna deska s cuprextitem).
- **Problém:** Úvod říká „G-code má počátek v levém dolním rohu desky“, nápověda pod plátnem „Počátek (0, 0) je levý
  dolní roh cuprextitu – tam nastav v Controlleru work origin“. S cuprextitem a deskou mimo 0,0 platí druhá věta.
  Omyl znamená frézu mimo materiál.
- **Návrh:** text podle stavu: bez cuprextitu „Work origin = levý dolní roh desky“, s cuprextitem „Work origin = levý
  dolní roh cuprextitu (značka 0,0 v náhledu)“. Stejnou větu i v kroku 6 nad tlačítky odeslání. Jde jen o informaci,
  origin se dál nastavuje v Controlleru.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** jen přesnější text.
- **Důkaz v kódu:** `jobs-board.js:564`, `:616-618`; `layout-editor.js:90`.
- **Stav:** nový.

#### JA-10 → viz JQ-08
- **Stav:** sloučeno do JQ-08 (vrtáky, tabulka „díra → čím se udělá“).

#### JA-11: Kolečko myši nad náhledem „chytí“ stránku a jen zoomuje [BUG]
- **Oblast:** Joby → krok 5 náhled dráhy (a náhled desky v kroku 1).
- **Problém:** Při scrollování stránky se kurzor dostane nad náhled (340–360 px, celá šířka). Stránka se přestane
  posouvat a náhled se oddaluje až na tečku. Z pasti pomůže jen přesunout myš mimo náhled. Na trackpadu je to horší.
  Screenshot: `ux_screens/JA-07-nahled-kolecko-zoom-past.png`.
- **Návrh:** zoom kolečkem jen s Ctrl/⌘ (nebo po kliknutí do náhledu, aktivní stav s rámečkem). Bez modifikátoru
  scrollovat stránku a krátce ukázat „Pro zoom drž Ctrl“ (vzor Google Maps). Tlačítka − + Celá zůstanou.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** přirozené chování stránky, zoom zůstává.
- **Důkaz v kódu:** `carvera_web/static/preview.js:90-92` (`wheel` + `preventDefault`).
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (kolečko bez Ctrl scrolluje stránku + nápověda, Ctrl / klik do náhledu = zoom).

#### JA-12: Odesílání oboustranné desky – stav, pořadí a názvy souborů
- **Oblast:** Joby → krok 6 (oboustranná).
- **Problém:** Po odeslání jen strany A je krok 6 „✓ hotovo“, i když B čeká. Řádek A nemá odznak „odesláno“. Nápověda
  slibuje `JA_oboustranna_RRRRMMDD-HHMMSS.nc`, seznam ukazuje `JA_oboustranna_A_top.nc` a na SD je
  `JA_oboustranna_top_20261217-182916.nc` (písmeno A zmizí). Strana B jde odeslat dřív než A.
  Screenshot: `ux_screens/JA-09-odeslani-strana-A.png`.
- **Návrh:** (a) Stav kroku 6 „1 ze 2 stran odesláno“, hotovo až po obou. (b) U řádku čip „odesláno 18:29 ✓“.
  (c) Název na SD `JA_oboustranna_A_top_…nc` / `…_B_bottom_…nc`, nápovědu generovat ze skutečného `sd_name`.
  (d) Strana B dokud A není odeslaná: sekundární tlačítko s potvrzením „Strana A ještě nebyla odeslána. Opravdu
  odeslat spodní stranu?“ (jen informace u nahrání na SD, stroj se neovládá). (e) U strany B: „Desku otoč (obrázek
  z JA-01), work origin XY neměň, Z můžeš znovu změřit.“
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** jasné pořadí, pokročilý může dál poslat cokoli.
- **Důkaz v kódu:** `jobs-board.js:584-589`, `:727-746`; `pcbcam/double.py:13-15` (Z se smí změřit znovu).
- **Stav:** nový.

#### JA-13 → viz JQ-09
- **Stav:** sloučeno do JQ-09 (překlad operací, tabulky pod přepínačem stran). Sbalení „Sekce programu“ je v JQ-04.

#### JA-14: Stahování výstupů je rozházené
- **Oblast:** Joby → kroky 5 a 6.
- **Problém:** V kroku 5 jsou jen „tools.json“ a „ZIP celého jobu“. „Stáhnout G-code“ je u více výstupů skryté (je
  v kroku 6 u každého výstupu). Jednostranný panel má výstup `merged.nc` (interní název). „tools.json“ je pro běžného
  uživatele nesrozumitelné.
- **Návrh:** v kroku 5 jedna řada „Stáhnout: [G-code ▾ (Strana A / Strana B / vše ZIP)] [Celý job ZIP]“. tools.json
  do menu „Další ▾“. Výstup pojmenovat jako na SD (`<job>.nc`, ne `merged.nc`).
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** méně tlačítek, nic se neztratí.
- **Důkaz v kódu:** `index.html:436-440`, `app.js` (dl-gcode skryté, když `jbRenderOutputs` vrátí true).
- **Stav:** nový. Souvisí s JQ-04 („Stáhnout“ vedle „Odeslat“).

#### JA-15: „Mezera [mm]“ a přidávání desek v kroku 3
- **Oblast:** Joby → krok 3.
- **Problém:** „Mezera [mm]“ nemá vysvětlení (mezi deskami? včetně frézy obrysu 0,8 mm?). Při zvýrazněném výběru
  cuprextitu (`attn`) se pole posune a rozbije řádek. Editor má tlačítka „+ Přidat desku“ a „+ Složka“, která jsou
  skrytá (mrtvý kód).
  Screenshoty: `ux_screens/JA-02-rozmisteni-panel.png`, `ux_screens/JA-03-rozmisteni-mobil.png`.
- **Návrh:** „Mezera mezi deskami [mm]“ s titulkem „mezi obrysy desek; fréza obrysu ⌀0,8 mm se počítá zvlášť“ (podle
  `check_layout` ověřit, zda se průměr frézy počítá). Zarovnat do jednoho řádku i ve stavu `attn`. Mrtvá tlačítka
  odstranit nebo zobrazit. Pod plátno odkaz „+ Přidat další desku (krok 1)“.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** jen srozumitelnost.
- **Důkaz v kódu:** `layout-editor.js:43-58`, `pcbcam/panel.py:333-372`.
- **Stav:** nový.

#### JA-16 → viz JQ-07
- **Stav:** sloučeno do JQ-07 (Enter v poli „Název nového jobu“, pokud pole zůstane).

---

### 5.4 Nástroje

#### LH-01: Chyba při mazání nástroje okamžitě zmizí [BUG]
- **Oblast:** Nástroje → Smazat (koš) u výchozího nástroje.
- **Problém:** Smazání T1 vbit-0.2 (výchozí pro izolaci) server odmítne a `removeTool` ukáže banner „Smazání nástroje:
  …“ s tagem `library`. Hned potom `loadLibrary()` po úspěšném GET zavolá `hideBanner("library")`. Po „OK“ v confirm()
  se nic nestane a uživatel neví proč. Na mobilu je banner navíc mimo pohled.
- **Návrh:** po chybě banner neschovávat (v `loadLibrary` ho neschovávat, nebo pro chybu mazání použít jiný tag).
  Lépe ukázat zprávu u řádku nebo v toastu (LH-14): „T1 V-bit 0.2 mm je výchozí pro izolaci – nejdřív vyber jiný výchozí
  nástroj níže ve ‚Výchozí nástroje rolí‘.“ + skok na tu kartu.
- **Priorita:** P1 · **Náročnost:** S
- **Jednoduchost vs. volnost:** zisk pro všechny.
- **Důkaz v kódu:** `carvera_web/static/app.js:1660-1661` (`hideBanner` v `loadLibrary`), `app.js:1758-1760`.
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (banner „Nástroj nejde smazat…“ zůstane, nástroj zůstane). Navazuje VAL-10 (banner zůstává
  i na jiných záložkách).

#### LH-02: Nepřeložená chyba „Tool 'vbit-0.2' is the default for ['isolation']“ [BUG]
- **Oblast:** Nástroje – zprávy ze serveru.
- **Problém:** Server vrací `Tool 'vbit-0.2' is the default for ['isolation']; change the defaults first`. Pravidlo
  `^Tool (...): ` v `translateLibError` vyžaduje dvojtečku, takže „Tool“ zůstane anglicky a role se ukáže jako
  pythonový seznam `['isolation']`.
- **Návrh:** strukturovaná chyba ze serveru (`code: "tool_is_default", roles: [...]`) a česká věta s `ROLE_LABELS`
  (izolace, obrys …). Rychlá oprava: regex bez dvojtečky a převod `['a', 'b']` na české názvy rolí.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `pcbcam/tool_library.py:434`, `carvera_web/static/app.js:1627-1656`.
- **Stav:** implementováno, **ověřeno částečně**: hláška je česky a s návodem, ale gramatika „je výchozí pro
  izolace“ → má být „pro izolaci“ (ostatní role sedí). Obecné mapování chyb podle `err.code` v ER-11.

#### LH-05: Přidání nástroje = 13 polí včetně interního ID
- **Oblast:** Nástroje → Přidat nástroj.
- **Problém:** Formulář je stále otevřený, takže „Přidat nástroj“ jen posune a zaostří. Typ je až čtvrté pole a výchozí
  je V-bit, i když uživatel přidává frézu. ID musí odpovídat `[a-z0-9][a-z0-9._-]*`. Na „Fréza 0,6“ přijde jen nativní
  bublina „Please match the requested format.“. Povinné „Otáčky“ a „Posuv“ jsou prázdné bez návrhu. Kladnou hloubku
  (0,1) server odmítne. „Úhel V-bitu“ je vidět i u vrtáku, „Krok do hloubky“ a „Zanoření“ tam, kde nedávají smysl.
  Nový řádek se po uložení nezvýrazní a „✓ Uloženo“ je daleko od tabulky.
  Screenshot: `ux_screens/LH-library-desktop.png`.
- **Návrh:** progresivní formulář:
  1. nejdřív **Typ** (segment V-bit / Fréza / Vrták) a **Průměr**;
  2. **ID** a **Název** generovat (`endmill-0.6`, „End mill 0.6 mm“), ID editovatelné jen v „Pokročilé“. Číslo T
     předvyplnit (už dnes);
  3. otáčky, posuv a hloubku předvyplnit z výchozího nástroje stejného typu („převzato z T2 End mill 0.8 mm“), případně
     „Duplikovat“ u řádku;
  4. pole podle typu: úhel jen u V-bitu, krok/zanoření jen u fréz, ostatní pod „Další parametry“;
  5. hloubku přijmout i kladnou a uložit zápornou („Hloubka pod povrch [mm]“);
  6. formulář jako panel/dialog až po „Přidat nástroj“ / „Upravit“, na mobilu celoobrazovkový sheet;
  7. po uložení zvýraznit řádek a zpráva „✓ Přidáno: T5 End mill 0.6 mm“ (LH-14).
- **Priorita:** P1 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník vyplní 2 pole, pokročilý má vše pod „Další parametry“ a ID může přepsat.
- **Důkaz v kódu:** `index.html:477-496`, `app.js:1717-1727`.
- **Stav:** nový.

#### LH-06: „Nastavit jako výchozí pro izolaci“ – oddělená karta, zvláštní tlačítko a tiše ztracená volba
- **Oblast:** Nástroje → Výchozí nástroje rolí.
- **Problém:** Nově přidanou frézu je nutné najít v kartě „Výchozí nástroje rolí“ (při 1024 px dvě obrazovky pod
  tabulkou, při 1440 px vpravo dole), vybrat ji v selectu a kliknout na **zvláštní** „Uložit výchozí“. Bez kliknutí se
  volba při odchodu bez varování zahodí (`renderLibrary` selecty přepíše). Nabídka „nastavit jako výchozí“ chybí po
  přidání i u řádku. Smysl karty není vysvětlený.
- **Návrh:** (a) U řádku menu „⋯“ → „Nastavit jako výchozí pro → izolace / obrys / frézované díry / vrtání“ (jen role
  povolené pro typ). (b) Po přidání: „Použít jako výchozí pro izolaci?“ [Ano]. (c) Selecty ukládat hned po změně
  („✓ Izolace: T5 End mill 0.6 mm“), v souladu s hintem „Změny se ukládají hned“. (d) Podtitulek: „Co se předvybere
  v každém novém jobu – v jobu jde vždy změnit.“
- **Priorita:** P1 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** méně kliků, nic se neztrácí.
- **Důkaz v kódu:** `index.html:499-510`, `app.js:1692`, `app.js:1762-1767`.
- **Stav:** nový.

#### LH-07: Tabulka nástrojů na mobilu – Upravit/Smazat a průměr mimo obrazovku
- **Oblast:** Nástroje, 375–390 px.
- **Problém:** Tabulka se posouvá vodorovně. Vidět jsou T, ID a Název, ale Typ, Ø a akce Upravit/Smazat jsou vpravo mimo
  obrazovku a posun naznačuje jen tenký scrollbar. ID zabírá třetinu šířky. Nad tabulkou je hint s cestou
  `/tmp/.../tool_library.json` a slovem „atomicky“, které dává smysl jen vývojáři.
  Screenshot: `ux_screens/LH-library-mobile.png`.
- **Návrh:** pod 600 px karty: „T1 · V-bit 0.2 mm“ + čipy rolí + „Ø 0,2 · 13000 ot/min · 600 mm/min · −0,1 mm“. Celá
  karta = Upravit, smazání v detailu, ID v detailu. Cestu k souboru do sbaleného „O knihovně“ nebo do patičky („sdílí
  ji i desktopové GUI“).
- **Priorita:** P1 (mobil) · **Náročnost:** M
- **Jednoduchost vs. volnost:** na desktopu zůstane plná tabulka.
- **Důkaz v kódu:** `index.html:468-473`, CSS `hide-sm` schovává jen čísla, ne ID ani akce.
- **Stav:** implementováno, **ověřeno částečně**: pod 600 px karty bez vodorovného scrollu. Chybí: (1) v kartách
  nepopsané hodnoty Zanoření/Krok („– –“, „– 150“) – VAL-08; (2) na 600–~900 px (tablet 768) zůstává tabulka se
  scrollem uvnitř karty a Upravit/Smazat jsou mimo obraz – VAL-09. Velikost dotykových cílů řeší KA-09.

#### LH-13: Úprava nástroje – matoucí „Zrušit úpravu“, rozpracované změny bez ochrany, chybí kdo co změnil
- **Oblast:** Nástroje → formulář.
- **Problém:** „Zrušit úpravu“ je vidět i v režimu přidání. Klik na tužku jiného řádku přepíše rozepsaná data bez
  dotazu. Zápisy do sdílené knihovny nevyžadují jméno (`needsUser` hlídá jen `/api/jobs|feedback`), takže není stopa,
  kdo změnil hloubku izolace.
- **Návrh:** v režimu přidání „Vyčistit“ (nebo tlačítko schovat). Při rozdělané úpravě dotaz „Zahodit změny u T1?“.
  Ukládat `updated_by`/`updated_at` a ukázat v detailu („naposledy upravil Petr, včera“). `X-CW-User` vyžadovat i pro
  zápisy do `/api/library`.
- **Priorita:** P3 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:493`, `app.js:194`, `app.js:1699-1715`.
- **Stav:** nový (R6).

---

### 5.5 Kalkulačka V-bitu

Kalkulačka má jasné kroky 1–3, výsledek srozumitelnou větou a krok „Co změnit“. Zachovat.

#### LH-08: „Otevřít Nástroje“ nevede k úpravě konkrétního nástroje
- **Oblast:** Kalkulačka V-bitu, krok 3 „Co změnit“.
- **Problém:** Kalkulačka správně řekne „u T1 – V-bit 0.2 mm klikni na Upravit a nastav: Průměr 0,154, Úhel 30“
  (Hloubka −0,10 sedí). „Otevřít Nástroje“ ale jen přepne záložku. Uživatel musí najít řádek, kliknout na tužku a
  opsat tři čísla zpaměti. Na mobilu to znamená přepínat tam a zpět.
  Screenshoty: `ux_screens/LH-vbit-desktop.png`, `ux_screens/LH-vbit-mobile.png`.
- **Návrh:** „Upravit T1 s těmito hodnotami“ → `#library/edit/vbit-0.2?diameter_mm=0.154&angle_deg=30&depth_mm=-0.1`.
  Formulář se otevře v režimu úpravy, předvyplní hodnoty a zvýrazní změněná pole („z kalkulačky“). **Uložit** zůstane
  na uživateli, kalkulačka sama nic nezapisuje. U „Tuhle frézu v knihovně nemáš“ obdobně „Přidat V-bit s těmito
  hodnotami“.
- **Priorita:** P1 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** 2 kliky místo opisování, hodnoty jde před uložením upravit.
- **Důkaz v kódu:** `carvera_web/static/vbit.js:217` (`ctx.navigate("library")`), `vbit.js:330-354`.
- **Stav:** ✅ ověřeno v prohlížeči (validace kola 1) (Upravit T1 i „Přidat V-bit s těmito hodnotami“ předvyplní formulář, nic se neuloží samo).

#### LH-09: Kalkulačka a knihovna o sobě nevědí – hrot se neukládá, výchozí V-bit nemá úhel
- **Oblast:** Kalkulačka V-bitu, Nástroje, Job → „Vrtáky a nástroje“.
- **Problém:** Šířku hrotu knihovna nezná. Kalkulačka ji drží jen v localStorage, takže na jiném zařízení je zase
  0,10 a výsledek se tiše liší. Výchozí `vbit-0.2` nemá `angle_deg`, kalkulačka použije 30°. Knihovna tvrdí průměr
  0,2 mm při hloubce −0,1, kalkulačka spočítá 0,154 mm, výchozí data jsou tedy nekonzistentní. Ve formuláři nástroje
  ani v jobu (select „Izolace“) není odkaz na kalkulačku a job neukáže výslednou šířku izolace.
- **Návrh:** (a) Nepovinné `tip_mm` (Hrot) u V-bitu, průměr dopočítat automaticky z úhlu, hrotu a hloubky („Průměr =
  šířka drážky při této hloubce: 0,154 mm – spočítáno“, s možností přepsat). (b) Ve formuláři V-bitu odkaz „Spočítat
  v kalkulačce“. (c) V jobu pod selectem Izolace „šířka izolace ≈ 0,154 mm · hloubka −0,1 mm“ s odkazem. (d) Doplnit
  výchozí knihovnu o `angle_deg` a sladit průměr.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník nemusí rozumět vztahu průměr/hloubka, pokročilý průměr přepíše.
- **Důkaz v kódu:** `vbit.js:109-118` (tip jen v `st.tips`), `vbit.js:197`, `tool_library.json` (vbit-0.2 bez
  `angle_deg`), `index.html:341-345`.
- **Stav:** nový.

---

### 5.6 Historie a statistika

#### LH-03: Opotřebení se počítá jen za zvolené období a nejde vynulovat po výměně
- **Oblast:** Historie a statistika → „Opotřebení nástrojů“.
- **Problém:** `compute_stats` sčítá `cut_length_mm` jen z běhů v rozsahu `date_from..date_to` (výchozí **30 dní**).
  Fréza, která za půl roku uřezala 40 m, ukáže „3 m / 10 m = 30 %“ a přepnutí na „7 dní“ opotřebení „sníží“. Pojem
  „nový kus nasazen“ neexistuje, takže po výměně % zůstane nebo dál roste. Vazba jde přes číslo T: při přidělení T
  jinému nástroji převezme cizí metry.
- **Návrh:** opotřebení oddělit od filtru období a počítat od nasazení: záznam `replaced_at` u nástroje, tlačítko
  „Vyměnil jsem za nový kus“ v Nástrojích nebo Historii. Je to **jen záznam v hubu, ne povel stroji**. Karta
  „Opotřebení (od poslední výměny)“ s datem výměny v podtitulku. Statistika běhů zůstane filtrovaná obdobím.
- **Priorita:** P1 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník dostane správnou odpověď. Pokročilý získá historii výměn (kolik metrů
  vydrží kus → lepší `wear_limit_m`).
- **Důkaz v kódu:** `carvera_web/history.py:551-595`, `carvera_web/static/stats.js:181-212`.
- **Stav:** nový (R6).

#### LH-04: Opotřebení není vidět tam, kde se s nástrojem pracuje
- **Oblast:** Nástroje ↔ Historie.
- **Problém:** Odpověď na „kolik metrů má T2“ je v Historii, ne v Nástrojích, a jen pro nástroje, které v období
  běžely. „limit nenastaven“ nemá odkaz. Tabulka Nástrojů opotřebení neukazuje. Pole „Limit opotřebení (m)“ je
  uprostřed formuláře bez vodítka.
- **Návrh:** (a) V Nástrojích sloupec/mini-pruh „Opotřebení“ („12,3 m · 62 %“, barvy jako v Historii), klik → Historie.
  (b) U „limit nenastaven“ odkaz „Nastavit limit“ (úprava nástroje s fokusem na pole). (c) Hint u pole „např. V-bit
  ~10–20 m, fréza 0,8 mm ~30 m – uprav podle zkušenosti“ (hodnoty určí autor projektu). (d) Volitelně informativní
  karta „Blíží se výměna“ na Stavu.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** odpověď na jedné obrazovce, detail zůstává v Historii.
- **Důkaz v kódu:** `stats.js:189` („limit nenastaven“), `index.html:488`, `app.js:1677-1691`.
- **Stav:** nový. Navazuje na LH-03.

#### LH-10: Prázdná Historie – 4 dlaždice s nulami a 3 prázdné karty
- **Oblast:** Historie a statistika (prázdný stav).
- **Problém:** Nový uživatel vidí „Běhy 0, Dokončeno 0, 0/0, 0 s“ a tři karty „zatím žádné …“ a nedozví se, odkud
  data jsou a proč opotřebení vyžaduje job z hubu a limit. Na mobilu je pod přepínačem období osamocené „Obnovit“,
  přestože se data obnovují sama (SSE).
  Screenshoty: `ux_screens/LH-history-empty-desktop.png`, `ux_screens/LH-history-empty-mobile.png`.
- **Návrh:** při `totals.runs == 0` pro „Vše“ jedna karta: „Zatím tu nic není. Každá úloha spuštěná na Carveře se sem
  zapíše sama – čas, výsledek, kdo ji poslal. Opotřebení nástrojů se počítá u jobů vytvořených tady v hubu; limit
  nastavíš v Nástrojích.“ [Otevřít Nástroje]. Prázdné jen období: „Za 30 dní nic – [Zobrazit vše]“. „Obnovit“ jako
  ikona vedle segmentu, nebo schovat.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `stats.js:120-131`, `stats.js:155-162`.
- **Stav:** nový. Sdílená komponenta prázdného stavu v KA-12.

#### LH-16: Historie – drobnosti pro naplněný stav (z kódu)
- **Oblast:** Historie a statistika.
- **Problém (z kódu):** Řádek běhu je klikací jen s `job_id` a rozdíl je vidět jen kurzorem (na mobilu vůbec).
  „přerušeno“ má čip třídy `tool` (oranžová jako výměna nástroje), což koliduje se Stavem. V opotřebení chybí „zbývá
  ~7,7 m ≈ 6 desek“. Graf je jen v hodinách. Nástroj bez čísla T se zobrazí jako „T?“.
- **Návrh:** u klikacích řádků šipka „›“. Pro „přerušeno“ neutrální/šedý nebo vlastní čip. „zbývá X m“ (případně odhad
  počtu jobů z průměru posledních běhů). „T?“ nahradit názvem.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `stats.js:8-11`, `stats.js:186-206`, `stats.js:237-254`.
- **Stav:** nový.

---

### 5.7 Chyby a nápady

Nahlášení chyby z telefonu zvládneš na dvě klepnutí za ~15 s a diagnostika se přiloží sama („Uloží se pod jménem …“).
Zachovat.

#### LH-11: Změna stavu je pro všechny a vizuálně předbíhá komentáře
- **Oblast:** Chyby a nápady → detail položky.
- **Problém:** Hned pod +1 je „Historie stavu“ s formulářem „Změnit stav / Poznámka / Uložit stav“, komentáře až pod
  ní. Stav („vyřešeno“, „zamítnuto“) smí měnit kdokoli a UI k tomu vybízí. Autor nemůže opravit překlep v názvu ani
  popisu. Chybí „Díky, nahlášeno“. Po odeslání z jiné stránky dialog přenese uživatele na Chyby a on ztratí kontext
  (např. otevřený job).
  Screenshot: `ux_screens/LH-bugs-desktop.png`.
- **Návrh:** (a) Pořadí: popis → +1 → Komentáře → sbalené „Stav a historie“ („nové · od dnes 18:31“), změna stavu za
  odkazem „Změnit stav…“. (b) Autor smí upravit název a popis (např. do 30 min, nebo bez omezení se záznamem
  v historii). (c) Po odeslání zůstat na místě a ukázat toast „✓ Chyba nahlášena – [Zobrazit]“ (LH-14). (d) Při psaní
  názvu „Podobné položky: …“ s +1.
- **Priorita:** P2 · **Náročnost:** S (a, c), M (b, d)
- **Jednoduchost vs. volnost:** správce má stav dál k dispozici, ostatní nejsou zahlceni.
- **Důkaz v kódu:** `index.html:580-608`, `app.js:2128-2157`, `server.py:919-924` (bez edit/delete).
- **Stav:** nový (R6).

#### LH-12: Nahlášení z telefonu – chybí fotka a jsou zde dva prázdné stavy
- **Oblast:** dialog „Nahlásit chybu“ (mobil), stránka Chyby a nápady (< 1100 px).
- **Problém:** (1) U fyzického problému (rozmazaná izolace, zlomený vrták, hláška na displeji Controlleru) je fotka
  nejcennější a nejde přiložit. (2) Placeholder názvu se na 375 px usekne. (3) Pod 1100 px je pod seznamem vždy druhá
  karta „← Zpět na seznam · Vyber položku ze seznamu.“, tedy dva prázdné stavy pod sebou. (4) Nadpis „Chyby a nápady“
  je dvakrát (topbar + intro) a vstupní tlačítka také („Nahlásit problém“ v topbaru a „Přidat“).
  Screenshot: `ux_screens/LH-bugs-mobile-list.png`.
- **Návrh:** (1) Nepovinné „Přidat fotku“ (`<input type=file accept="image/*" capture>`, 1–3 obrázky zmenšené
  v prohlížeči). Nový multipart endpoint musí projít `security_middleware` (`@body_kind("multipart")`) a mít test.
  (2) Placeholder „např. Odeslání visí“. (3) Na úzkém displeji kartu detailu nevykreslovat, dokud není nic vybráno.
  (4) Intro zkrátit na řádek s „+ Nahlásit chybu / nápad“ a bez nadpisu.
- **Priorita:** P2 (fotka), P3 (ostatní) · **Náročnost:** M (fotka), S (ostatní)
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:528-535`, `index.html:552-555`, `app.js:1944-1947`.
- **Stav:** nový (R6). Pole 16 px proti zoomu na iPhonu: KA-11; jednotné vstupy do dialogu hlášení: KA-05.

---

### 5.8 Napříč aplikací

#### LH-14: Jednotný systém zpětné vazby – karta / banner / toast
- **Sloučeno z:** LH-14, ST-03, KA-06 (iterace 2).
- **Oblast:** globální rámec (banner, `tool-card`, `alarm-card`, chipy v hlavičce), Nástroje, Chyby a nápady, Joby.
- **Problém:**
  - *Stejný stav 3–5× naráz (ST-03):* při výměně nástroje je na mobilu nahoře žlutý banner „Výměna nástroje: Je
    potřeba vyměnit tool T2 …“ a hned pod ním karta se stejnou větou, prstenec je až pod ohybem. Při alarmu banner +
    karta + dlaždice „Stroj je v alarmu“ + chip „Alarm“. Při výpadku webu banner + 2 chipy („Web nedostupný“, „Spojení
    s webem ztraceno“) + podtitulek + pill v dlaždici. Na desktopu jsou v hlavičce trvale dva zelené chipy „Připojeno“
    a „Připraveno“.
  - *Nekonzistentní výsledky akcí (LH-14):* uložení nástroje = inline „✓ Uloženo“ pod formulářem. Chyba mazání jde do
    **jediného globálního banneru** a přepíše jiný (např. „Soubor … je v Carveře“). Ten banner na mobilu zabírá čtvrtinu
    obrazovky, dokud ho někdo nezavře. Mazání používá nativní `confirm()` (jiný vzhled než `fb-dialog`,
    `user-dialog`), výchozí role mají vlastní zprávu pod tlačítkem a info banner klonu jobu zůstává (JQ-17).
  - *Dva vzory potvrzení a přejmenování (KA-06):* přejmenování **jobu** má vlastní dialog s náhledem názvu
    (`name-dialog`), přejmenování **desky** v kroku 1 nativní `prompt("Nový název desky:")`. Smazání jobu a odebrání
    desky používají `confirm()`. Ten má v Chromu anglický titulek „localhost:8799 says“, na mobilu vypadá jako
    systémová hláška, nemá červené tlačítko a fokus je na „OK“, takže Enter smaže.
  Screenshoty: `ux_screens/ST-06-tool-change-mobile.png`, `ux_screens/ST-09-alarm-desktop.png`,
  `ux_screens/ST-14-web-offline-desktop.png`, `ux_screens/ST-02-status-idle-desktop.png`.
- **Návrh:**
  - **Karta** pro trvající stav stroje (výměna, alarm). Když je zobrazena `tool-card`/`alarm-card`, banner se stejným
    tagem nezobrazovat (zvuk a notifikace zůstanou).
  - **Banner** jen pro jednorázové události stroje a spojení bez karty (hotovo, zastaveno, nahráno, výpadek USB).
    Při výpadku webu jen sticky banner + šedé hodnoty, chip `#state` skrýt (na mobilu už to tak je).
  - V hlavičce **jeden chip stavu** („Připraveno“, při odpojení „Carvera odpojena“), „Připojeno“ do tooltipu.
  - **Toast** pro výsledky akcí uživatele (pravý dolní roh, na mobilu nad spodní navigací, 4 s, volitelná akce „Zpět“ /
    „Zobrazit“). Validační chyby inline u pole.
  - Mazání přes vlastní `<dialog>`: „Smazat T4 Drill 1.0 mm? Joby, které ho už mají vygenerovaný, se nezmění.“,
    primární tlačítko červené.
  - (KA-06) Jedna komponenta `confirmDialog({title, text, confirmLabel, danger})` a `promptDialog({title, label,
    value})` nad stávajícím `.dialog`. Nadpis = otázka s předmětem („Smazat job „Blink“?“), text = důsledky („Soubory
    už nahrané v Carveře zůstanou.“), „Zrušit“ vlevo s výchozím fokusem, „Smazat“ vpravo (`btn danger-solid`).
    U vratných akcí (odebrání kopie desky) místo potvrzení toast s „Zpět“. Žádné `confirm()` / `prompt()` / `alert()`.
  - Chyba akce se ukazuje u prvku, který ji vyvolal (ER-01), banner jen pro stav stroje a spojení.
- **Priorita:** P2 · **Náročnost:** S (pravidlo pro kartu, banner a chipy) / M (toast a dialog napříč stránkami)
- **Jednoduchost vs. volnost:** méně šumu, uživatel ví, kde hledat výsledek, nic se neztrácí.
- **Důkaz v kódu:** `app.js:411-424` (jediný banner), `app.js:517-519` (notify → showBanner pro tool), `app.js:781-788`
  (tool-card), `app.js:1605`, `app.js:1758`, `index.html:94-95`, `style.css:483-489`; (KA-06) `jobs-board.js:489`
  (`prompt`), `jobs-board.js:502` (`confirm`).
- **Stav:** nový (R7). Dialogy z KA-06 jsou náročnost S (dialog už existuje). Navazují VAL-07 (potvrzení odeslání
  mimo dohled) a VAL-10 (banner jiné stránky zůstává). *Nekonzistence:* ST-03 nechává „nahráno“ jako banner, LH-14 by
  výsledky akcí přesunul do toastu. Navržené pravidlo je v R7.

#### LH-15: Názvy a nadpisy stránek – nekonzistentní a na užších šířkách se lámou
- **Oblast:** navigace a topbar (Kalkulačka, Historie, Chyby a nápady).
- **Problém:** Jedna stránka má tři názvy: „Kalkulačka“ (sidebar), „V-bit“ (mobilní lišta), „Kalkulačka V-bitu“
  (titulek). Při 1024 px se láme „Kalkulačka V-/bitu“ a „Historie a/statistika“ i s dvouřádkovým drobečkem. Na mobilu
  „Kalkul…“. V sidebaru se „Chyby a nápady“ láme na dva řádky.
  Screenshot: `ux_screens/LH-vbit-mobile.png`.
- **Návrh:** sjednotit: titulek „Kalkulačka V-bitu“, na mobilu „V-bit“. Historie: titulek „Historie“, podtitul
  „statistika a opotřebení“. Titulek `white-space: nowrap; text-overflow: ellipsis`, drobeček skrýt pod ~1100 px.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:68`, `app.js:929-931`.
- **Stav:** nový. Řešit společně s JQ-16 (stejné CSS hlavičky) a ST-09 (terminologie).

---

### 5.9 První použití a návrat (iterace 2, FT)

Nováček po zavření „Kdo jsi?“ stojí před stránkou plnou telemetrie (Stav) nebo před seznamem cizích jobů a nikde se
nedozví, co dělá hub a co Controller, ani jak připravit export z KiCadu. Návratové cesty mají tři systémové díry:
Zpět opustí hub (FT-03), volby z kroků 2 a 4 se ztratí (FT-04 → JQ-02) a dva taby nebo dva lidé nad jedním jobem se
nevidí (FT-05 → ER-08). Úklid chybí úplně (FT-09).

#### FT-01: Lehký onboarding přes prázdné stavy („Jak se frézuje deska“ ve 3 krocích)
- **Oblast:** Joby (prázdný detail), Stav (první návštěva).
- **Problém:** Nováček přistane na Stavu s WPos/MPos, Auto Ext. Out (M331.3) a Událostmi. Na Jobech vidí prázdnou
  kartu „Vyber job vlevo nebo vytvoř nový.“. Nikde není řečeno, jak tok vypadá: KiCad export → hub vyrobí G-code →
  pošle ho na SD → v Controlleru nastavíš počátek, spustíš a měníš nástroje. Zmínka „Web stroj neovládá…“ je jen pod
  kruhem na Stavu.
  Screenshoty: `ux_screens/FT-01-first-visit.png`, `ux_screens/FT-02-status-newcomer.png`,
  `ux_screens/FT-03-jobs-newcomer.png`, `ux_screens/FT-06-first-visit-mobile.png`.
- **Návrh:** žádný průvodce, který zkušeným překáží. Prázdný detail jobu (nic nevybráno) nahradit kartou **„Jak se
  frézuje deska“** se třemi ikonami a řádky: (1) „Vyexportuj z KiCadu Gerbery a vrtání (jak? ▸)“ → FT-02; (2) „Tady
  nahraj ZIP → zkontroluj nástroje → Vygenerovat → Odeslat do Carvery“; (3) „V Controlleru nastav počátek na levý
  dolní roh materiálu, spusť úlohu a měň nástroje. Web jen hlídá a upozorní.“ Pod tím primární „Nový PCB job“ a odkaz
  „Mám hotový G-code z jiného CAMu → Nový G-code job“. Uživatel s ≥ 1 vlastním jobem (`created_by` = já) dostane jen
  řádek „? Jak to funguje“. Na Stavu nanejvýš „Nový tady? Začni na záložce Joby“ při 0 jobech.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** začátečník dostane mapu procesu, pokročilý místo prázdné plochy jeden řádek.
- **Důkaz v kódu:** `index.html:267` (`job-empty`), `app.js:1425`.
- **Stav:** nový. Souvisí s JQ-13 (dropzóna, text prázdného stavu), KA-12 (komponenta Empty). Krok 3 karty je jen
  informace, ovládání zůstává v Controlleru.

#### FT-02: Návod k exportu z KiCadu přímo v kroku 1 + ukázková deska
- **Oblast:** Joby → krok 1 „Podklady z KiCadu“.
- **Problém:** Krok 1 nabízí ZIP / složku / soubory, ale neříká, *co* má v exportu být. Pravidla, na kterých
  generování padá (vrstvy, PTH a NPTH v jednom souboru, mm vs. palce, absolutní vs. pomocný počátek, uzavřený
  Edge.Cuts, B.Cu jen u oboustranné desky), zná jen README a hlášky validace, které přijdou až po chybě (JQ-01,
  JQ-02 b, JQ-06).
  Screenshot: `ux_screens/FT-04-new-job-step1.png`.
- **Návrh:** pod volbami zdroje sbalitelné **„Jak exportovat z KiCadu (1 min)“** s checklistem pro KiCad 7–9:
  *Soubor → Vykreslit*, Gerber, vrstvy **F.Cu** a **Edge.Cuts** (B.Cu jen u oboustranné desky); *Generovat soubory
  vrtání*: Excellon, **mm**, „PTH a NPTH v jednom souboru“, počátek **absolutní** (stejný jako u Gerberů); výstupní
  složku zabalit do ZIPu nebo vybrat „Vybrat složku“. K tomu malý obrázek dialogu a tlačítko **„Vyzkoušet na
  ukázkové desce“**, které založí job z `tests/data` (20×15 mm, 3 soubory). Stejný návod linkovat z chybových hlášek
  validace („Jak to opravit v KiCadu ▸“).
- **Priorita:** P1 · **Náročnost:** M (text S, ukázkový job M)
- **Jednoduchost vs. volnost:** sbalené, pokročilého neruší. Začátečník se vyhne nejčastější chybě ještě před nahráním.
- **Důkaz v kódu:** `index.html:300-310` (`src-pick`), `README.md:83-91`, `:100`.
- **Stav:** nový. Souvisí s ER-04 (nápověda „složka, kam KiCad vykreslil Gerbery“) a ER-06.

#### FT-03: Tlačítko Zpět (a gesto zpět na Androidu) opustí hub [BUG]
- **Oblast:** celá aplikace – směrování.
- **Problém:** `showView` i `openJob` volají `history.replaceState`. Ověřeno: Stav → Nástroje → Joby → job A →
  job B a `history.length` je pořád 2, takže Zpět vede na předchozí web. Na telefonu gesto zpět hub zavře (typická
  reakce po otevření detailu pod seznamem, JQ-19). Nekonzistentní: odkazy na Chyby a nápady (`location.hash =
  "#chyby/…"`) a odkaz „Kopie jobu …“ historii přidávají, záložky a seznam jobů ne. Neznámý hash `#foo` zůstane
  v adrese a ukazuje předchozí stránku.
- **Návrh:** pro uživatelskou navigaci (záložka, job, položka zpětné vazby) `pushState` nebo `location.hash = …`
  (router už reaguje na `hashchange`). `replaceState` jen pro normalizaci (neplatné id → `#jobs`, smazaný job,
  neznámý hash → `#status`). Na mobilu pak Zpět z detailu vrátí na seznam.
- **Priorita:** P1 (mobil) / P2 (desktop) · **Náročnost:** S
- **Jednoduchost vs. volnost:** chová se jako každý web, bez nevýhod.
- **Důkaz v kódu:** `app.js:1165` (`showView`), `app.js:1309` (`openJob`), `app.js:2393` (feedback přes `location.hash`).
- **Stav:** nový. Bug evidovaný v sekci 3.

#### FT-04 → viz JQ-02
- **Stav:** sloučeno do JQ-02 (d) – volby kroků 2 a 4 se ztratí po F5 / přepnutí jobu. Bug evidovaný v sekci 3.

#### FT-05 → viz ER-08
- **Stav:** sloučeno do ER-08 (souběžná práce na jednom jobu, rozhodnutí R10).

#### FT-06 → viz JQ-04
- **Stav:** sloučeno do JQ-04 (návrat k hotovému jobu: „Odeslat do Carvery“ v hlavičce, kroky sbalit).

#### FT-07: Najít „svůj“ job – hledání neumí autora, řazení neumí „naposledy použité“, chybí „Pokračovat“
- **Oblast:** Joby → seznam.
- **Problém:** Hledání prochází jen `název + id`. „Integrace“ vrátí „Žádný job neodpovídá filtru.“, přestože 14
  z 15 jobů vytvořil „Tester Integrace“. Podle týmu, názvu souboru (`blink-F_Cu.gbr`) ani SD jména hledat nejde.
  Řadí se pevně podle `created`, takže včerejší, dnes znovu odeslaný job klesá pod dnešní pokusy.
- **Návrh:** (1) Hledat i v `created_by`/`uploaded_by` (jméno a tým), v názvech vstupních souborů a v SD jménu,
  placeholder „Hledat název, autora, soubor“. (2) Výchozí řazení „naposledy použité“ = max(`updated`, `uploaded_at`).
  (3) Nahoře seznamu řádek **„Pokračovat: *blink* · tvůj poslední job · 18:29“** (poslední otevřený nebo vytvořený
  job aktuálního uživatele, localStorage). Stejný odkaz na Stavu, když je stroj Idle.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** běžný návrat je 1 klik, plný seznam a filtry zůstávají.
- **Důkaz v kódu:** `app.js:1181` (řazení podle `created`), `app.js:1190` (filtr hledání).
- **Stav:** nový. Navazuje na JQ-12 (čip „Moje“, volba řazení; v implementaci).

#### FT-08: Sdílení odkazu na job – deep link funguje, ale nedá se zkopírovat
- **Oblast:** Joby → hlavička detailu; titulek dokumentu.
- **Problém:** `#jobs/<id>` funguje i v čistém profilu a neexistující id ukáže srozumitelný banner. Ale (a) v UI není
  „Kopírovat odkaz“ a na telefonu / v PWA není adresní řádek vidět; (b) `document.title` je mimo běh stroje vždy
  „Carvera Hub“; (c) odkaz z `localhost:8765` kolegovi na jiném počítači nefunguje.
- **Návrh:** vedle tužky u názvu ikona „Kopírovat odkaz“ (`navigator.clipboard`, fallback výběr textu) a toast „Odkaz
  zkopírován – kolega uvidí job blink“. Na `localhost` nabídnout odkaz s LAN adresou z `/api/info`. Titulek: (b)
  sloučeno do KA-13 (4), u detailu jobu ve tvaru „blink · Joby – Carvera Hub“; stav stroje (%, ⚠) má přednost.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `app.js:951` (titulek jen podle stroje).
- **Stav:** nový. Část (b) řešit s KA-13.

#### FT-09: Úklid – žádné hromadné mazání, archiv ani přehled místa
- **Oblast:** Joby (a data na notebooku u stroje).
- **Problém:** Smazat jde jen otevřený job přes `confirm()`, natrvalo a bez koše. Ve scratch datech má 18 jobů 59 MB,
  panel se 7 deskami („JA panel“) 18 MB, z toho 17 MB je `out/` s mezisoubory pcb2gcode v `_pcbcam_boards/bN/` a
  0,8 MB `.preview/`. Velikost ani stáří nejsou vidět a nic se neuklízí samo. Za semestr sdíleného stroje to mohou
  být stovky jobů a jednotky GB.
- **Návrh:** (1) **Archivovat** jako výchozí akce: job zmizí ze seznamu (filtr „Archiv“), zůstanou vstupy, finální
  `.nc` a meta, mezisoubory pcb2gcode a `.preview` se smažou. Smazat jen z archivu nebo s potvrzením. (2) Karta
  **„Úklid“**: „Rozpracované a chybné starší 14 dní: 9 jobů · 41 MB [Archivovat vše]“, celkové a volné místo na disku.
  (3) Na serveru po úspěšném generování mazat `_pcbcam_boards/*` kromě toho, co je potřeba pro náhled, a hlídat limit
  disku (varování na Stavu při < 1 GB). (4) Volitelně „Vrátit“ 10 s po smazání / archivaci (toast místo `confirm`,
  LH-14).
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** seznam zůstane krátký bez ztráty dat, pokročilý může dál mazat natrvalo.
- **Důkaz v kódu:** `app.js:1765` (`confirm` + DELETE), `carvera_web/jobs.py` (smazání = přejmenování a `rmtree`,
  bez archivu).
- **Stav:** nový – **čeká na rozhodnutí R9** (mazání dat). Navazuje na JQ-12 („Smazat N nepovedených pokusů“).

#### FT-10: Sdílený notebook u stroje – jméno patří prohlížeči, ne člověku
- **Oblast:** globální identita (chip v hlavičce), Joby, Odeslat.
- **Problém:** Jméno je v `localStorage` (`cw.user`). Na notebooku u Carvery, kde se lidé střídají, vytvoří nebo odešle
  job další člověk pod jménem předchozího („Na SD nahrál: Tester Integrace“). Chip vpravo nahoře je jediný signál a
  u akcí, které jméno zapisují, se nic neověřuje. ST-07 řeší opakované ptaní, tohle je opačný problém.
- **Návrh:** (1) U akcí, které zapisují identitu (hlavně „Odeslat do Carvery“ a „Nový job“), nenápadný řádek „jako
  *Tester Integrace* · [Nejsem to já]“. (2) V „Kdo jsi?“ posledních 5 jmen na tomto zařízení (přepnutí jedním klikem).
  (3) Volitelně na zařízení, kde hub běží na `localhost`, jméno po 4 h nečinnosti zašednout a při další zapisující
  akci se zeptat znovu (R6).
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** osobní zařízení beze změny, u sdíleného stroje přesnější Historie a statistiky.
- **Důkaz v kódu:** `app.js:138`, `:147`, `:318` (`cw.user` v localStorage), `requireUser` (jen když jméno chybí).
- **Stav:** nový (část 3: R6).

#### FT-11: Mentální model – „jen čtení stroje“ a tlačítka nových jobů bez vysvětlení
- **Oblast:** sidebar (brand), Joby → „Nový PCB job“ / „Nový G-code job“, Stav.
- **Problém:** Podtitul „lokální hub · jen čtení stroje“ je pravdivý pro stroj, ale nováček z něj vyčte, že hub nic
  nedělá (hlavní funkcí je výroba G-code a nahrání na SD). Na mobilu podtitul není vidět. „Nový G-code job“ neříká,
  k čemu je (hotový `.nc` z jiného CAMu), ani že neumí náhled (JQ-18).
- **Návrh:** podtitul „příprava G-code · sledování stroje“. Pod tlačítky nových jobů krátké popisky „z Gerberů
  KiCadu“ / „hotový .nc z jiného CAMu“. Na Stavu místo „Web stroj neovládá – …“ věta o rozdělení rolí: „Tady sleduješ
  stroj. Spuštění, výměnu nástroje, alarmy a odsávání děláš v Controlleru.“ Pokud se přijme JQ-13, stačí popisky
  u sekundárních voleb.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:63`, `index.html:258-259`.
- **Stav:** nový.

#### FT-12: Informační architektura navigace – 6 rovnocenných záložek
- **Oblast:** sidebar a mobilní spodní lišta.
- **Problém:** Stav · Joby · Nástroje · Kalkulačka (V-bit) · Historie · Chyby a nápady mají stejnou váhu, i když se
  používají velmi různě často (běžný den: Joby → Stav → občas Nástroje). Kalkulačka se otvírá jen při nastavování
  V-bitu a výsledek patří do knihovny (LH-08, LH-09). Historie obsahuje opotřebení (LH-04 ho chce u nástroje). „Chyby
  a nápady“ má i vstup v hlavičce. Na 390 px je dole 6 ikon po ~60 px a popisky „V-bit“, „Chyby“ jsou kryptické (LH-15).
  Screenshot: `ux_screens/FT-07-jobs-mobile-newcomer.png`.
- **Návrh:** varianty A (seskupit, S) / B (4 záložky, Kalkulačka pod Nástroji, M) / C (3 záložky podle úkolu, L) a
  otázka výchozí stránky – viz **rozhodnutí R8**.
- **Priorita:** P2 (rozhodnutí), implementace podle varianty · **Náročnost:** A = S, B = M, C = L
- **Jednoduchost vs. volnost:** B a C zjednoduší orientaci, všechny funkce zůstanou, jen o úroveň níž.
- **Důkaz v kódu:** `index.html:65-72` (nav), `app.js` `route()` (`PAGE_ROUTES`).
- **Stav:** nový – čeká na rozhodnutí R8.

**Dobré, zachovat:** deep link `#jobs/<id>` funguje i v čistém profilu, neexistující id ukáže srozumitelný banner.

---

### 5.10 Chybové a hraniční stavy (iterace 2, ER)

Hlášky `pcbcam/validate.py` jsou česky, konkrétní a říkají, co udělat v KiCadu. Odesílání do Carvery je dobře
chráněné (blokace s důvodem, dvojklik neodešle dvakrát, CSRF se obnoví samo). Slabá místa jsou na cestě od chyby
k nápravě: chyba se ukáže tam, kam uživatel nekouká, posílá do KiCadu, i když se opravuje ve webu, některé soubory
zmizí bez vysvětlení a neuložená změna rozmístění se tiše nepoužije. Strojové stavy (připojení, Idle, běžící úloha)
patří do 5.1.

#### ER-01: Výsledek kliknutí na „Vygenerovat G-code“ není vidět (banner je 2600 px nad tlačítkem)
- **Oblast:** Joby → krok 5 (a další akce v dolní části průvodce).
- **Problém:** Chyba volání (server nedostupný, „Job neexistuje“, „Job se už generuje“, „Vyber aspoň jeden dostupný
  vrták.“) jde jen do globálního `#banner` nahoře, který není sticky. Po kliku byl `top = −2648 px` při výšce okna
  768 px. Uživatel vidí, že se nic nestalo, a klikne znovu. Krok 6 to dělá správně (banner i inline `send-msg`).
  Screenshot: `ux_screens/ER-01-generovani-chyba-banner-mimo-obrazovku.png`.
- **Návrh:** chyby akcí kroku 5 inline pod tlačítko (`gen-state` nebo nový `gen-msg` se stejnou logikou jako
  `send-msg`, `role="alert"`), např. „✗ Generování se nespustilo: web server neodpovídá. Nic se neuložilo – zkus to
  znovu za chvíli.“ Pravidlo: chyba se ukazuje u prvku, který ji vyvolal, banner jen pro stav stroje a spojení
  (LH-14, R7). Toast vpravo dole by stačil také, hlavní je, aby byl ve viewportu.
- **Priorita:** P1 · **Náročnost:** S
- **Jednoduchost vs. volnost:** pomůže všem.
- **Důkaz v kódu:** `app.js:1480-1492` (`btn-generate.onclick` → `showBanner`), `app.js:1501-1517` (send – inline),
  `index.html:104` (`#banner` není sticky).
- **Stav:** nový.

#### ER-02: „Soubory jsou mezi nepoužitými“, ale žádný seznam nepoužitých není [BUG]
- **Oblast:** Joby → krok 1 (nahrání obrázku, PDF, readme, ZIPu bez Gerberů).
- **Problém:** Po nahrání `obrazek.png` nebo `bez_gerberu.zip` krok 1 červeně píše „Žádná nová deska – soubory jsou
  mezi nepoužitými.“, sekce „Nepoužité soubory (N)“ se ale neukáže. Server soubory s příponou mimo
  `KEEP_UNASSIGNED_EXT` zahodí (`job.unassigned = []`) a frontend dá přednost prázdnému `unassigned` před
  `import_report.ignored`, kde jsou důvody („dokument / obrázek – pro frézování se nepoužívá“, „nerozpoznaný soubor“).
  Po chybě zůstane v seznamu prázdný job (JQ-12/JQ-13).
  Screenshot: `ux_screens/ER-02-zip-bez-gerberu-neni-seznam.png`.
- **Návrh:** (1) V `jbRenderImport` ukázat zahozené soubory z `import_report.ignored`, které nejsou v `unassigned`,
  jako needitovatelný seznam „Nepoužito: obrazek.png – obrázek, readme.txt – nerozpoznaný soubor“. (2) Text podle
  situace: „Žádná deska – v ZIPu jsou jen 2 soubory, které nejsou Gerber ani vrtání (obrazek.png, readme.txt). V KiCadu:
  Soubor → Výrobní výstupy → Gerbery + Vrtací soubory.“
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** začátečník hned vidí, že nahrál špatný ZIP.
- **Důkaz v kódu:** `jobs-board.js:182` (text), `:230` (`Array.isArray(j.unassigned) ? j.unassigned : rep.ignored`),
  `carvera_web/jobs.py:1433-1438` (uloží se jen `KEEP_UNASSIGNED_EXT`).
- **Stav:** nový. Bug evidovaný v sekci 3.

#### ER-03: Prázdný soubor → „✗ Chybí soubory (pole 'files').“ [BUG]
- **Oblast:** Joby → krok 1.
- **Problém:** KiCad umí při exportu prázdné vrstvy nebo přerušeném zápisu vytvořit 0B soubor. Server prázdné soubory
  potichu přeskočí (`if size == 0: continue`) a pak hlásí technické a nepravdivé „Chybí soubory (pole 'files').“. Pod
  tím zůstane stará chyba předchozího importu, takže jsou na obrazovce dvě různé chyby. Skryté soubory (`.DS_Store`,
  `~`) se přeskakují stejně – to je správně, jen by měly mít vlastní text.
  Screenshot: `ux_screens/ER-03-prazdny-soubor-chybi-pole-files.png`.
- **Návrh:** server si přeskočené soubory zapamatuje (`skipped: [{name, reason: "prázdný"}]`). Když zbyde 0 souborů,
  vrátí `empty_file`: „Soubor prazdny-F_Cu.gbr je prázdný (0 B). V KiCadu zkontroluj, že je vrstva při vykreslení
  zaškrtnutá, a exportuj znovu.“ Při nové akci starou chybu importu smazat (nebo označit „předchozí nahrání“).
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `carvera_web/server.py:284-288` (přeskočení 0 B), `:305` („Chybí soubory (pole 'files').“).
- **Stav:** nový. Bug evidovaný v sekci 3. Souvisí s ER-11 (texty chyb).

#### ER-04: Složka KiCad projektu s velkým nesouvisejícím souborem shodí celý import
- **Oblast:** Joby → krok 1 → „Vybrat složku“ / přetažení složky.
- **Problém:** Uživatel podle nápovědy „složka, kam KiCad vykreslil Gerbery“ často vybere celý projekt s 3D modely
  (`.step`/`.wrl`, desítky MB), `*-backups/*.zip`, PDF a obrázky. Ověřeno: složka s `3d/konektor.step` (25 MB)
  a Gerberem → `413 „Soubor projekt/3d/konektor.step je větší než 20 MB.“` a **nic** se neimportuje. Klient posílá
  vše kromě skrytých souborů. Totéž hrozí s limitem 300 souborů a se zbytečným nahráváním desítek MB přes Wi-Fi.
- **Návrh:** (1) V `jbCleanFiles` u složek a přetažení vynechat přípony, které nejsou CAM (`.step .wrl .kicad_* .pdf
  .png .jpg .bak .lck` …), a soubory nad limit. ZIP se posílá celý. (2) Server: soubor nad limit, který podle přípony
  není Gerber/vrtání, přeskočit s důvodem místo chyby celého požadavku. (3) Ve stavu kroku 1: „Nahráno 9 souborů,
  vynecháno 37 (3D modely, zálohy, dokumenty).“ s rozbalitelným seznamem.
- **Priorita:** P1 (složka projektu je přirozená volba a končí neprůhlednou chybou) · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** začátečník může vybrat „cokoliv z projektu“. Pokročilý dál nahraje nestandardní
  přípony přes „Vybrat soubory“.
- **Důkaz v kódu:** `carvera_web/server.py:269-283` (limit = výjimka pro celý upload), `jobs-board.js:43-45`
  (`jbCleanFiles` filtruje jen skryté soubory), `index.html` (text „složka, kam KiCad vykreslil Gerbery“).
- **Stav:** částečně implementováno – pcbcam část implementována (implementační session), čeká na validaci. Chybí
  napojení ve webu (filtr v `jbCleanFiles`, přeskočení velkých souborů na serveru, souhrn „vynecháno N“).

#### ER-05: Neuložené rozmístění se tiše nepoužije – vygeneruje se se starým [BUG]
- **Oblast:** Joby → krok 3 → krok 5.
- **Problém:** Cuprextit 150 × 5000 mm: server uložení odmítl, editor ukázal malým písmem „✗ Pole stock musí být číslo
  1 až 1000.“, ale plátno dál kreslí 150 × 5000. Hlavička kroku 3 říká „✓ hotovo · cuprextit 100.5 × 80 mm“ (starý
  uložený stav). „Vygenerovat G-code“ prošlo a G-code vznikl pro 100,5 × 80 bez varování. Stejně dopadne každé
  neúspěšné uložení (výpadek Wi-Fi, restart serveru, X/Y mimo ±2000). Editor má `flush()`, ale nikdo ho nevolá. Po
  obnovení spojení se uložení samo nezopakuje.
  Screenshot: `ux_screens/ER-05-neulozene-rozmisteni-generovano-se-starym.png`.
- **Návrh:** (1) Před generováním zavolat `JB.layout.flush()`. Když selže, generování nespustit a ukázat inline
  (ER-01): „Rozmístění není uložené (✗ …) – oprav ho v kroku 3.“ (2) Dokud `rev !== savedRev`, hlavička kroku 3
  „! neuloženo“ místo „✓ hotovo“ a krok 5 zablokovaný se stejným textem. (3) Po `setOffline(false)` uložení zopakovat.
  (4) Rozměr validovat už v klientu: max 1000 mm, nad 302 × 212 mm varovat „větší než pracovní plocha Carvery –
  frézovat se bude jen část“, pole `aria-invalid` s rozsahem (KA-10).
- **Priorita:** P1 (deska se vyfrézuje jinde, než uživatel vidí) · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `layout-editor.js:446-466` (`save` jen nastaví text chyby), `:488-495` (`onStockInput` bez horní
  meze), `:571` (`flush` nevolaný), `app.js:1480-1492` (generate bez flush).
- **Stav:** nový. Bug evidovaný v sekci 3. Stejná rodina jako JQ-02 („hotovo“ neodpovídá nastavení), tady je příčinou
  selhané uložení; blokaci kroku 5 provést společně s JQ-02 (a) a JA-08 (c).

#### ER-06: Každá chyba generování radí „Oprav chyby v KiCadu“, i když se opravuje ve webu
- **Oblast:** Joby → krok 5 (chyba generování).
- **Problém:** Deska leží mimo cuprextit (chyba rozmístění v kroku 3), nadpis chyby ale zní „**Vstupní soubory neprošly
  kontrolou – G-code nevznikl.** Oprav chyby v KiCadu a nahraj soubory znovu.“ Totéž u „deska větší než pracovní
  prostor“ (řeší otočení / rozmístění), chybějícího vrtáku (krok 2) a B.Cu u jednostranné desky (krok 4). Hláška
  míchá termíny (UI „cuprextit“, chyba „polotovar“) a rozsahy jsou ve tvaru „168.5..188.5“.
  Screenshot: `ux_screens/ER-04-chyba-rozmisteni-radi-opravit-v-kicadu.png`.
- **Návrh:** podle `code` nálezu určit, kde se chyba opravuje, a dát nadpis a tlačítko:
  `board_outside_stock`, `board_overlap`, `board_too_large` → „Oprav rozmístění v kroku 3“ [Otevřít krok 3];
  `drill_*` bez vrtáku → „Vyber vrtáky v kroku 2“; `back_*` → krok 4; `outline_open`, `drill_outside_board`,
  `front_empty` … → „Oprav v KiCadu a nahraj opravený export“ (tlačítko z JQ-06). Obecný nadpis „G-code nevznikl –
  1 chyba k opravě“. V pcbcam sjednotit „polotovar“/„cuprextit“ (R11) a čísla formátovat `cs-CZ` (KA-01).
- **Priorita:** P1 · **Náročnost:** S (mapa kód → krok v `renderJobError`)
- **Jednoduchost vs. volnost:** začátečník dostane jednu přesnou akci, pokročilý vidí kódy a detaily jako dnes.
- **Důkaz v kódu:** `app.js:1411-1416` (pevný text pro každý `validation`), `pcbcam/panel.py:364-369` (texty
  „polotovar“).
- **Stav:** nový. Souvisí s JQ-06 a JQ-02 (b).

#### ER-07: Deska na výšku (200 × 280 mm) je odmítnutá, i když se po otočení o 90° vejde [BUG]
- **Oblast:** pcbcam kontrola vstupů → krok 5; krok 3 (otočení).
- **Problém:** `check_inputs` porovnává šířku s 302 a výšku s 212 bez ohledu na orientaci. Deska 200 × 280 mm dostane
  error „Deska 200 × 280 mm je větší než pracovní prostor Carvera Air (302 × 212 mm).“. Ověřeno: stejná chyba přijde
  i přes `generate_job(boards=[{…, placement: {rot: 90}}], stock={w: 300, h: 210})`, protože panelová cesta
  `board_too_large` nepřeskakuje (přeskakuje jen `board_size`, `origin_shifted`). Hláška neříká, co dělat.
- **Návrh:** v `check_inputs` error jen při `max(w,h) > 302 or min(w,h) > 212`: „Deska je větší než pracovní prostor
  (302 × 212 mm) v obou orientacích – rozděl ji nebo zmenši.“ Když se vejde jen otočená, warning „Deska se vejde jen
  otočená o 90° – otoč ji v kroku 3 (R).“ a skutečnou kontrolu nechat `panel.check_layout` (počítá s `rot`).
  V panelové cestě přidat `board_too_large` do `skip_codes`. U jednodeskového jobu bez cuprextitu může web otočení
  nabídnout sám.
- **Priorita:** P2 (deska na výšku dnes nejde vyfrézovat vůbec) · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `pcbcam/validate.py:513-515`, `pcbcam/job.py:887` (`skip_codes=("board_size", "origin_shifted")`).
- **Stav:** implementováno – čeká na validaci (implementační session). Bug evidovaný v sekci 3.

#### ER-08: Souběžná práce dvou lidí (nebo dvou tabů) na jednom jobu – změny ostatních nejsou vidět
- **Sloučeno z:** ER-08, FT-05.
- **Oblast:** Joby → detail jobu, seznam jobů.
- **Problém:** Server rozesílá přes SSE jen `job_generated`. Mutace nekontrolují verzi (`meta["updated"]` se zapisuje,
  nikdo ho nečte), takže vyhrává poslední zápis. Ověřeno s druhým uživatelem přes API i se dvěma taby:
  - (a) kolega job přejmenoval → u mě po 12 s seznam i detail pořád ukazují starý název;
  - (b) kolega job smazal → můj plný detail, klik „Vygenerovat“ → banner mimo obrazovku (ER-01) „Generování: Job
    neexistuje.“, teprve po reloadu „Job neexistuje (mezitím smazán?).“;
  - (c) rozmístění ukládá všechny pozice a rozměr cuprextitu najednou, takže při souběžné úpravě změny prvního tiše
    zmizí;
  - (d) když kolega spustí generování, můj detail o tom neví a moje nahrání skončí „Job se právě generuje – soubor se
    neuložil“;
  - (e, FT-05) generování z druhého tabu pošle *jeho* lokální výběr nástrojů (JQ-02 d) a přepíše výsledek kolegy.
  Reálný případ: kolega upravuje job z notebooku u stroje, autor ho mezitím ladí z kanceláře.
- **Návrh (od nejlevnějšího, viz R10):**
  1. SSE `job_updated {job_id, by, what}`, `job_deleted {job_id, by}` a `job_generating`. Seznam se obnoví, otevřený
     detail také, pokud v něm nic nerozepisuju. Jinak lišta „Petr (tým X) právě změnil tento job – [Načíst změny]“.
  2. Po smazání lišta „Job smazal Petr v 18:47.“ a zamknout akce (místo chyb po kliknutí).
  3. Mutace s `if_updated` / `rev` jobu, rozmístění jen se změněnými deskami. Server při nesouladu vrátí **409** →
     „Rozmístění mezitím změnil Petr – [Načíst jeho verzi] [Přepsat mou]“.
  4. Volitelně měkká přítomnost „Taky tu: Petr“ přes SSE (bez zámků).
- **Priorita:** P2 (víc lidí u jedné Carvery je hlavní důvod existence hubu) · **Náročnost:** M (1–2), L (3–4)
- **Jednoduchost vs. volnost:** jednotlivec nic nepozná, tým nepřijde o práci.
- **Důkaz v kódu:** `carvera_web/server.py:551`, `:556` (jediná job událost), `layout-editor.js:433-455`,
  `carvera_web/jobs.py:1631-1652` (`set_layout` bez kontroly verze).
- **Stav:** nový – čeká na rozhodnutí R10. Nové SSE události ani endpointy nesmí obejít `security_middleware`.

#### ER-09: Generování – chybí uplynulý čas, ujištění „můžeš odejít“ a ohlášení konce jinde
- **Oblast:** Joby → krok 5; ostatní stránky.
- **Problém:** Během generování je jen čip „pcb2gcode běží…“ / „generuje se…“ bez času a odhadu. Panel s více deskami
  trvá desítky sekund (limit pcb2gcode je 600 s) a uživatel neví, jestli se něco děje a jestli může odejít (může,
  generování běží na serveru). Když přejde jinam, konec i chyba se ohlásí jen řádkem v Událostech na Stavu. Zrušit
  generování nejde.
- **Návrh:** (1) U čipu běžící čas „pcb2gcode běží… 0:12“ a pod ním „Generuje se na serveru – můžeš zavřít stránku
  nebo pracovat dál, ozvu se.“ (2) Když job dogeneruje a ten, kdo klikl, není v detailu: toast „‚Blink‘: G-code je
  hotový – [Otevřít]“ / „‚Blink‘: generování selhalo – [Zobrazit chybu]“, případně notifikace prohlížeče (ST-02).
  (3) Pokročilé: „Zrušit“ = ukončit podproces pcb2gcode na serveru (stroje se netýká) – nejdřív posoudit, zda to
  stojí za to.
- **Priorita:** P2 · **Náročnost:** S (1–2), M (3)
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `app.js:582-586` (`job_generated` → jen `log`), `:1203` (polling 1,5 s), `:1335`.
- **Stav:** nový. Text průběhu sladit s JQ-09 („Generuji G-code… (obvykle 10–30 s)“) a komponentou Loading (KA-12).

#### ER-10 → viz JQ-05
- **Stav:** sloučeno do JQ-05 (e) – opakovaný import téhož exportu vytvoří identickou desku.

#### ER-11: Technické a nesjednocené texty chyb
- **Oblast:** Joby (celé), obecně `api()`.
- **Problém:** Texty viděné během testu: „Chybí soubory (pole 'files').“ (ER-03); „Pole stock musí být číslo 1 až
  1000.“ a obdobně „Pole placement…“ / „Pole spacing…“ (interní názvy polí); v G-code jobu po nahrání ZIPu z KiCadu
  „Nepovolená přípona '.zip'. Povolené: .nc, .gcode, .cnc, .tap“ (neřekne, že jde o podklady pro PCB job); výpadek
  spojení dvakrát jinak („Web server nedostupný“ vs. „Spojení s web serverem selhalo“) a ani jedna neříká, jestli se
  akce provedla; „Job neexistuje.“ bez „mezitím smazán“.
- **Návrh:** ve frontendu mapovat podle `err.code` (stejný vzor jako `translateLibError`, LH-02):
  `too_large` / `invalid_stock` → „Rozměr cuprextitu musí být 1–1000 mm.“; `invalid_extension` v G-code jobu se
  ZIP/Gerberem → „Tohle jsou podklady z KiCadu – patří do PCB jobu. [Založit PCB job s tímto souborem]“ (JQ-13);
  síť → „Web server neodpovídá – akce se neprovedla, zkus to znovu za chvíli.“ (u POST odeslání raději „nevím, jestli
  se provedla – zkontroluj stav na Stavu“); `job_not_found` → „Job mezitím někdo smazal.“ Na serveru nahradit
  `Pole %s` lidskými názvy.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `carvera_web/jobs.py:186` (`"Pole %s musí být číslo %g až %g."`), `carvera_web/core.py:85-88`,
  `carvera_web/server.py:305`, `app.js:213-215`, `:259`.
- **Stav:** nový.

#### ER-12 → viz KA-10
- **Stav:** sloučeno do KA-10 (jednotný vzor validace: chyba u pole s rozsahem místo tichého vracení hodnot).

#### ER-13: Místo chyby ve vstupech ukázat v náhledu, ne jen v souřadnicích
- **Oblast:** Joby → kroky 1 a 5, texty `pcbcam/validate.py`.
- **Problém:** Hlášky jsou obsahově výborné („Obrys desky není uzavřený – volné konce čar u X 20 / Y 15; X 0 / Y 15.
  V KiCadu spoj čáry na vrstvě Edge.Cuts…“), souřadnice jsou ale z Gerberu. V KiCadu je osa Y opačně a počátek bývá
  jinde, takže bod podle čísel uživatel těžko najde. Čísla mají tečku („76.2“), zbytek UI čárku. Totéž u
  `copper_outside_board` / `hole_not_on_copper`.
- **Návrh:** nálezy s body (konce otevřeného obrysu, díry mimo obrys / bez mědi, přesah mědi) vracet i strukturovaně
  (`points: [[x,y]…]`) a v náhledu desky v kroku 1 je zakreslit červenými kroužky s popiskem („volný konec obrysu“).
  Do textu přidat „(souřadnice z Gerberu, vůči levému dolnímu rohu obrysu)“ a čísla formátovat česky (KA-01).
- **Priorita:** P3 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník chybu vidí, pokročilý má dál souřadnice.
- **Důkaz v kódu:** `pcbcam/validate.py:258-266` (`_fmt`, `_pt`), `:284-308` (`open_outline_ends`).
- **Stav:** nový. Kombinuje se s JQ-02 (b) (kontrola hned po importu).

#### ER-14: Co se ztratí při výpadku nebo reloadu
- **Oblast:** globální (offline banner, reload banner), Chyby a nápady, rozmístění.
- **Problém:** Když se token nedá obnovit, `reload-banner` radí „obnov stránku, jinak nepůjde nic uložit“. Po reloadu
  ale zmizí rozepsané hlášení chyby / nápadu (drží se jen v DOM) a neuložené rozmístění (ER-05). Během výpadku
  spojení zůstávají tlačítka pro nahrání a generování aktivní a selžou až po kliknutí. Odeslání do Carvery je
  zablokované s důvodem (správně).
- **Návrh:** (1) Rozepsaný název, popis hlášení a komentář ukládat do `sessionStorage` a po reloadu vrátit („Obnoven
  rozepsaný text“). (2) Při `offline` zablokovat i „Vygenerovat“, nahrávání a uložení rozmístění se stejným důvodem
  jako u odeslání („Spojení s web serverem ztraceno – počkej na obnovení.“); po obnovení dokončit neuložené
  rozmístění (ER-05 bod 3). (3) V reload banneru: „Rozepsaný text hlášení se zachová.“
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:103`, `app.js:895-906` (`sendBlockReason` jen pro odeslání), `fb-form.onsubmit`
  (draft jen v DOM).
- **Stav:** nový.

**Dobré, zachovat:** poškozený ZIP = jasná hláška s názvem souboru; ZIP s podsložkami a diakritikou se načte (název
„Můj návrh“, SD název transliterovaný); hlášky `validate.py` říkají konkrétní dialog a volbu v KiCadu; odeslání do
Carvery má blokaci s důvodem, ochranu proti dvojkliku a potvrzení „je v Carveře a vybraný v Controlleru – spusť úlohu
tam“; CSRF se obnoví a požadavek zopakuje; „Kdo jsi?“ uprostřed akce akci po vyplnění dokončí; nahrání během
generování jiným uživatelem má srozumitelnou hlášku.

---

### 5.11 Přístupnost a konzistence (iterace 2, KA)

Základ je solidní: sdílené tokeny barev (`style.css:10-51`), jedna třída `.btn` s `:focus-visible`, `lang="cs"`,
nativní `<dialog>` (Esc zavře, fokus se vrátí, koncept hlášení se nezahodí), `aria-current` v navigaci a `aria-label`
u ikonových tlačítek. Nekonzistence vznikají mezi moduly psanými zvlášť (Joby / `jobs-board.js` / `layout-editor.js`
/ `vbit.js` / `stats.js`). Sjednocující pravidla jsou v sekci 6 „Návrh design systému“.

#### KA-01: Čísla jednou s desetinnou čárkou, jindy s tečkou, na jedné obrazovce obojí
- **Oblast:** všechny stránky (Stav, Joby, Nástroje, Kalkulačka, rozmístění).
- **Problém:** Kalkulačka ukazuje „Hrot 0,10 mm“, „0,154 mm“, ve stejném výběru nad tím je „T1 – V-bit 0.2 mm
  (izolace)“. Rozmístění a kopie desek formátují česky, tabulka nástrojů, výsledky jobu, tabulka děr a karta Nástroj
  na Stavu ukazují surové JS číslo („0.2 mm“, „-0.1“, „1.001 mm“). Poloha na Stavu `toFixed(3)` („12.500“). Mínus je
  ASCII spojovník. Formulář nástroje čárku tiše přijme, ale po uložení ji ukáže jako tečku.
  Screenshoty: `ux_screens/KA-06-kalk-mobile.png`, `ux_screens/KA-01-library-desktop-light.png`,
  `ux_screens/KA-07-job-result-dark.png`.
- **Návrh:** jedna funkce `fmtNum(v, {dec, unit})` = `toLocaleString("cs-CZ")` s pevným počtem míst podle veličiny (mm
  0–3 místa, ot/min celé s mezerou po tisících „13 000“, mm/min celé), pravé mínus „−0,1“, nezlomitelná mezera před
  jednotkou. Použít všude, kde se číslo zobrazuje, včetně `<option>`. Názvy nástrojů jsou uložený text („Drill 0.8 mm“),
  ty opraví až generovaný název (LH-05). Číselná pole přijímají čárku i tečku a po opuštění se přepíšou do českého
  formátu. Výjimka: G-code, cesty a ID zůstávají s tečkou v neproporcionálním písmu.
- **Priorita:** P2 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** konzistentní pro všechny, tečky zůstávají tam, kde jde o zdrojový text.
- **Důkaz v kódu:** `app.js:64` (`num` = `toFixed`), `app.js:647`, `:1351`, `:1405`, `:1429`, `:1686` vs. `vbit.js:37`,
  `layout-editor.js:20`, `jobs-board.js:107`.
- **Stav:** nový. Využijí ER-06 a ER-13 (čísla v hláškách).

#### KA-02: Jednotky se píšou třemi způsoby a stejné sloupce mají různé názvy
- **Oblast:** Nástroje, Joby (výsledek), Kalkulačka, rozmístění.
- **Problém:** Popisky „Průměr [mm]“, „Limit opotřebení (m)“, „Hloubka [mm, záporná]“, v Kalkulačce jednotka uvnitř
  pole („0,10 mm“), v kroku 3 „Mezera [mm]“. Tabulky: Nástroje „Ø MM“, „OT/MIN“, „POSUV“ a „HLOUBKA“ bez jednotky;
  výsledek jobu „PRŮMĚR“ a „0.2 mm“ v buňce; hlavičky „TOOL“ a „TOOLY“. JQ-09 řeší názvy operací, ne hlavičky sloupců.
  Screenshoty: `ux_screens/KA-07-job-result-dark.png`, `ux_screens/KA-08-job-result-light.png`.
- **Návrh:** jednotka jako **přípona uvnitř pole** (jako v Kalkulačce, lepší na mobilu). V hlavičce tabulky jednotka
  v hlavičce, ne v buňce („Ø (mm)“, „Otáčky (ot/min)“, „Posuv (mm/min)“, „Hloubka (mm)“). „Tool / Tooly“ → „Nástroj /
  Nástroje“ (ST-09). Záporné znaménko u hloubky vysvětlit nápovědou pod polem („pod povrch, např. −0,1“).
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** bez dopadu na funkce, zrychlí čtení tabulek.
- **Důkaz v kódu:** `index.html:429`, `:432`, `:470`, `:482-489`; `vbit.js` (přípony uvnitř pole).
- **Stav:** nový.

#### KA-03: Datum a čas ve čtyřech formátech, někde i se sekundami
- **Oblast:** Joby (seznam, detail, odeslání), Stav, Chyby, Historie.
- **Problém:** Seznam jobů „17. 12. 2026 18:42:14“ (rok a sekundy i u dnešního data, celý řádek). Chyby, Stav
  („Naposledy nahrál“) a krok 1 „dnes 18:31“ (`fmtWhen`). Historie odeslání a souhrn kroku 6 opět `toLocaleString`
  se sekundami. Události „18:42:17“. ETA „hotovo ≈ 18:31“ nebo „po 18. 12. 08:15“.
  Screenshot: `ux_screens/KA-03-zoom200-jobs.png`.
- **Návrh:** dva formáty: (a) **relativní-krátký** pro seznamy a meta řádky („dnes 18:42“, „včera 9:05“, „po 15. 12.
  14:20“, starší než týden „3. 11.“, jiný rok „3. 11. 2025“ – `fmtWhen` to umí, stačí ho použít i v `fmtDate`);
  (b) **přesný** se sekundami jen v protokolech (Události, `title` u relativního času, bugreport).
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** kratší seznamy, přesný čas zůstane v tooltipu a v protokolu.
- **Důkaz v kódu:** `app.js:79` (`fmtDate`), `app.js:80-89`, `app.js:858-866` (`fmtWhen`), použití `app.js:1124-1125`,
  `:1355`, `:1446`, `jobs-board.js:589`.
- **Stav:** nový.

#### KA-04 → viz ST-09
- **Stav:** sloučeno do ST-09 (slovník job / úloha / odeslat do Carvery, rozhodnutí R11).

#### KA-05: Hlavní akce stránky je na každé stránce jinde a jinak velká
- **Oblast:** Joby, Nástroje, Chyby, Historie, Kalkulačka, Stav.
- **Problém:** Joby: „Nový PCB job“ = `primary sm` v kartě seznamu pod vyhledáváním. Nástroje: „Přidat nástroj“ v
  hlavičce karty, formulář o obrazovku níž. Chyby: úvodní karta s H2, která opakuje H1, a velké „Přidat“. Historie:
  „Obnovit“ jako ghost tlačítko, ačkoli data chodí přes SSE. Do stejného dialogu vedou tři popisky: „Nahlásit
  problém“ (topbar), „Přidat“ (Chyby, Stav) a dialog se jmenuje „Nahlásit chybu“.
  Screenshoty: `ux_screens/KA-01-library-desktop-light.png`, `ux_screens/KA-10-chyby-desktop.png`,
  `ux_screens/KA-09-historie-empty.png`.
- **Návrh:** pravidlo **„jedna primární akce na stránku, vpravo v liště pod nadpisem“** (na mobilu první prvek obsahu
  nebo plovoucí tlačítko). Joby „+ Nový job“ (PCB / G-code jako volba, souvisí s JQ-13). Nástroje „+ Přidat nástroj“
  otevře formulář v dialogu nebo ho posune do pohledu (LH-05). Chyby: zrušit úvodní kartu (LH-12 bod 4), „+ Nahlásit
  chybu / nápad“. Stejný popisek pro stejný dialog všude: „Nahlásit chybu nebo nápad“. Historie: „Obnovit“ odstranit
  (LH-10). Sekundární akce v kartách vždy `btn sm` bez `primary`, uložení formuláře `btn primary` dole vlevo.
- **Priorita:** P2 · **Náročnost:** M
- **Jednoduchost vs. volnost:** jedno místo pro „co tu hlavně dělám“, pokročilé akce zůstanou v kartách.
- **Důkaz v kódu:** `index.html:256-259`, `:467`, `:520-525`, `stats.js:120`, `app.js:2296-2298`.
- **Stav:** nový. Souvisí s LH-14 (zpětná vazba), ale řeší rozložení akcí, ne výsledky – proto samostatně.

#### KA-06 → viz LH-14
- **Stav:** sloučeno do LH-14 (`confirmDialog` / `promptDialog` místo `confirm()` / `prompt()`).

#### KA-07: Okraje polí mají kontrast 1,4 : 1 a fokus v poli vypadá jinak než všude jinde
- **Oblast:** všechny formuláře (Nástroje, Joby, Chyby, dialogy, Kalkulačka).
- **Problém:** Okraj pole `--line-strong` #d5d9df na bílé = **1,42 : 1** (tmavé #383d45 na #15181c = 1,63 : 1),
  WCAG 1.4.11 chce 3 : 1. Na slunném displeji u stroje se prázdná pole skoro ztrácí. Fokus: tlačítka a odkazy mají
  modrý obrys `--focus` 2 px, pole oranžový okraj a 25% oranžový stín (1,3 : 1). Při Tab z „Hledat job“ na „Vše“
  fokus „přeskočí“ z oranžové na modrou.
  Screenshot: `ux_screens/KA-01-library-desktop-light.png`.
- **Návrh:** token `--field-border` ≈ #8a929d (světlé, 3,3 : 1) / #6b737e (tmavé), `--line` jen pro oddělovače. Fokus
  všude stejný: `outline: 2px solid var(--focus); outline-offset: 2px` i pro pole. Oranžová jen pro „vybráno/aktivní“.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `style.css:13`, `:70`, `:141`, `:143`.
- **Stav:** nový.

#### KA-08: Drobný šedý text pod hranicí čitelnosti (4,1 : 1) a „zašedlé“ bloky na Stavu
- **Oblast:** Stav, Chyby, Nástroje, Kalkulačka (světlé téma).
- **Problém:** `--faint` #767e89 na bílé = 4,10 : 1, na pozadí stránky #f2f3f5 = 3,7 : 1, u textu 11–12 px (popisky
  dlaždic, meta řádky, počty v segmentech, „teď 0,20“ v Kalkulačce). Blok „Cílový nástroj“ na Stavu je mimo výměnu
  ztlumený přes `opacity` → 2,1–2,5 : 1 (tmavé 2,8 : 1). Audit: 5 míst na Stavu, 5 na Chybách, 2 v Kalkulačce.
  Tmavé téma prochází (faint 5,3 : 1).
  Screenshot: `ux_screens/KA-05-status-desktop-dark.png` (tmavé téma pro srovnání).
- **Návrh:** `--faint` ve světlém tématu ztmavit na ~#68707b (≥ 4,6 : 1 na `--bg`). Neaktivní blok neztlumovat
  průhledností, ale přepnout text na `--muted` a rámeček na čárkovaný. Minimum písma 12 px, verzálkové hlavičky
  min. 11 px. Kontrolu kontrastu dvojic tokenů přidat do testů. Naměřené dvojice:

  | dvojice | poměr | AA |
  |---|---|---|
  | faint / karta (světlé) | 4,10 | ✗ pro < 18 px |
  | faint / pozadí (světlé) | 3,70 | ✗ |
  | muted / pozadí | 4,92 | ✓ |
  | bílá / primární tlačítko #c2540f | 4,60 | ✓ |
  | akcent #ed6b21 jako text na bílé | 3,12 | ✗ (používat jen `--accent-fg`) |
  | okraj pole / bílá | 1,42 | ✗ (1.4.11) |
  | fokus #2f6fdb / bílá | 4,75 | ✓ |
  | stavové `-fg` na `-bg` (idle/tool/alarm/off/info) | 4,8–5,8 | ✓ |
  | tečka `--st-tool` #d19a00 / bílá | 2,52 | ✗ (doplněno textem, ok) |

- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `style.css:12`.
- **Stav:** nový.

#### KA-09: Dotykové cíle 28–30 px, Upravit a Smazat těsně vedle sebe
- **Oblast:** mobil 390 px – Nástroje, Joby, Chyby, Historie, hlavička.
- **Problém:** `.btn.sm` = 30 px, segmenty `.seg` (Vše/PCB/G-code, období, Vše/Chyby/Nápady) = 28 px. V tabulce
  Nástrojů jsou Upravit a Smazat 30×30 px těsně vedle sebe (LH-07 řešil, že jsou mimo obrazovku, ne jejich velikost).
  Ikony v hlavičce mají 36 px a na stránkách s dlouhým nadpisem se smrští na 30–33 px. Audit: 9–16 malých cílů na
  stránku, na Nástrojích 32.
  Screenshot: `ux_screens/KA-02-library-mobile.png`.
- **Návrh:** pod 720 px `.btn`, `.btn.sm`, `.seg button` min. 44 px (vizuálně může zůstat 36 px s neviditelnou
  plochou `::before`), ikonová tlačítka 44×44, `flex-shrink: 0` v hlavičce. Smazat v řádcích do menu „⋯“ nebo do
  detailu, ne vedle Upravit. Mezery mezi sousedními cíli ≥ 8 px.
- **Priorita:** P2 · **Náročnost:** S
- **Jednoduchost vs. volnost:** na dílenském tabletu v rukavicích výrazně méně překliknutí.
- **Důkaz v kódu:** `style.css:120` (`.btn.sm` 30 px), `.seg` 28 px.
- **Stav:** nový. Navazuje na LH-07 (implementováno – čeká na validaci): při validaci LH-07 ověřit i velikost cílů.

#### KA-10: Validace formulářů – nativní anglické bubliny, tři vzory a tiše vracené hodnoty
- **Sloučeno z:** KA-10, ER-12.
- **Oblast:** Nástroje → Přidat/Upravit nástroj; Joby → krok 1 (Počet kusů), krok 3 (Mezera, Šířka/Výška); všechny
  formuláře.
- **Problém:**
  - (KA-10) Formulář nástroje jako jediný nemá `novalidate`, takže chyby ukazuje bublina v jazyce prohlížeče:
    v anglickém Chromu „Please match the requested format.“ (ID „Drill 0,9“) a „Please fill out this field.“. Bublina
    nevysvětlí formát (`[a-z0-9._-]`), zmizí po 5 s a na mobilu se překrývá s klávesnicí. Povinná pole nejsou
    označená. Ostatní formuláře mají `novalidate` a české hlášky, Kalkulačka `aria-invalid` + červený okraj – tři vzory.
  - (ER-12) Mezera −1 / „abc“ / 60 → pole se bez hlášky vrátí na 2. Počet kusů 0 → 1, „abc“ → 1, 999 → 50, taky bez
    hlášky (kdo chtěl 60 kusů, nepozná, že jich bude 50). Neplatná šířka/výška cuprextitu vypíše jen „Zadej kladnou
    šířku i výšku.“ vpravo nad plátnem a pole se neoznačí.
- **Návrh:** jeden vzor pro všechny formuláře: `novalidate`, chyba **pod polem** červeným textem s ikonou (`<p
  id="…-err">` + `aria-describedby` + `aria-invalid="true"`), po odeslání fokus na první chybné pole, souhrn nahoře jen
  u dlouhých formulářů. Označovat **nepovinná** pole v popisku. Nápověda formátu pod polem předem („malá písmena,
  číslice, - . _; např. drill-0.9“), případně ID generovat (LH-05). Rozsahy do textu chyby i do `title`/`placeholder`
  („Mezera 0–50 mm“, „Nejvýš 50 kusů jedné desky (limit jobu 100 desek).“). Při ořezu nechat hodnotu ořezanou, ale
  napsat „Omezeno na 50.“.
- **Priorita:** P2 (ER-12 část: P3) · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:477-489` (bez `novalidate`, `pattern`) vs. `index.html:599`, `:606`, `:629`,
  `vbit.js:128`; `app.js:1805` (překlad serverových „is required“ – dobrý základ); (ER-12) `layout-editor.js:488-502`
  (spacing revert bez hlášky), `carvera_web/jobs.py:1708` (`MAX_COPIES`).
- **Stav:** nový.

#### KA-11: Pole 14 px → iPhone při psaní přiblíží stránku
- **Oblast:** všechny formuláře na mobilu (hledání jobu, název, nástroj, hlášení, Kalkulačka).
- **Problém:** Všechna pole mají `font: 14px` i v mobilním breakpointu. iOS Safari při fokusu pole s písmem < 16 px
  stránku přiblíží a po opuštění ji nevrátí, uživatel pak posouvá do stran (typicky hlášení chyby z telefonu, LH-12).
  Viewport zoom správně nezakazuje, takže jediná čistá oprava je 16 px.
- **Návrh:** `@media (max-width: 720px) { input, select, textarea { font-size: 16px; } }`.
- **Priorita:** P2 (iPhone) / P3 jinak · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `style.css:141`, `index.html:5`.
- **Stav:** nový.

#### KA-12: Prázdné stavy a načítání – pět různých vzhledů, bez další akce
- **Oblast:** Joby, Chyby, Historie, Kalkulačka, rozmístění.
- **Problém:** Prázdné stavy: detail Jobu a Chyb = velká ikona + text, seznam jobů = šedý řádek „Zatím žádné joby.“,
  Historie = 3 karty + 4 dlaždice s nulami (LH-10), rozmístění = hint v ploše. Nikde tlačítko „co teď“. Načítání:
  „Načítám job…“, „Načítám…“, „Načítám knihovnu…“ v `<option>`, generování jen čip „pcb2gcode běží…“. `gen-state`
  není v živé oblasti, takže čtečka obrazovky se o konci generování nedozví.
  Screenshoty: `ux_screens/KA-09-historie-empty.png`, `ux_screens/KA-10-chyby-desktop.png`.
- **Návrh:** komponenta **Empty** (ikona 32 px, 1 věta co tu bude, 1 tlačítko akce) a **Loading** (spinner 16 px +
  „Načítám joby…“, po 10 s „trvá to déle než obvykle“). Generování = Loading s odhadem („obvykle 10–30 s“, JQ-09,
  ER-09). Místa, kde se mění stav po akci (`gen-state`, `src-status`, výsledek uložení), v `role="status"` /
  `aria-live="polite"`. Historie v prázdném stavu jedna Empty karta (obsah viz LH-10).
- **Priorita:** P3 · **Náročnost:** M
- **Jednoduchost vs. volnost:** začátečník vidí další krok.
- **Důkaz v kódu:** `app.js:1189-1190`, `:1422`, `:2121`, `:1479-1481` (`gen-state`), `index.html:397`, `vbit.js:246`,
  `layout-editor.js:74`.
- **Stav:** nový. Obsah prázdného detailu jobu viz FT-01.

#### KA-13: Klávesnice: 12 zastávek před obsahem, každý job v seznamu je zastávka
- **Oblast:** všechny stránky, nejvíc Joby a Chyby.
- **Problém:** Tab od začátku stránky Joby: 6 položek navigace → Povolit notifikace → Test zvuku → Vzhled (sidebar) →
  Vzhled znovu (topbar) → uživatel → Nahlásit → teprve 13. Tab je „Hledat job“. Chybí „Přeskočit na obsah“. Každý job
  v seznamu je zastávka (`li tabindex=0`), s 18 joby 18 Tabů, totéž u Chyb. `document.title` je stále „Carvera Hub“,
  pokud nehlásí výměnu nebo alarm (WCAG 2.4.2, taby nejdou rozlišit). Dobře: fokus je vždy vidět, Esc zavírá dialogy
  a fokus se vrací, šipky fungují v rozmístění a v přepínači Chyba/Nápad.
- **Návrh:** (1) skrytý odkaz „Přeskočit na obsah“ jako první prvek; (2) duplicitní přepínač tématu a notifikace/zvuk
  v sidebaru vyřadit z tab pořadí, nebo sloučit do menu uživatele (ST-16); (3) seznamy jobů a chyb jako
  `role="listbox"` s jednou zastávkou a šipkami (roving tabindex), Enter otevře; (4) po přepnutí stránky fokus na `<h1>`
  (`tabindex="-1"`) a `document.title` „Joby · Carvera Hub“ (u detailu jobu „blink · Joby – Carvera Hub“, FT-08 b).
  Stav stroje (%, ⚠) v titulku má přednost.
- **Priorita:** P3 · **Náročnost:** S–M
- **Jednoduchost vs. volnost:** pro myš beze změny, pro klávesnici a čtečku výrazně rychlejší.
- **Důkaz v kódu:** `index.html:62-98`, `app.js:1052` (`li` s Enter), `app.js:1001-1011` (`showView` nemění
  `document.title` ani fokus).
- **Stav:** nový. Zahrnuje FT-08 (b).

#### KA-14: Typografie a tvary: 28 velikostí písma, 9 poloměrů, verzálky různě
- **Oblast:** CSS celé aplikace.
- **Problém:** `style.css` + `extra.css` + `vbit.css` obsahují 28 různých velikostí písma v px (10, 10,5, 11 … 15) a
  9 hodnot `border-radius` vedle tokenů `--radius` / `--radius-sm`. Hlavičky tabulek a dlaždic jsou verzálkami,
  nadpisy karet ne, kroky Kalkulačky mají vlastní styl číslování odlišný od kroků jobu. Vše v px, takže uživatelské
  nastavení velikosti písma v prohlížeči (ne zoom) se ignoruje.
- **Návrh:** typová škála 6 stupňů v `rem` (body 0,875 rem = 14 px): `--fs-xs 12`, `--fs-sm 13`, `--fs-md 14`,
  `--fs-lg 16`, `--fs-xl 20`, `--fs-2xl 28` (+ display pro prstenec a Kalkulačku). Poloměry jen `--radius-sm 8`,
  `--radius 12`, `--radius-pill 999`. Verzálky jen pro „overline“ popisky (dlaždice, hlavičky tabulek) a stejně
  všude. Jedna komponenta „Kroky“ pro job i Kalkulačku.
- **Priorita:** P3 · **Náročnost:** M (mechanická náhrada)
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `grep -o 'font…px' style.css extra.css vbit.css` (28 hodnot), `style.css:57`.
- **Stav:** nový.

#### KA-15 → viz JQ-16
- **Stav:** sloučeno do JQ-16 jako rozšíření (a–d). Část (c) je bug evidovaný v sekci 3 jako KA-15c, část (a) se
  překrývá se ST-16.

#### KA-16: Ikonová tlačítka v sidebaru bez viditelného popisku a bez tooltipu
- **Oblast:** sidebar (desktop ≥ 1101 px), řádky tabulky Nástrojů.
- **Problém:** Dole v sidebaru jsou tři ikony (zvonek, reproduktor, slunce/měsíc) bez textu. Mají `aria-label`, ale ne
  `title`, takže myší se nedá zjistit, co dělají. Klik na zvonek spustí systémový dotaz na notifikace. Slunce přepíná
  3 stavy cyklem (světlé → tmavé → podle systému) a stav jde poznat jen z ikony. Tlačítka v topbaru `title` mají.
  Screenshoty: `ux_screens/KA-01-library-desktop-light.png`, `ux_screens/KA-09-historie-empty.png`.
- **Návrh:** pravidlo **ikonové tlačítko = `aria-label` + `title` se stejným textem**, kde je místo, ikona + text.
  Vzhled jako segment „Světlý · Tmavý · Systém“ v menu uživatele (ST-16) místo cyklu.
- **Priorita:** P3 · **Náročnost:** S
- **Jednoduchost vs. volnost:** –
- **Důkaz v kódu:** `index.html:79-81` (vs. `index.html:96-98` v topbaru).
- **Stav:** nový. Souvisí s ST-02 (popisky ikon v sidebaru na 721–1280 px).

**Dobré, zachovat:** jednotné tokeny a stavové barvy se 3 odstíny (`-c`, `-fg`, `-bg`) v obou tématech (stavové
`-fg/-bg` procházejí AA); `:focus-visible` globálně, `aria-current`, `aria-pressed` u segmentů, `role="radiogroup"`
se šipkami v dialogu hlášení, `role="img"` s průběžným `aria-label` u prstence; nativní `<dialog>`; reflow při 320 px
(kromě KA-15c); `prefers-reduced-motion` a `prefers-color-scheme` respektované, téma se aplikuje před vykreslením
(`theme.js`), takže nebliká.

---

### 5.12 Nálezy z validace kola 1 (VAL)

Nové problémy, které se objevily při validaci kola 1 v prohlížeči (validace VJ = Joby, VS = Stav a Nástroje). Všechny
jsou **nalezeno při validaci kola 1** a mají stav **nový**. Kde nález patří k existujícímu návrhu, je u něj odkaz.
Metodika viz Log, „Validace kola 1“.

#### VAL-01: „Pořadí nástrojů“ v souhrnu kroku 5 neodpovídá skutečnému programu
- **Oblast:** Joby → krok 5, souhrn (navazuje na JQ-04).
- **Problém:** Souhrn ukazuje „T1 V-bit → T2 End mill → T3 Drill 0.8 → T4 Drill 1.0“ (seřazeno podle čísla T), ale
  `merged.nc` i „Sekce programu“ jdou Vrtání T3, T4 → Izolace T1 → Frézované díry T2 → Obrys T2. Uživatel podle
  souhrnu chystá výměny nástrojů.
- **Návrh:** vypisovat pořadí podle `M6` v G-code / sekcí programu (T3 → T4 → T1 → T2), nebo popisek přejmenovat na
  „Nástroje:“.
- **Priorita:** P2 · **Náročnost:** S
- **Zdroj:** validace VJ, N1. **Stav:** nový. Je to důvod, proč je JQ-04 ověřený jen částečně.

#### VAL-02: Mobil / tablet – po výběru nebo založení jobu se stránka neposune na detail
- **Oblast:** Joby, šířka < 900 px.
- **Problém:** Na 390×844 zůstane po „Nový PCB job“ scrollY 0 a „Nahrát ZIP“ je na y = 1105 (mimo obrazovku), takže
  uživatel nevidí, že se něco stalo. Stejně po klepnutí na job v seznamu (detail začíná na y ≈ 603).
- **Návrh:** na šířce < 900 px po výběru / založení `scrollIntoView` na `.job-detail`, případně sbalit seznam.
  Dlouhodobě dvě obrazovky seznam → detail (JQ-19) se Zpět (FT-03).
- **Priorita:** P2 · **Náročnost:** S
- **Zdroj:** validace VJ, N2. **Stav:** nový.

#### VAL-03: Po skoku na krok je hlavička kroku schovaná pod sticky lištou
- **Oblast:** Joby → „Frézovat obě strany“ → krok 3, „Přejít na krok 1“ (navazuje na JQ-01, JQ-02).
- **Problém:** Skok nastaví hlavičku kroku na top = 0, kde ji překryje sticky horní lišta (~80 px).
- **Návrh:** `scroll-margin-top` ≈ 90 px na `.pstep` / `.ps-head`.
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VJ, N4. **Stav:** nový.

#### VAL-04: Rozporné texty u oboustranné desky a stav kroku 4
- **Oblast:** Joby → kroky 3 a 4 (navazuje na JA-07).
- **Problém:** V kroku 3 zůstává „Rozměr cuprextitu je nepovinný“, i když ho oboustranná deska vyžaduje. V kroku 4 je
  hláška „Nejdřív nastav rozměr cuprextitu v kroku 3 …“ vidět i při **nezaškrtnuté** oboustranné desce. Krok 4 je
  „✓ hotovo“ a po reloadu sbalený, i když právě jeho změna způsobila „Nastavení se změnilo“.
- **Návrh:** text kroku 3 podle volby (u oboustranné „Rozměr cuprextitu je nutný“), hlášku v kroku 4 jen při
  zaškrtnuté volbě, krok se změněnou volbou označit „! změněno“ a nechat rozbalený.
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VJ, N5. **Stav:** nový.

#### VAL-05: Drážka v NPTH se tváří jako díra „1.001 mm – není v knihovně“
- **Oblast:** Joby → krok 2 vrtáky (připojeno k JQ-08).
- **Problém:** `blink-NPTH.drl` obsahuje drážku G85 ⌀1 mm (0.0394″). Tabulka ukáže „1.001 mm – 1 ks – není
  v knihovně“, přitom ji vrtá Drill 1.0 (T4, osm zanoření po 0,2 mm).
- **Návrh:** zobrazit „drážka 1 mm × 1 mm“ a průměr přichytit (0.0394″ → 1,0 mm). Řešit v tabulce „díra → čím se
  udělá“ (JQ-08).
- **Priorita:** P3 · **Náročnost:** S–M
- **Zdroj:** validace VJ, N7. **Stav:** nový.

#### VAL-06: Úzký sloupec souborů v kroku 1
- **Oblast:** Joby → krok 1, desktop 1253 px.
- **Problém:** „blink-B_C u.gbr“ se láme uprostřed a select role je oříznutý („Zadní m“).
- **Návrh:** širší sloupec souborů nebo zalamovat až na hranici `-`/`_`, select role s `min-width` (souvisí s JQ-19
  – názvy souborů na mobilu).
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VJ, N8. **Stav:** nový.

#### VAL-07: Potvrzení odeslání do Carvery se objeví mimo dohled
- **Oblast:** Joby → krok 6 (připojeno k LH-14).
- **Problém:** Oznámení „Soubor … je v Carveře a vybraný v Controlleru — spusť úlohu tam.“ se objeví nahoře nad
  seznamem a posune layout (tlačítko Opakovat sjede o 83 px pod kurzor). Uživatel je v tu chvíli dole u kroku 5/6,
  takže ho nevidí. Potvrzení je naštěstí i inline v kroku.
- **Návrh:** podle pravidla LH-14 / ER-01: výsledek vlastní akce jako toast ve viewportu nebo jen inline, bez posunu
  layoutu.
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VJ (poslední nález). **Stav:** nový.

#### VAL-08: Karty knihovny nástrojů (< 600 px) ukazují nepopsané hodnoty
- **Oblast:** Nástroje, mobil (navazuje na LH-07).
- **Problém:** Sloupce Zanoření a Krok (`num hide-sm hide-md`) se v kartovém režimu zobrazí jako nepopsané hodnoty
  vedle čísla T: T1/T3/T4 „– –“, T2 „– 150“. Kartový CSS (`display: block`) přebíjí `hide-sm`.
- **Návrh:** v kartovém režimu tyto buňky skrýt, nebo je dát do meta řádku s popisem („krok 150 mm“).
- **Priorita:** P2 · **Náročnost:** S
- **Zdroj:** validace VS, N1. **Stav:** nový. Je to jeden z důvodů, proč je LH-07 ověřený jen částečně.

#### VAL-09: Nástroje na 600–~900 px – akce mimo obrazovku
- **Oblast:** Nástroje, tablet 768 px (navazuje na LH-07, KA-09).
- **Problém:** Tabulka knihovny se scrolluje uvnitř karty (756 / 591 px) a ikony Upravit/Smazat jsou mimo viditelnou
  část bez náznaku.
- **Návrh:** kartový režim už od ~900 px, nebo skrýt další sloupce (ot/min, posuv), případně sticky sloupec akcí.
- **Priorita:** P2 · **Náročnost:** S–M
- **Zdroj:** validace VS, N2. **Stav:** nový.

#### VAL-10: Banner jedné stránky zůstává na jiných záložkách
- **Oblast:** globální banner (připojeno k LH-14, navazuje na LH-01).
- **Problém:** „Nástroj nejde smazat… v kartě … níže“ zůstává po přechodu na jiné záložky (viděn na Kalkulačce), kde
  text nedává smysl. Stejně zůstávají bannery stavu („Úloha dokončena…“, „Alarm zrušen…“) – to je předchozí chování.
- **Návrh:** banner s tagem chyby knihovny zavřít při opuštění Nástrojů. Obecně podle R7: výsledky akcí do toastu nebo
  inline, banner jen pro stav stroje a spojení.
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VS, N3. **Stav:** nový.

#### VAL-11: „Trvalo“ na Stavu a v Historii se zaokrouhluje jinak
- **Oblast:** Stav (dlaždice „Poslední běh“, ST-01) × Historie.
- **Problém:** Dlaždice zaokrouhluje dolů (1,8 s → 0:00:01, 2,6 s → 0:00:02), Historie nahoru / na celé („2 s“,
  „3 s“). Ve fake režimu navíc „trvalo“ (reálný čas) nesedí s „Uplynulo“ (zrychlené ×4) – na stroji by sedělo.
- **Návrh:** jedna funkce `fmtDur` se stejným zaokrouhlením (design systém, pravidlo 8).
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VS, N5. **Stav:** nový.

#### VAL-12: Zavřený prompt notifikací – tlačítko dál vyzývá bez vysvětlení
- **Oblast:** Stav → karta Upozornění (navazuje na ST-02 / ST-10).
- **Problém:** Když uživatel prompt notifikací zavře (oprávnění zůstane „default“), tlačítko dál ukazuje „Zapnout
  upozornění“, i když zvuk už běží.
- **Návrh:** text „Zvuk zapnutý · povolit i notifikace“, aby bylo vidět, co už funguje.
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VS, N6. **Stav:** nový.

#### VAL-13: Ve stavu Tool se na 390 px nadpis stránky zkrátí na „S…“
- **Oblast:** hlavička na mobilu (připojeno k JQ-16 / KA-15 a, ST-16).
- **Problém:** Chip „Čeká na výměnu nástroje“ zúží nadpis stránky na „S…“.
- **Návrh:** na mobilu kratší chip („Výměna T2“, jak navrhuje ST-16) nebo nadpis na vlastním řádku (KA-15 a).
- **Priorita:** P3 · **Náročnost:** S
- **Zdroj:** validace VS, N7. **Stav:** nový.

---

## 6. Návrh design systému (pravidla)

Zdroj: revize KA (iterace 2). Cíl: jedna stránka v `carvera_web/README.md` (nebo `static/DESIGN.md`) a pár helperů
v `app.js`, které používají i moduly (`ctx` v `pageCtx()` už předává `fmtWhen` a `apiError`, stačí ho rozšířit).
Pravidla nic nemění na tom, že web stroj neovládá.

1. **Tokeny** (`style.css :root`): barvy už jsou. Doplnit `--field-border` (≥ 3 : 1), ztmavit `--faint`, typovou
   škálu `--fs-*` v rem (KA-14), `--radius-pill`, `--space-1..6` (4/8/12/16/24/32), `--target: 44px`.
2. **Tlačítka** – 4 varianty, 2 velikosti:
   - `primary` (1× na stránku / kartu / dialog: hlavní krok), `secondary` (výchozí `.btn`), `ghost` (méně důležité,
     v lištách), `danger` (plné červené jen v potvrzovacím dialogu, v seznamech `ghost danger`);
   - `md` 36 px (desktop) / 44 px (mobil), `sm` 30 px jen v hustých tabulkách na desktopu, na mobilu 44 px;
   - popisek = sloveso + předmět („Přidat nástroj“, „Odeslat do Carvery“), ne jen „Přidat“ / „OK“;
   - v dialogu Zrušit vlevo, potvrzení vpravo; ve formuláři Uložit první vlevo, Zrušit vedle.
3. **Hlavní akce stránky** – vpravo v liště pod nadpisem, na mobilu první v obsahu (KA-05).
4. **Formuláře** – popisek nad polem, jednotka jako přípona v poli (KA-02), „nepovinné“ v popisku, nápověda pod polem,
   chyba pod polem červeně + `aria-invalid` + `aria-describedby`, `novalidate`, čísla přijímají čárku i tečku (KA-10,
   KA-01). Enter odešle jednořádkový formulář (JQ-07 / JA-16), Ctrl+Enter odešle textarea.
5. **Zpětná vazba** – podle LH-14 a R7: stav stroje a spojení = banner / karta (sticky); výsledek akce = toast (4 s,
   volitelně „Zpět“); chyba akce u prvku, který ji vyvolal (ER-01); validace inline u pole; průběh = Loading v místě,
   kde výsledek vznikne. Vše v `role="status"` (chyby `role="alert"`).
6. **Dialogy** – jen `<dialog class="dialog">`. Nadpis = otázka / úkol, Esc = Zrušit (koncept zůstane), fokus na první
   pole nebo na bezpečné tlačítko, po zavření návrat fokusu. Žádné `confirm()` / `prompt()` / `alert()` (KA-06 v LH-14).
7. **Prázdné stavy a načítání** – komponenty Empty (ikona + věta + akce) a Loading (spinner + „Načítám …“), KA-12.
8. **Čísla, jednotky, čas** – `fmtNum`, `fmtLen` (mm/m), `fmtDur`, `fmtWhen` (relativní) a `fmtExact` (protokoly).
   Žádné `toFixed` v UI (KA-01, KA-03).
9. **Slovník** – job / úloha (běh) / odeslat do Carvery / nahrát soubory / nástroj (ne tool) / cuprextit (polotovar) /
   deska; anglické názvy jen pro jména v G-code a firmware s českým vysvětlením (ST-09 + KA-04, JQ-09, R11).
10. **Stavové barvy** – vždy barva + text + ikona / tečka (už dodrženo). Barva sama nikdy nenese význam. Text na
    barevném pozadí jen tokeny `-fg` na `-bg` (≥ 4,5 : 1).
11. **Přístupnost** – fokus = modrý obrys 2 px u všech prvků včetně polí (KA-07); cíl ≥ 44 px na dotyku (KA-09); skip
    link, `document.title` = „Stránka · Carvera Hub“, fokus na H1 po přepnutí (KA-13); ikonová tlačítka = `aria-label`
    + `title` (KA-16); seznamy jako listbox se šipkami; `prefers-reduced-motion` pro všechny animace (teď jen dvě).
12. **Téma** – tokeny pro obě témata se stejnými názvy. Barvy v JS (`layout-editor.js` #4fc3f7, `vbit.css` měď) také
    přes tokeny, aby fungovaly v obou tématech. Kontrolní skript kontrastu dvojic tokenů v testech.

---

## 7. Log iterací

**Iterace 1 (2026-12-17):** oblasti ST / JQ / JA / LH, **58 návrhů** (68 původních položek, 10 sloučeno),
**9 bugů**.

Sloučení: JA-06 → JQ-01 · JQ-03 + JA-02 → JQ-02 · ST-14 → JQ-16 · JA-10 → JQ-08 · JA-13 → JQ-09 · ST-10 → ST-02 ·
ST-15 → ST-05 · JA-16 → JQ-07 · ST-03 → LH-14. Kontrola principu „web stroj neovládá“: žádný návrh nepředpokládá
ovládání stroje. ST-04, ST-06 a JA-09 jen informují o krocích v Controlleru. JA-12 (d) jen potvrzuje nahrání na SD.
LH-03 „Vyměnil jsem za nový kus“ je jen záznam v hubu. JA-04 (c) Auto Ext. Out je jen výchozí volba generovaného
G-code (M331.3). Nebylo nutné nic odstraňovat.

Průchody:
- **ST** (fake :8798, `--speed 4 --tool-wait 8`): první spuštění bez jména (desktop i 390×844), „jdu kolem s
  telefonem“ (běh → výměna T2 → konec), výměna nástroje na Jobech v tmavém režimu, alarm a `clear_alarm`, `stop`,
  výpadek USB (`disconnect_mid_job`, `disconnect_end`, tablet), výpadek web serveru a obnova tokenu, nahrání G-code
  přes job, reload po konci úlohy.
- **JQ:** KiCad ZIP → chyba B.Cu → „nepoužít“ → generování → Odeslat (fake), „Opakovat“, obecný G-code job, chybové
  vstupy z `tests/data/validate` (chybějící / otevřený obrys, jiný počátek, palce, 400 mm, X2 bottom, prázdná F_Cu),
  částečné nahrání a doplnění, hledání a filtr, mobil 375×812 a tablet 768×1024.
- **JA:** oboustranná deska (cuprextit 100×70, osa X, náhled obou stran, odeslání strany A), panel 6 kopií + další
  deska, kolize a automatické rozmístění, hledání parametrů izolace (porovnání s `DEFAULT_SETTINGS`), změna voleb po
  vygenerování, mobil 390 px.
- **LH** (fake :8799): přidání frézy 0,6 mm a výchozí role (desktop 1024 px, mobil 375 px), pokus o smazání výchozího
  nástroje, opotřebení T2 (Historie prázdná, naplněný stav posouzen z kódu), kalkulačka V-bitu → Nástroje, nahlášení
  chyby z telefonu.

**Iterace 2 (2026-12-17): KA / FT / ER, 34 návrhů, 7 bugů.** 42 nových položek, z toho 8 sloučeno do jiných
návrhů, takže přibylo 34 samostatných návrhů. Dokument má celkem **92 samostatných návrhů** (110 položek, 18 sloučeno)
a **16 bugů**. Nové bugy: FT-03, FT-04, ER-02, ER-03, ER-05, ER-07, KA-15c.

Sloučení: FT-04 → JQ-02 (d) · FT-06 → JQ-04 · FT-05 → ER-08 · ER-10 → JQ-05 (e) · ER-12 → KA-10 · KA-04 → ST-09 ·
KA-06 → LH-14 · KA-15 → JQ-16 (rozšíření a–d). Částečně: FT-08 (b) titulek dokumentu → KA-13 (4). Ponechány
samostatně s odkazem: ER-05 (navazuje na JQ-02), KA-05 (rozložení akcí, ne zpětná vazba – jen souvisí s LH-14),
FT-07 (navazuje na JQ-12, který je v implementaci), FT-09 (úklid, R9), ER-14 (navazuje na ER-05).
Nová rozhodnutí: R8 (navigace, FT-12), R9 (úklid a mazání dat, FT-09), R10 (souběžná práce, verzování a 409, ER-08),
R11 (slovník, ST-09 + KA-04); R6 doplněno o FT-10 (vypršení jména na sdíleném notebooku). Nová sekce 6 „Návrh design
systému (pravidla)“ z revize KA.

Kontrola principu „web stroj neovládá“: žádný návrh iterace 2 nepředpokládá ovládání stroje. FT-01 a FT-11 jen
vysvětlují, co se dělá v Controlleru. FT-06 / JQ-04 jen přesouvá existující „Odeslat do Carvery“ (nahrání na SD).
ER-09 (3) „Zrušit“ ukončuje podproces pcb2gcode na serveru, ne úlohu na stroji. FT-02 „ukázková deska“ jen založí job.
Nebylo nutné nic odstraňovat.

Průchody (fake server :8799, headless chromium s vlastním profilem):
- **KA:** automatický audit 6 stránek ve světlém i tmavém tématu (1280×900: kontrast WCAG AA, pole bez popisku,
  tlačítka bez jména, osnova nadpisů) a na 390×844 (dotykové cíle), Tab průchod stránkou Joby, Esc v dialozích,
  reflow 640×450 a 320×640, nativní validace formuláře nástroje v anglickém prohlížeči, detail hotového jobu v obou
  tématech, revize kódu (formáty čísel a dat, terminologie, CSS, `aria-live`). Scénáře nespuštěny.
- **FT:** čistý profil → „Kdo jsi?“ → „Později“ → Stav → Joby → nový PCB job (i 390 px), F5 uprostřed průvodce,
  tlačítko Zpět, dva taby nad jedním jobem, návrat k hotovému jobu, hledání podle autora, deep link a neznámý hash,
  velikost dat jobů.
- **ER:** obrázek a 0B soubor do kroku 1, poškozený ZIP, ZIP bez Gerberů, ZIP s podsložkami a diakritikou, duplicitní
  ZIP, složka projektu s 25MB `.step`, 17 vstupů z `tests/data/validate/` přes `check_inputs` + deska 200 × 280 mm
  s `rot: 90`, neplatné hodnoty v rozmístění, generování s neuloženým / neplatným rozmístěním, výpadek serveru
  v jednom tabu, druhý uživatel přes API přejmenuje a smaže otevřený job, ZIP do G-code jobu, dvojklik na Odeslat
  (fake).

**Kolo implementace 1 (2026-12-17):** implementovala session „Implementace UX vylepšení webového hubu“, průběh
v `carvera_web/design/UX_IMPLEMENTACE.md`. Zatím nic neověřeno v prohlížeči.
- *Implementováno – čeká na validaci:* LH-01, LH-02, ST-01, ST-04, ST-07, JQ-07, JQ-16 (+ ST-14), ST-17, LH-07, LH-08.
- *Částečně implementováno:* ST-09 (původní část, bez rozšíření z KA-04), ST-10 (část ST-02, varianta C).
- *V implementaci:* JQ-02 (vč. JQ-03, JA-02), JQ-01 (+ JA-06), JQ-04, JQ-15, JA-11, JQ-09, JQ-12.
- Doplňky z iterace 2 sloučené do rozpracovaných nebo hotových návrhů (FT-04 d v JQ-02, FT-06 v JQ-04, KA-15 v JQ-16,
  KA-04 v ST-09) mají stav „nový“, dokud je implementace nepřevezme.
- Později v implementační session: ER-07 (implementováno – čeká na validaci) a pcbcam část ER-04 (implementováno – čeká
  na validaci; napojení ve webu chybí).

**Validace kola 1 (2026-12-17):** dvě validace v Claude in Chrome: VJ (Joby: checklist 1–7, JQ-07, hlavní průchod)
a VS (Stav, Nástroje, Kalkulačka). Konzole bez chyb. Hlavní průchod KiCad ZIP → Vygenerovat → Odeslat (fake) má
5 kliků od záložky Stav, bez modálu a bez potvrzovacího dialogu.
- *✅ ověřeno v prohlížeči:* JQ-02 (vč. JQ-03, JA-02 a části FT-04 „volby se ukládají hned“), JQ-01 (+ JA-06), JQ-07,
  JQ-15, JA-11, ST-01, ST-07, JQ-16 / ST-14 (jen původní část, rozšíření z KA-15 zůstává nové), ST-17, LH-01, LH-08.
- *Ověřeno částečně:* JQ-04 (pořadí nástrojů v souhrnu špatně; Odeslat na mobilu 1055 px pod začátkem detailu),
  JQ-12 (hotový jen název klonu), JQ-09 (tabulky G-code jobu anglicky), LH-02 (gramatika „pro izolace“), LH-07 (chybí
  popisky v kartách; 600–900 px ikony mimo obraz), ST-04 a ST-10 (hotovo, ale stavy zvuku a oprávnění notifikací nejdou
  automaticky ověřit – ruční kontrola).
- *Nové nálezy:* **13 návrhů VAL-01 až VAL-13** (4× P2: VAL-01, VAL-02, VAL-08, VAL-09; 9× P3), žádný označený jako
  bug. Připojeno k existujícím návrhům: VAL-01 → JQ-04, VAL-05 → JQ-08, VAL-07 a VAL-10 → LH-14, VAL-08 a VAL-09 →
  LH-07, VAL-12 → ST-02, VAL-13 → JQ-16 / KA-15. Dokument má teď **105 samostatných návrhů** (92 + 13) a 16 bugů.
- *Metodika:* `resize_window` v Claude in Chrome nefunguje (okno zůstalo 1253 px široké) a aplikaci nejde vložit do
  iframe (server zakazuje framing). Úzké viewporty (1280 / 1024 / 901 / 768 / 390 px) proto validátoři změřili emulací
  ve vestavěném prohlížeči Claude proti stejnému fake serveru. **Na souhlas uživatele s tímto postupem se čeká** – do té
  doby berte výsledky pro úzké viewporty (JQ-16 / ST-14, LH-07, ST-04 390 px, JQ-04 mobil) jako předběžné. Fake
  scénáře spouštěla jen validace VS na vlastním serveru :8794 (scratch `/tmp/cw-fake-ux-vs`, po testu zastaven);
  validace VJ restartovala scratch fake server :8799. Knihovna nástrojů zůstala beze změny, na stroj se nic neposílalo.

---

*Poznámka: testovací data z iterace 1 jsou jen ve scratch adresáři `/tmp/cw-fake-ux` (např. testovací položka
„[UX test LH] Tabulka nástrojů na mobilu“, id `20261217-183112-9a2b`, a její bugreport). V produkci
(`carvera_web/jobs/`, `feedback/`, `history/`, `tool_library.json`) se nic nezměnilo a na stroj se nic neposílalo.
Iterace 2 běžela proti fake serveru :8799. Joby vytvořené revizí: „FT reload v2“ (původně „FT reload“), „FT nováček“
a joby „ER …“.*
