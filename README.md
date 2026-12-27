# NIBE F370 CU – elprisstyrning med Raspberry Pi 2

Pi:n hämtar kvartspriser (SE3) från elprisetjustnu.se, räknar ut vad värmen från värmepumpen kostar och jämför med Mälarenergis fjärrvärmepris för aktuell månad. När fjärrvärmen är billigare sluts ett relä på en AUX-ingång (meny 5.4 → **Blockera kompressor**). **Just nu körs allt i testläge (dry-run): GPIO rörs aldrig.**

Kanal 2 och 3 använder väderprognosen:
- **Kanal 2** (GPIO27, IN2) sluter AUX **extern justering** och höjer värmekurvan med det fasta värdet i meny 1.9.2 (förslag +2) när det blir kallare.
- **Kanal 3** (GPIO22, IN3) sluter AUX **extern blockering av värme** korta stunder när det blir klart varmare.

## Filer (på Pi:n i ~/nibe-pi/)
- `nibe_price_control.py` – skriptet (styrning + webbsida)
- `config.json` – inställningar
- `state.json` – aktuellt läge och senaste omslag (skapas automatiskt, skrivs atomärt)
- `relay_failsafe.py` – körs av tjänsten efter stopp/krasch och slår av reläpinnarna i live-läge
- `soc_temp.csv` – logg över SoC-temperaturen, en rad per minut; roteras per månad till `soc_temp_ÅÅÅÅ-MM.csv`
- `soc_temp_max.json` – högsta SoC-temperatur sedan senaste omstart
- `~/.config/systemd/user/nibe-price-control.service` – tjänsten (mall: `nibe-price-control.service` i repot)

## Inställningar (config.json)
| Nyckel | Värde | Källa |
|---|---|---|
| dry_run | true | testläge |
| price_zone | SE3 | Västerås |
| cop | 2.8 | F370 2,74–3,93 enl. tekniska data |
| supplier_markup_ex_vat_kr_kwh | 0.0998 | Tibber: fast påslag 6 öre + rörlig kostnad ≈3,98 öre exkl. moms (4,975 öre inkl., nov) – tibber.com/se/sammanfattning-avtalsvillkor |
| grid_fee_inc_vat_kr_kwh | 0.505 | Mälarenergi Elnät 2027 (40,40 öre exkl. moms) |
| energy_tax_inc_vat_kr_kwh | 0.4525 | Energiskatt 2027 36,2 öre exkl. moms (Skatteverket) |
| district_heating_tariff | med_flodesavgift | ditt avtal (byt till `utan_flodesavgift` vid behov) |
| hysteresis_kr_kwh / min_switch_interval_minutes | 0.05 / 45 | skydd mot täta omslag, kanal 1 |
| gpio_pin / relay_active_low | 17 / true | BCM 17 = fysisk pin 11, kanal 1 |
| web_port | 8080 | webbsidan |
| web_bind | 0.0.0.0 | adress som webbsidan lyssnar på; `127.0.0.1` = bara på Pi:n. Sidan har ingen inloggning |
| web_max_connections | 8 | högsta antal samtidiga webbanslutningar, fler får 503 |
| weather_lat / weather_lon | 59.61 / 16.55 | Västerås, SMHI-prognos |
| weather_refresh_minutes | 60 | hur ofta prognosen hämtas |
| weather_max_age_hours | 3 | om SMHI inte svarar används cachad prognos bara om den är yngre än så, annars räknas prognosen som saknad |
| weather_lead_hours | 6 | hur långt fram förslaget tittar (golvvärme) |
| weather_step1_delta_c / weather_step2_delta_c | 4 / 8 | Δ-gränser för ±1 / ±2 steg i det visade förslaget |
| gpio_pin_ch2 / gpio_pin_ch3 | 27 / 22 | BCM 27 = pin 13 (IN2), BCM 22 = pin 15 (IN3) |
| gpio_pin_ch4 | 23 | BCM 23 = pin 16 (IN4), CH4, styrs bara manuellt |
| curve_ch2_enabled / heatblock_ch3_enabled | true / true | slå av en kanal genom att sätta false |
| f370_extern_justering_steps | 2 | värdet du ställer i F370 meny 1.9.2, bara för visning |
| curve_ch2_on_delta_c | 4.0 | kanal 2 slår till när Δ ≤ −4 °C (förslaget +1 eller +2) |
| curve_ch2_off_delta_c | 3.0 | kanal 2 släpper först när Δ > −3 °C (hysteres 1 °C) |
| curve_ch2_min_on_minutes / curve_ch2_min_off_minutes | 45 / 45 | samma minsta hålltid som kanal 1 |
| heatblock_ch3_on_delta_c | 4.0 | kanal 3 får blockera när Δ ≥ +4 °C (förslaget −1 eller −2) |
| heatblock_ch3_max_minutes | 45 | längsta blockering per gång |
| heatblock_ch3_min_gap_minutes | 120 | minst 2 h mellan två blockeringar |
| heatblock_ch3_max_minutes_per_24h | 120 | högst 2 h sammanlagd blockering senaste 24 h |
| heatblock_ch3_min_outdoor_c | −5.0 | ingen blockering om det är kallare ute än så |

Fjärrvärme Mälarenergi villa 2027 (inkl. moms): utan flödesavgift 1,095 (jan–feb, dec) / 0,87 (mar–maj, sep–nov) / 0,27 kr/kWh (jun–aug); med flödesavgift 1,005 / 0,835 / 0,295 + 3 kr/m³ (räknas inte in).

## Formel
```
el_tot  = (spot + påslag) × 1,25 + elnät + energiskatt
VP-värme = el_tot / COP
Fjärrvärme om VP-värme > fjärrvärmepris + hysteres
brytpunkt spot = (fjärrvärmepris × COP − elnät − skatt) / 1,25 − påslag
```
Brytpunkt (exkl. moms, COP 2,8): vinter 1,59 kr, vår/höst 1,08 kr, sommar negativ (fjärrvärme nästan alltid). Med flödesavgift: 1,39 / 1,00 / negativ. Visa alla: `python3 ~/nibe-pi/nibe_price_control.py --show-thresholds`

## Webbsida
http://<pi-ip>:8080 – läge, spotpris, VP-kostnad vs fjärrvärme, senaste omslag, diagram idag/imorgon med brytpunktslinje, väderprognos, tabellen **Reläkanaler** och logg. Uppdateras varje minut. Sidan har knappar för manuell styrning, se nedan.

Tabellen Reläkanaler visar för kanal 1, 2 och 3 läget **av**, **till** eller **skulle slå till i torrkörning**, plus orsaken. För kanal 3 visas också hur länge värmen har varit blockerad idag (sedan midnatt) och när nästa blockering tidigast är tillåten.

## Väderprognos och kurvstyrning
Webbsidan visar SMHI:s punktprognos (snow1g) för Västerås: temperatur nu, medel nästa 6/12/24 h, en 48 h-kurva och en **föreslagen kurvjustering**. Δ = temperaturen om `weather_lead_hours` minus nu. Δ ≤ −4 °C → +1 steg, ≤ −8 → +2; Δ ≥ +4 → −1, ≥ +8 → −2; annars 0.

F370 har bara ett värde för extern justering, så kanal 2 är antingen av eller till med det fasta steget i meny 1.9.2. Förslaget översätts så här:
- Förslag **+1 eller +2** (Δ ≤ −4 °C): kanal 2 till. Kurvan höjs med värdet i meny 1.9.2, oavsett om förslaget var +1 eller +2.
- Förslag **0**: kanal 2 och 3 av, om inte kanal 2 hålls kvar av hysteres eller minsta till-tid.
- Förslag **−1 eller −2** (Δ ≥ +4 °C): kanal 3 får blockera värmen, inom säkerhetsgränserna nedan.

Kanal 2 släpper först när Δ har gått över −3 °C, och den ligger till minst 45 min och av minst 45 min. Det minskar täta omslag runt gränsen.

Kanal 3 blockerar högst 45 min per gång, väntar minst 2 h efter att en blockering slutat, och blockerar högst 2 h sammanlagt under de senaste 24 h. Den blockerar inte om utetemperaturen enligt prognosen är under −5 °C, och inte medan kanal 2 är till. Kanal 2 och 3 är aldrig till samtidigt. Kanal 3 slår inte heller till, och släpps om den är till, medan kanal 1 (blockera kompressor) är till. Om prognosen slutar visa varmare släpps blockeringen direkt. Kontrollen görs var 5:e minut (`interval_seconds`), så en blockering kan bli upp till ungefär 5 min längre än 45 min.

Om prognosen saknas släpps kanal 2 och 3 (normal drift). Om SMHI inte svarar används den cachade prognosen bara om den är högst `weather_max_age_hours` (3 h) gammal, räknat på både filens ändringstid och prognosens `referenceTime`. En äldre cache räknas som saknad prognos.

I torrkörning loggas och visas vad kanal 2 och 3 **skulle** göra. Pinnarna rörs inte. Kanal 1 beter sig som tidigare i torrkörning.

## Test av prognosen
```bash
python3 ~/nibe-pi/nibe_price_control.py --dry-run --test-forecast-delta -6   # kallare, kanal 2
python3 ~/nibe-pi/nibe_price_control.py --dry-run --test-forecast-delta 6    # varmare, kanal 3
python3 ~/nibe-pi/nibe_price_control.py --dry-run --test-forecast-delta 6 --test-outdoor -8
```
`--dry-run` tvingar torrkörning även om config skulle ändras. Testet skriver till state.json, så tjänsten skriver över testläget vid nästa kontroll (inom 5 min). Kör inte testet utan `--dry-run` när reläerna är inkopplade mot F370.

## Felsäkert
Vid start och vid avslut (SIGTERM, t.ex. `systemctl --user restart`, eller fel) släpps alla tre reläer: av betyder att pinnen är hög när `relay_active_low` är true.

Om tjänsten dödas med SIGKILL eller kraschar kör systemd `relay_failsafe.py` (`ExecStopPost`), som slår av alla tre reläpinnar i live-läge. I torrkörning rörs pinnarna inte. Tjänsten körs med `Type=notify` och `WatchdogSec=900`: skriptet skickar `WATCHDOG=1` varje styrvarv, och systemd startar om det om det slutar svara.

`state.json` skrivs atomärt (temporär fil + `os.replace`). Om filen ändå är trasig loggas en varning och den sparas som `state.json.corrupt`. Config kontrolleras vid start, t.ex. att `cop` > 0; vid fel avslutas skriptet med felkod 2.

Koppla varje kanal på reläets **COM och NO**. Ett relä som inte är draget har då öppen kontakt, och F370 går normalt om Pi:n dör eller tappar strömmen.

**Vid uppstart:** GPIO-pinnarna är ingångar tills skriptet startar. De flesta reläkort med aktiv låg ingång har pull-up, så reläet är oftast av under den tiden, men det är inte garanterat. Titta att inget relä drar när Pi:n startar om.

## Tjänsten
Installerad som **användartjänst** (ingen sudo behövs): `~/.config/systemd/user/nibe-price-control.service`. Linger är påslaget (`loginctl enable-linger $USER`), så den startar vid boot utan inloggning. Skapa **inte** någon `/etc/systemd/system/nibe-price-control.service` – då körs skriptet dubbelt och båda försöker styra samma GPIO.

```bash
systemctl --user status nibe-price-control
journalctl --user -u nibe-price-control -f
systemctl --user restart nibe-price-control   # efter ändrad config
```

## Inkoppling
| Kanal | Pi | Relä | F370 AUX | Plint på AA3-X6 | Funktion i meny 5.4 |
|---|---|---|---|---|---|
| 1 | GPIO17, pin 11 | IN1 | AUX1 | X6:9–10 | Blockera kompressor |
| 2 | GPIO27, pin 13 | IN2 | AUX2 | X6:11–12 | extern justering |
| 3 | GPIO22, pin 15 | IN3 | AUX3 | X6:13–14 | extern blockering av värme |

Varje relä: COM + NO till de två plintarna för sin AUX. 5 V (pin 2) till reläkortets VCC, GND (pin 6) till GND. AUX1 för kanal 1 är det som redan stod i den här README:n.

## Gå live när reläerna är inkopplade
1. Koppla enligt tabellen ovan. Strömlöst, gärna av elektriker. Kontakterna ska vara potentialfria.
2. Meny 5.4: AUX1 = Blockera kompressor, AUX2 = extern justering, AUX3 = extern blockering av värme. Meny 1.9.2: sätt extern justering till +2. Kontrollera meny 3.3/5.1.12 att elpatronen inte går in när kompressorn blockeras.
3. `sudo apt install -y python3-gpiozero python3-lgpio` och `sudo usermod -aG gpio $USER` (logga ut/in). Redan gjort om klicktestet fungerade.
4. Sätt `"dry_run": false` i config.json och `systemctl --user restart nibe-price-control`.
5. Testa kanal 1: `python3 ~/nibe-pi/nibe_price_control.py --test-price 3.0` ska klicka reläet och pumpen visa blockerad kompressor. Gör bara detta när du vill att reläet faktiskt ska dra.

## Tester
```bash
python3 tests/test_curve.py
```
Testerna kör kurvstyrningen för kanal 2 och 3, spärren mellan kanal 1 och 3, hysteres och hålltid för kanal 1, prisfel, trasig state.json, gammal vädercache, sommar-/vintertid, config-validering, rensning och rotation av loggar, webbsidans anslutningstak och sd_notify. De använder bara temporära kataloger och rör inte GPIO.

## Manuell styrning
Under **Styrning** på webbsidan finns fem knappar: **CH1**, **CH2**, **CH3**, **CH4** och en knapp som byter mellan **automatisk** och **manuell** reglering. Läget visas tydligt som AUTOMATISK REGLERING eller MANUELL REGLERING. Knapparna skickar POST (GET ändrar inget) och fungerar utan JavaScript.

- Reläknapparna fungerar bara i manuellt läge. I automatiskt läge är de grå och tryck ignoreras.
- Varje reläknapp växlar sin kanal (till/av). Ändringen görs direkt när knappen trycks.
- När man byter till manuell reglering står reläerna kvar som de var.
- När man byter tillbaka till automatisk reglering körs styrningen direkt, utan att vänta på nästa 5-minutersvarv. CH4 slås då av, eftersom CH4 bara styrs manuellt.
- I manuellt läge gäller inte kanal 1:s minsta hålltid (`min_switch_interval_minutes`); knappen är ditt direkta beslut.
- Läget och de manuella relälägena sparas i `state.json` (atomärt). Startar tjänsten om i manuellt läge återställs reläerna till de sparade lägena. I automatiskt läge börjar alla reläer av och styrningen bestämmer sedan.
- Varje knapptryck och varje lägesbyte loggas.

Spärrar (tillståndsmaskin), både manuellt och automatiskt:
- **CH2 och CH3 är antingen/eller.** Slås den ena till släpps den andra först (bryt-före-slut, med 0,2 s paus), så de är aldrig till samtidigt.
- **CH3 kan inte slås till medan CH1 är till.** I manuellt läge vägras trycket och sidan visar "CH3 kan inte slås till medan CH1 är till. Slå av CH1 först."
- **Slås CH1 till medan CH3 är till släpps CH3** (CH3 släpps innan CH1 slås till).
- CH4 har inga spärrar.

I manuellt läge fortsätter styrningen att räkna och visa vad automatiken skulle göra, men reläerna ändras bara av knapparna.
