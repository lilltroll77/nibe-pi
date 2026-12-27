#!/usr/bin/env python3
"""NIBE F370 – elprisstyrning via Raspberry Pi och AUX-relä (meny 5.4 "Blockera kompressor").

Slutet relä (COM+NO på t.ex. AA3-X6:9-10) = kompressor blockerad -> fjärrvärme tar över.
Öppet relä = normal drift (fail-safe vid strömavbrott, krasch eller prisfel).

Kanal 2 (GPIO27) sluter AUX "extern justering" när prognosen visar att det blir kallare.
Kanal 3 (GPIO22) sluter AUX "extern blockering av värme" korta stunder när prognosen
visar att det blir klart varmare. Kanal 2 och 3 är aldrig aktiva samtidigt.
Vid start och avslut släpps alla reläer (av = pinne HÖG när relay_active_low).
Inställningar läses från config.json bredvid skriptet (eller --config).
I dry_run-läge importeras/rörs GPIO aldrig.
"""
from __future__ import annotations
import argparse, json, logging, os, signal, socket, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
API = "https://www.elprisetjustnu.se/api/v1/prices"

DEFAULTS = {
    "dry_run": True,                       # True = logga bara, rör aldrig GPIO
    "price_zone": "SE3",                   # Västerås
    "cop": 2.8,                            # F370 riktvärde i drift (2,5-3,2)
    "vat_rate": 0.25,
    "supplier_markup_ex_vat_kr_kwh": 0.0998, # Tibber: fast påslag 6 öre + rörlig kostnad ~3,98 öre (4,975 inkl. moms, nov) exkl. moms
    "grid_fee_inc_vat_kr_kwh": 0.505,      # Mälarenergi Elnät 2027: 40,40 öre exkl. / 50,50 öre inkl. moms
    "energy_tax_inc_vat_kr_kwh": 0.4525,   # Energiskatt 2027: 36,2 öre exkl. moms (Skatteverket) = 45,25 öre inkl.
    "district_heating_tariff": "utan_flodesavgift",  # eller "med_flodesavgift"
    # Mälarenergi villa 2027, kr/kWh inkl. moms, per månad (1-12)
    "district_heating_prices": {
        "utan_flodesavgift": {"1": 1.095, "2": 1.095, "3": 0.87, "4": 0.87, "5": 0.87, "6": 0.27,
                               "7": 0.27, "8": 0.27, "9": 0.87, "10": 0.87, "11": 0.87, "12": 1.095},
        "med_flodesavgift": {"1": 1.005, "2": 1.005, "3": 0.835, "4": 0.835, "5": 0.835, "6": 0.295,
                              "7": 0.295, "8": 0.295, "9": 0.835, "10": 0.835, "11": 0.835, "12": 1.005}
        # Flödesavgiften 3 kr/m3 (jan-apr, okt-dec) beror på returtemperatur och räknas inte in här.
    },
    "hysteresis_kr_kwh": 0.05,
    "min_switch_interval_minutes": 45,
    "gpio_pin": 17,                        # BCM 17 = fysisk pin 11
    "relay_active_low": True,
    "interval_seconds": 300,
    "state_file": "~/nibe-pi/state.json",
    "cache_dir": "/tmp/nibe-price-cache",
    "web_port": 8080,                      # 0 = ingen webbsida
    "web_bind": "0.0.0.0",                 # adress som webbsidan lyssnar på (0.0.0.0 = hela LAN, 127.0.0.1 = bara Pi:n)
    "web_max_connections": 8,              # högsta antal samtidiga webbanslutningar
    # Väderprognos (SMHI snow1g) – styr kanal 2 och 3 (kurvjustering/blockering av värme)
    "weather_lat": 59.61,
    "weather_lon": 16.55,
    "weather_refresh_minutes": 60,
    "weather_max_age_hours": 3,            # äldre cachad prognos (när SMHI inte svarar) räknas som saknad
    "price_cache_keep_days": 3,            # prisfiler i cache_dir äldre än så rensas
    "weather_lead_hours": 6,               # golvvärme: titta ca 6 h framåt
    "weather_step1_delta_c": 4.0,          # |delta| >= 4 °C -> 1 steg
    "weather_step2_delta_c": 8.0,          # |delta| >= 8 °C -> 2 steg
    # Kanal 2: extern justering (höjer kurvan), kanal 3: extern blockering av värme
    "gpio_pin_ch2": 27,                    # BCM 27 = fysisk pin 13, IN2
    "gpio_pin_ch3": 22,                    # BCM 22 = fysisk pin 15, IN3
    "gpio_pin_ch4": 23,                    # BCM 23 = fysisk pin 16, IN4 (CH4, ingen funktion i auto ännu)
    "curve_ch2_enabled": True,
    "heatblock_ch3_enabled": True,
    "f370_extern_justering_steps": 2,      # värdet i F370 meny 1.9.2, endast för visning
    "curve_ch2_on_delta_c": 4.0,           # Δ <= -4 °C -> kanal 2 till (förslag +1 eller +2)
    "curve_ch2_off_delta_c": 3.0,          # kanal 2 släpper först när Δ > -3 °C (hysteres 1 °C)
    "curve_ch2_min_on_minutes": 45,        # kanal 2 ligger kvar minst så länge (= min_switch_interval_minutes)
    "curve_ch2_min_off_minutes": 45,       # och är av minst så länge innan den får slå till igen
    "heatblock_ch3_on_delta_c": 4.0,       # Δ >= +4 °C -> kanal 3 får blockera (förslag -1 eller -2)
    "heatblock_ch3_max_minutes": 45,       # längsta blockering per gång
    "heatblock_ch3_min_gap_minutes": 120,  # minst så länge mellan två blockeringar
    "heatblock_ch3_max_minutes_per_24h": 120,  # sammanlagd blockering senaste 24 h
    "heatblock_ch3_min_outdoor_c": -5.0,   # ingen blockering om ute är kallare än så
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("nibe")
import collections, html, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
LOGBUF: collections.deque = collections.deque(maxlen=60)
class _BufHandler(logging.Handler):
    def emit(self, record):
        LOGBUF.append(self.format(record))
_bh = _BufHandler(); _bh.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S")); log.addHandler(_bh)


def load_config(path: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if path.exists():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    validate_config(cfg)
    return cfg


def validate_config(cfg: dict) -> None:
    """Avbryter med ValueError om config har orimliga värden."""
    errs = []

    def num(key, lo=None, hi=None, strict_lo=False):
        v = cfg.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            errs.append(f"{key} måste vara ett tal (är {v!r})")
            return
        if lo is not None and (v <= lo if strict_lo else v < lo):
            errs.append(f"{key} måste vara {'>' if strict_lo else '>='} {lo} (är {v})")
        if hi is not None and v > hi:
            errs.append(f"{key} måste vara <= {hi} (är {v})")

    num("cop", 0, strict_lo=True)
    for k in ("dry_run", "relay_active_low", "curve_ch2_enabled", "heatblock_ch3_enabled"):
        if not isinstance(cfg.get(k), bool):
            errs.append(f"{k} måste vara true eller false (är {cfg.get(k)!r})")
    for k in ("hysteresis_kr_kwh", "min_switch_interval_minutes", "curve_ch2_min_on_minutes",
              "curve_ch2_min_off_minutes", "heatblock_ch3_min_gap_minutes"):
        num(k, 0)
    for k in ("interval_seconds", "weather_refresh_minutes", "weather_max_age_hours", "weather_lead_hours",
              "heatblock_ch3_max_minutes", "heatblock_ch3_max_minutes_per_24h", "price_cache_keep_days"):
        num(k, 0, strict_lo=True)
    num("web_port", 0, 65535)
    num("web_max_connections", 1, 1000)
    num("weather_lat", -90, 90)
    num("weather_lon", -180, 180)
    if not isinstance(cfg.get("web_bind"), str) or not cfg.get("web_bind"):
        errs.append(f"web_bind måste vara en adress som text (är {cfg.get('web_bind')!r})")
    pins = []
    for k in ("gpio_pin", "gpio_pin_ch2", "gpio_pin_ch3", "gpio_pin_ch4"):
        v = cfg.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 27:
            errs.append(f"{k} måste vara ett BCM-nummer 0-27 (är {v!r})")
        else:
            pins.append(v)
    if len(pins) == 4 and len(set(pins)) != 4:
        errs.append("gpio_pin, gpio_pin_ch2, gpio_pin_ch3 och gpio_pin_ch4 måste vara olika")
    if cfg.get("price_zone") not in ("SE1", "SE2", "SE3", "SE4"):
        errs.append(f"price_zone måste vara SE1-SE4 (är {cfg.get('price_zone')!r})")
    tariff = cfg.get("district_heating_tariff")
    prices = cfg.get("district_heating_prices")
    if not isinstance(prices, dict) or tariff not in prices:
        errs.append(f"district_heating_tariff okänd (är {tariff!r})")
    else:
        try:
            for m in range(1, 13):
                float(prices[tariff][str(m)])
        except Exception:
            errs.append(f"district_heating_prices[{tariff!r}] saknar pris för någon månad 1-12")
    if errs:
        raise ValueError("Ogiltig config: " + "; ".join(errs))


def dh_price(cfg: dict, now: datetime) -> float:
    return float(cfg["district_heating_prices"][cfg["district_heating_tariff"]][str(now.month)])


def fixed_el_costs(cfg: dict) -> float:
    return cfg["grid_fee_inc_vat_kr_kwh"] + cfg["energy_tax_inc_vat_kr_kwh"]


def el_total(cfg: dict, spot: float) -> float:
    return (spot + cfg["supplier_markup_ex_vat_kr_kwh"]) * (1 + cfg["vat_rate"]) + fixed_el_costs(cfg)


def breakeven_spot(cfg: dict, dh: float) -> float:
    return (dh * cfg["cop"] - fixed_el_costs(cfg)) / (1 + cfg["vat_rate"]) - cfg["supplier_markup_ex_vat_kr_kwh"]


def purge_price_cache(cfg: dict) -> None:
    """Tar bort cachade prisfiler som är äldre än price_cache_keep_days (rör inte smhi.json)."""
    cache = Path(cfg["cache_dir"])
    limit = float(cfg.get("price_cache_keep_days", 3)) * 86400
    try:
        for f in cache.glob("*_SE?.json"):
            try:
                if time.time() - f.stat().st_mtime > limit:
                    f.unlink()
                    log.info("Rensade gammal prisfil %s", f.name)
            except OSError:
                pass
    except OSError:
        pass


def fetch_prices(cfg: dict, now: datetime) -> list:
    cache = Path(cfg["cache_dir"]); cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"{now:%Y-%m-%d}_{cfg['price_zone']}.json"
    if f.exists():
        try:
            return json.loads(f.read_text())
        except Exception:
            pass
    url = f"{API}/{now:%Y}/{now:%m-%d}_{cfg['price_zone']}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "nibe-f370-price-control/2.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read().decode()
    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError("tomt prissvar")
    f.write_text(raw)
    return data


def current_spot(cfg: dict, now: datetime):
    for e in fetch_prices(cfg, now):
        if datetime.fromisoformat(e["time_start"]) <= now < datetime.fromisoformat(e["time_end"]):
            return float(e["SEK_per_kWh"]), e["time_start"][11:16] + "-" + e["time_end"][11:16]
    raise LookupError("inget prisintervall för nu")


BREAK_BEFORE_MAKE_SECONDS = 0.2   # paus mellan att kanal 2/3 släpps och den andra slås till
CTRL_LOCK = threading.RLock()     # skyddar reläer och state mellan styrloopen och webbknapparna
WAKE = threading.Event()         # väcker styrloopen direkt, t.ex. när man går tillbaka till auto


class Relay:
    """Fyra reläkanaler. I dry_run importeras/rörs GPIO aldrig (level håller ändå reda på läget)."""
    NAMES = {1: "kanal 1 kompressorblockering", 2: "kanal 2 extern justering", 3: "kanal 3 blockera värme",
             4: "kanal 4 (CH4)"}
    CHANNELS = (1, 2, 3, 4)

    def __init__(self, cfg: dict, initial: bool = False):
        self.dry = cfg["dry_run"]
        self.pins = {1: int(cfg["gpio_pin"]), 2: int(cfg["gpio_pin_ch2"]), 3: int(cfg["gpio_pin_ch3"]),
                     4: int(cfg.get("gpio_pin_ch4", 23))}
        self.dev: dict = {}
        self.level = {1: False, 2: False, 3: False, 4: False}
        if not self.dry:
            from gpiozero import OutputDevice  # importeras bara i live-läge
            for ch, pin in self.pins.items():
                # initial_value=False = av = pinne hög vid aktiv-låg: alla reläer av vid start
                self.dev[ch] = OutputDevice(pin, active_high=not cfg["relay_active_low"], initial_value=False)
            log.info("Start: alla reläer av (GPIO %s)", ", ".join(str(p) for p in self.pins.values()))

    def set(self, block: bool):
        txt = "SLUTET (blockera kompressor)" if block else "ÖPPET (normal drift)"
        if self.dry:
            self.level[1] = bool(block)
            log.info("[DRY-RUN] GPIO %d skulle sättas %s", self.pins[1], txt)
        else:
            self.dev[1].on() if block else self.dev[1].off()
            self.level[1] = bool(block)
            log.info("GPIO %d satt %s", self.pins[1], txt)

    def set_channel(self, ch: int, on: bool, reason: str = ""):
        word = "TILL" if on else "AV"
        if self.dry:
            self.level[ch] = bool(on)
            log.info("[DRY-RUN] GPIO %d (%s) skulle sättas %s%s", self.pins[ch], self.NAMES[ch], word,
                     f" – {reason}" if reason else "")
        else:
            self.dev[ch].on() if on else self.dev[ch].off()
            self.level[ch] = bool(on)
            log.info("GPIO %d (%s) satt %s%s", self.pins[ch], self.NAMES[ch], word, f" – {reason}" if reason else "")

    def all_off(self):
        for ch in self.CHANNELS:
            if ch in self.dev:
                self.dev[ch].off()
            self.level[ch] = False

    def apply(self, want: dict, reasons: dict | None = None) -> None:
        """Sätter kanalerna till want {kanal: till/av}. Kanaler som saknas i want lämnas orörda.

        Bryt-före-slut: alla kanaler som ska av slås av först, sedan slås de som ska till på.
        Kanal 2 och 3 slås aldrig till samtidigt (om båda begärs vinner kanal 2), och kanal 3
        slås aldrig till medan kanal 1 är till.
        """
        reasons = reasons or {}
        want = {ch: bool(v) for ch, v in want.items()}
        if want.get(2) and want.get(3):
            log.error("Kanal 2 och 3 begärdes till samtidigt – kanal 3 hålls av")
            want[3] = False
        ch1_after = want.get(1, self.level[1])
        if want.get(3) and ch1_after:
            log.error("Kanal 3 begärdes till medan kanal 1 är till – kanal 3 hålls av")
            want[3] = False
        turned_off_23 = False
        for ch in self.CHANNELS:
            if ch in want and not want[ch] and self.level[ch]:
                if ch == 1:
                    self.set(False)
                else:
                    self.set_channel(ch, False, reasons.get(ch, ""))
                if ch in (2, 3):
                    turned_off_23 = True
        for ch in self.CHANNELS:
            if want.get(ch) and not self.level[ch]:
                if ch in (2, 3) and turned_off_23:
                    time.sleep(BREAK_BEFORE_MAKE_SECONDS)
                if ch == 1:
                    self.set(True)
                else:
                    self.set_channel(ch, True, reasons.get(ch, ""))

    def close(self):
        self.all_off()
        for dev in self.dev.values():
            dev.close()
        self.dev.clear()


def load_state(p: Path) -> dict:
    if not p.exists():
        return {"block_compressor": False, "last_switch": None}
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            raise ValueError("state är inte ett JSON-objekt")
        return st
    except Exception as exc:
        log.warning("Kunde inte läsa %s (%s) – börjar om från standardläge: kanal 1 av, hålltider och "
                    "kanal 3:s budget nollställs", p, exc)
        try:
            bad = p.with_name(p.name + ".corrupt")
            os.replace(p, bad)
            log.warning("Den trasiga filen sparades som %s", bad)
        except OSError:
            pass
        return {"block_compressor": False, "last_switch": None}


def save_state(p: Path, st: dict) -> None:
    """Skriver state atomärt (tmp-fil + os.replace), så en krasch mitt i skrivningen inte ger en trasig fil."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(st, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def step(cfg: dict, relay: Relay, state_path: Path, test_spot: float | None = None,
         test_delta: float | None = None, test_outdoor: float | None = None) -> None:
    now = datetime.now(TZ)
    st = load_state(state_path)
    manual = is_manual(st)
    cur = bool(st.get("block_compressor"))
    try:
        spot, label = (test_spot, "TEST") if test_spot is not None else current_spot(cfg, now)
    except Exception as exc:
        log.error("Prishämtning misslyckades (%s) – fail-safe: normal drift", exc)
        if not manual:
            relay.set(False)
        if cur:
            st.update(block_compressor=False, last_switch=now.isoformat())
        # Kanal 2 och 3 beror på prognosen, inte på priset, så de utvärderas ändå.
        w = None
        try:
            w = weather_summary(cfg, test_delta, test_outdoor)
        except Exception as wexc:
            log.warning("Prognosfel: %s", wexc)
        try:
            # Prisfel -> kanal 1 släppt (ovan), så kanal 3 får användas.
            info = update_curve_channels(cfg, st, now, w, ch1_on=False)
        except Exception as cexc:
            log.error("Kurvstyrning misslyckades (%s) – fail-safe: kanal 2 och 3 av", cexc)
            st["ch2_on"] = st["ch3_on"] = False
            info = {"ch2_on": False, "ch3_on": False, "ch2_reason": "fel", "ch3_reason": "fel"}
        if manual:
            log.info("Manuellt läge: automatikens beslut används inte, reläerna står kvar som de ställts manuellt")
        else:
            relay.apply({1: False, 2: bool(info["ch2_on"]), 3: bool(info["ch3_on"]), 4: False},
                        {2: info.get("ch2_reason", ""), 3: info.get("ch3_reason", "")})
        remember_outputs(st, relay)
        save_state(state_path, st)
        return
    dh = dh_price(cfg, now)
    el = el_total(cfg, spot)
    hp = el / cfg["cop"]
    be = breakeven_spot(cfg, dh)
    h = cfg["hysteresis_kr_kwh"]
    want = (hp >= dh - h) if cur else (hp > dh + h)
    reason = "oförändrat"
    new = cur
    if want != cur:
        last = _parse(st.get("last_switch"))
        if last and now - last < timedelta(minutes=cfg["min_switch_interval_minutes"]):
            reason = "minsta hålltid ej passerad"
        else:
            new = want; reason = "byter läge"
    log.info("%s %s | spot %.3f kr exkl. moms | el tot %.2f | VP-värme (COP %.2f) %.3f kr/kWh | "
             "fjärrvärme %s mån %d: %.3f kr/kWh | brytpunkt spot %.3f kr exkl. moms",
             label, cfg["price_zone"], spot, el, cfg["cop"], hp, cfg["district_heating_tariff"], now.month, dh, be)
    log.info("Beslut: %s (%s)", "BLOCKERA KOMPRESSOR -> fjärrvärme" if new else "NORMAL DRIFT -> värmepump", reason)
    if not manual:
        if new and relay.level.get(3):
            relay.apply({3: False}, {3: "kanal 1 slås till – kanal 3 släpps först"})
        relay.set(new)
    w = None
    try:
        w = weather_summary(cfg, test_delta, test_outdoor)
        if w:
            log.info("Prognos: nu %.1f °C, om %d h %.1f °C, Δ %+.1f -> förslag kurvjustering %+d steg%s",
                     w["now"], w["lead"], w["t_lead"], w["delta"], w["step"], " (TEST)" if test_delta is not None else "")
    except Exception as exc:
        log.warning("Prognosfel: %s", exc)
    try:
        info = update_curve_channels(cfg, st, now, w, ch1_on=bool(new))
    except Exception as exc:
        log.error("Kurvstyrning misslyckades (%s) – fail-safe: kanal 2 och 3 av", exc)
        st["ch2_on"] = st["ch3_on"] = False
        info = {"ch2_on": False, "ch3_on": False, "ch2_reason": "fel i kurvstyrningen", "ch3_reason": "fel i kurvstyrningen"}
    if manual:
        log.info("Manuellt läge: automatikens beslut används inte, reläerna står kvar som de ställts manuellt")
    else:
        relay.apply({2: bool(info["ch2_on"]), 3: bool(info["ch3_on"]), 4: False},
                    {2: info.get("ch2_reason", ""), 3: info.get("ch3_reason", "")})
    remember_outputs(st, relay)
    st.update(block_compressor=new, last_check=now.isoformat(), last_spot=spot, threshold_spot=round(be, 4))
    if new != cur:
        st["last_switch"] = now.isoformat()
    save_state(state_path, st)


SMHI_URL = "https://opendata-download-metfcst.smhi.se/api/category/snow1g/version/1/geotype/point/lon/{lon}/lat/{lat}/data.json"


def _forecast_age_seconds(f: Path, raw: str) -> float:
    """Ålder på en cachad prognos: äldsta av filens ändringstid och SMHI:s referenceTime/createdTime."""
    now_ts = time.time()
    ages = [now_ts - f.stat().st_mtime]
    try:
        d = json.loads(raw)
        ref = d.get("referenceTime") or d.get("createdTime")
        if ref:
            ages.append(now_ts - datetime.fromisoformat(ref.replace("Z", "+00:00")).timestamp())
    except Exception:
        pass
    return max(ages)


def fetch_weather(cfg: dict) -> list:
    """Returnerar [(datetime, temp)] från SMHI, cachat ca en timme. Tom lista vid fel.

    Om SMHI inte svarar används cachen bara om den är yngre än weather_max_age_hours,
    annars räknas prognosen som saknad (kanal 2 och 3 släpps).
    """
    cache = Path(cfg["cache_dir"]); cache.mkdir(parents=True, exist_ok=True)
    f = cache / "smhi.json"
    raw = None
    if f.exists() and time.time() - f.stat().st_mtime < cfg["weather_refresh_minutes"] * 60:
        raw = f.read_text()
        try:
            if _forecast_age_seconds(f, raw) > float(cfg["weather_max_age_hours"]) * 3600:
                raw = None  # filen är nyskriven men innehållet är gammalt -> hämta nytt
        except OSError:
            raw = None
    if raw is None:
        try:
            url = SMHI_URL.format(lon=round(cfg["weather_lon"], 4), lat=round(cfg["weather_lat"], 4))
            req = urllib.request.Request(url, headers={"User-Agent": "nibe-f370-price-control/2.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read().decode()
            tmp = f.with_name(".smhi.json.tmp")
            tmp.write_text(raw)
            os.replace(tmp, f)
        except Exception as exc:
            log.warning("SMHI-prognos kunde inte hämtas (%s)", exc)
            raw = None
            if f.exists():
                try:
                    cached = f.read_text()
                    age_h = _forecast_age_seconds(f, cached) / 3600
                    if age_h <= float(cfg["weather_max_age_hours"]):
                        raw = cached
                        log.info("Använder cachad SMHI-prognos (%.1f h gammal)", age_h)
                    else:
                        log.warning("Cachad SMHI-prognos är %.1f h gammal (max %g h) – prognosen räknas som saknad, "
                                    "kanal 2 och 3 släpps", age_h, float(cfg["weather_max_age_hours"]))
                except OSError:
                    pass
    if not raw:
        return []
    try:
        out = []
        for e in json.loads(raw)["timeSeries"]:
            t = e["data"].get("air_temperature")
            if t is not None:
                out.append((datetime.fromisoformat(e["time"].replace("Z", "+00:00")).astimezone(TZ), float(t)))
        return out
    except Exception as exc:
        log.warning("SMHI-svar kunde inte tolkas (%s)", exc)
        return []


def weather_summary(cfg: dict, test_delta: float | None = None, test_outdoor: float | None = None) -> dict | None:
    ts = fetch_weather(cfg)
    now = datetime.now(TZ)
    # Jämför tidpunkter i UTC, så att den dubbla timmen vid övergång till vintertid inte blir fel.
    u = lambda d: d.astimezone(timezone.utc)
    now_u = u(now)
    fut = [(t, v) for t, v in ts if u(t) >= now_u - timedelta(minutes=30)] if ts else []
    if not fut:
        if test_delta is None:
            return None
        # Testläge utan prognos: hitta på en serie så att simuleringen ändå kan köras.
        t_now = 0.0 if test_outdoor is None else float(test_outdoor)
        fut = [(now, t_now)]
    t_now = fut[0][1]
    avg = lambda h: (lambda xs: sum(xs) / len(xs) if xs else None)([v for t, v in fut if u(t) <= now_u + timedelta(hours=h)])
    lead = cfg["weather_lead_hours"]
    t_lead = min(fut, key=lambda tv: abs((u(tv[0]) - (now_u + timedelta(hours=lead))).total_seconds()))[1]
    d = t_lead - t_now
    if test_outdoor is not None:
        t_now = float(test_outdoor)
    if test_delta is not None:
        d = float(test_delta)
        t_lead = t_now + d
    s1, s2 = cfg["weather_step1_delta_c"], cfg["weather_step2_delta_c"]
    step = 2 if d <= -s2 else 1 if d <= -s1 else -2 if d >= s2 else -1 if d >= s1 else 0
    return {"now": t_now, "avg6": avg(6), "avg12": avg(12), "avg24": avg(24), "lead": lead,
            "t_lead": t_lead, "delta": d, "step": step,
            "series": [(t, v) for t, v in fut if u(t) <= now_u + timedelta(hours=48)]}



def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def _parse(v) -> datetime | None:
    """Tolkar en ISO-tid. Saknas tidszon antas Europe/Stockholm, så jämförelser med 'now' aldrig ger TypeError."""
    try:
        if not v:
            return None
        d = datetime.fromisoformat(v)
        return d if d.tzinfo is not None else d.replace(tzinfo=TZ)
    except Exception:
        return None


def _minutes(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds() / 60


def _ch3_intervals(st: dict) -> list:
    out = []
    for iv in st.get("ch3_intervals") or []:
        a, b = _parse(iv.get("start")), _parse(iv.get("end"))
        if a:
            out.append([a, b])
    return out


def _overlap_minutes(intervals: list, start: datetime, end: datetime, now: datetime) -> float:
    tot = 0.0
    for a, b in intervals:
        b = b or now
        lo, hi = max(a, start), min(b, end)
        if hi > lo:
            tot += _minutes(hi, lo)
    return tot


def update_curve_channels(cfg: dict, st: dict, now: datetime, w: dict | None, ch1_on: bool = False) -> dict:
    """Bestämmer önskat läge för kanal 2 (extern justering) och kanal 3 (blockera värme).

    w = vädersammanfattning med "delta" och "now", eller None om prognosen saknas.
    Returnerar dict med on/reason för varje kanal samt tider för kanal 3. Ändrar st.
    ch1_on = kanal 1 (blockera kompressor) är till: då får kanal 3 varken slå till eller ligga kvar.
    """
    dry = bool(cfg["dry_run"])
    ch2 = bool(st.get("ch2_on"))
    ch3 = bool(st.get("ch3_on"))
    intervals = _ch3_intervals(st)
    lead = cfg["weather_lead_hours"]

    # Öppen blockering som saknar pågående läge (t.ex. efter omstart) avslutas.
    if not ch3:
        for iv in intervals:
            if iv[1] is None:
                iv[1] = now

    if w is None:
        delta = outdoor = None
    else:
        delta, outdoor = float(w["delta"]), float(w["now"])

    # ---------- kanal 2 ----------
    on_d = float(cfg["curve_ch2_on_delta_c"])
    off_d = float(cfg["curve_ch2_off_delta_c"])
    ch2_changed = _parse(st.get("ch2_changed"))
    if not cfg["curve_ch2_enabled"]:
        new2, r2 = False, "kanal 2 är avstängd i config"
    elif delta is None:
        new2, r2 = False, "prognos saknas – fail-safe, kanal 2 av"
    elif not ch2:
        if delta <= -on_d:
            since = _minutes(now, ch2_changed) if ch2_changed else None
            if since is not None and since < float(cfg["curve_ch2_min_off_minutes"]):
                new2 = False
                r2 = (f"Δ {delta:+.1f} °C, men kanal 2 har varit av bara {since:.0f} min "
                      f"(minst {cfg['curve_ch2_min_off_minutes']:g} min)")
            else:
                new2 = True
                r2 = (f"kallare om {lead} h: Δ {delta:+.1f} °C ≤ −{on_d:g} °C → höj kurvan "
                      f"{cfg['f370_extern_justering_steps']:+g} steg (meny 1.9.2)")
        else:
            new2, r2 = False, f"ingen höjning: Δ {delta:+.1f} °C, gräns −{on_d:g} °C"
    else:
        if delta > -off_d:
            held = _minutes(now, ch2_changed) if ch2_changed else None
            if held is not None and held < float(cfg["curve_ch2_min_on_minutes"]):
                new2 = True
                r2 = (f"Δ {delta:+.1f} °C, men kanal 2 hålls kvar minst "
                      f"{cfg['curve_ch2_min_on_minutes']:g} min (har varit till {held:.0f} min)")
            else:
                new2, r2 = False, f"kylan är över: Δ {delta:+.1f} °C > −{off_d:g} °C → kanal 2 av"
        else:
            new2 = True
            r2 = (f"kallare om {lead} h: Δ {delta:+.1f} °C → kurvan höjd "
                  f"{cfg['f370_extern_justering_steps']:+g} steg (meny 1.9.2)")

    # ---------- kanal 3 ----------
    max_blk = float(cfg["heatblock_ch3_max_minutes"])
    gap = float(cfg["heatblock_ch3_min_gap_minutes"])
    budget = float(cfg["heatblock_ch3_max_minutes_per_24h"])
    min_out = float(cfg["heatblock_ch3_min_outdoor_c"])
    thr = float(cfg["heatblock_ch3_on_delta_c"])
    used24 = _overlap_minutes(intervals, now - timedelta(hours=24), now, now)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today = _overlap_minutes(intervals, midnight, now, now)
    open_iv = next((iv for iv in intervals if iv[1] is None), None)
    ends = [iv[1] for iv in intervals if iv[1] is not None]
    last_end = max(ends) if ends else None

    wants = delta is not None and delta >= thr
    new3 = ch3
    if not cfg["heatblock_ch3_enabled"]:
        new3, r3 = False, "kanal 3 är avstängd i config"
    elif ch3:
        elapsed = _minutes(now, open_iv[0]) if open_iv else max_blk
        if delta is None:
            new3, r3 = False, "prognos saknas – fail-safe, blockeringen släpps"
        elif new2:
            new3, r3 = False, "kanal 2 är aktiv – blockeringen släpps"
        elif ch1_on:
            new3, r3 = False, "kanal 1 (blockera kompressor) är till – blockeringen släpps"
        elif outdoor < min_out:
            new3, r3 = False, f"ute {outdoor:.1f} °C < {min_out:g} °C – blockeringen släpps"
        elif not wants:
            new3, r3 = False, f"prognosen visar inte längre varmare: Δ {delta:+.1f} °C < +{thr:g} °C"
        elif elapsed >= max_blk:
            new3, r3 = False, f"max {max_blk:g} min blockering per gång uppnådd ({elapsed:.0f} min)"
        elif used24 >= budget:
            new3, r3 = False, f"max {budget:g} min blockering per 24 h uppnådd"
        else:
            new3 = True
            r3 = (f"varmare om {lead} h: Δ {delta:+.1f} °C ≥ +{thr:g} °C → värmen blockerad "
                  f"{elapsed:.0f} av max {max_blk:g} min")
    else:
        if delta is None:
            new3, r3 = False, "prognos saknas – ingen blockering"
        elif not wants:
            new3, r3 = False, f"ingen blockering: Δ {delta:+.1f} °C, gräns +{thr:g} °C"
        elif new2:
            new3, r3 = False, "kanal 2 är aktiv – kanal 3 blockerar inte"
        elif ch1_on:
            new3, r3 = False, "kanal 1 (blockera kompressor) är till – kanal 3 blockerar inte"
        elif outdoor < min_out:
            new3, r3 = False, f"ute {outdoor:.1f} °C < {min_out:g} °C – ingen blockering"
        elif last_end and _minutes(now, last_end) < gap:
            new3 = False
            r3 = (f"Δ {delta:+.1f} °C, men senaste blockeringen slutade för "
                  f"{_minutes(now, last_end):.0f} min sedan (minst {gap:g} min mellan)")
        elif used24 >= budget:
            new3, r3 = False, f"Δ {delta:+.1f} °C, men {used24:.0f} av max {budget:g} min per 24 h är använda"
        else:
            new3 = True
            r3 = f"varmare om {lead} h: Δ {delta:+.1f} °C ≥ +{thr:g} °C → blockera värmen kort"

    # Sista skydd: aldrig båda samtidigt.
    if new2 and new3:
        new3, r3 = False, "kanal 2 är aktiv – kanal 3 blockerar inte"
    if ch1_on and new3:
        new3, r3 = False, "kanal 1 (blockera kompressor) är till – kanal 3 blockerar inte"

    # Bokför blockeringar
    if new3 and not ch3:
        intervals.append([now, None])
        st["ch3_started"] = _iso(now)
    if ch3 and not new3:
        for iv in intervals:
            if iv[1] is None:
                iv[1] = now
        last_end = now
        st["ch3_started"] = None
    if new2 != ch2:
        st["ch2_changed"] = _iso(now)

    # Spara och rensa intervall äldre än 48 h
    keep = []
    for a, b in intervals:
        if (b or now) >= now - timedelta(hours=48):
            keep.append({"start": _iso(a), "end": _iso(b)})
    st["ch3_intervals"] = keep
    st["ch2_on"], st["ch3_on"] = new2, new3
    st["ch2_reason"], st["ch3_reason"] = r2, r3

    used24 = _overlap_minutes(intervals, now - timedelta(hours=24), now, now)
    today = _overlap_minutes(intervals, midnight, now, now)

    # Nästa tillåtna start för kanal 3
    nxt = now
    if last_end and not new3:
        nxt = max(nxt, last_end + timedelta(minutes=gap))
    if used24 >= budget and not new3:
        # hitta när tillräckligt mycket av 24 h-fönstret har fallit bort
        t = now
        for _ in range(24 * 12):
            if _overlap_minutes(intervals, t - timedelta(hours=24), t, t) < budget:
                break
            t += timedelta(minutes=5)
        nxt = max(nxt, t)
    if new3:
        next_txt = "blockerar nu"
    elif not cfg["heatblock_ch3_enabled"]:
        next_txt = "kanal 3 avstängd"
    elif nxt <= now:
        next_txt = "nu (om prognosen visar varmare)"
    else:
        next_txt = f"{nxt:%Y-%m-%d %H:%M}"
    if new2 and not new3:
        next_txt += " – tidigast när kanal 2 är av"

    def label(on: bool, enabled: bool) -> str:
        if not enabled:
            return "avstängd"
        if on:
            return "skulle slå till i torrkörning" if dry else "till"
        return "av (torrkörning, skulle vara av)" if dry else "av"

    info = {
        "dry_run": dry,
        "delta": delta, "outdoor": outdoor,
        "ch2_on": new2, "ch3_on": new3,
        "ch2_state": label(new2, bool(cfg["curve_ch2_enabled"])),
        "ch3_state": label(new3, bool(cfg["heatblock_ch3_enabled"])),
        "ch2_reason": r2, "ch3_reason": r3,
        "ch3_today_min": round(today, 1),
        "ch3_24h_min": round(used24, 1),
        "ch3_next_allowed": next_txt,
        "steps": cfg["f370_extern_justering_steps"],
    }
    st["curve"] = info
    return info


# ---------- Manuell styrning (webbknappar) ----------
def is_manual(st: dict) -> bool:
    return st.get("mode") == "manual"


def relay_outputs(st: dict) -> dict:
    out = st.get("relay_outputs") or {}
    return {ch: bool(out.get(str(ch), False)) for ch in (1, 2, 3, 4)}


def remember_outputs(st: dict, relay) -> None:
    st["relay_outputs"] = {str(ch): bool(relay.level.get(ch, False)) for ch in (1, 2, 3, 4)}


def _manual_outputs(st: dict) -> dict:
    m = st.get("manual_outputs")
    if isinstance(m, dict):
        return {ch: bool(m.get(str(ch), False)) for ch in (1, 2, 3, 4)}
    return relay_outputs(st)


def _store_manual(st: dict, relay) -> None:
    remember_outputs(st, relay)
    st["manual_outputs"] = dict(st["relay_outputs"])


def enforce_interlocks(levels: dict) -> dict:
    """Ser till att sparade lägen aldrig har kanal 2 och 3 till samtidigt, eller kanal 1 och 3."""
    lv = dict(levels)
    if lv.get(2) and lv.get(3):
        lv[3] = False
    if lv.get(1) and lv.get(3):
        lv[3] = False
    return lv


def manual_toggle(cfg: dict, relay, state_path: Path, ch: int) -> tuple[bool, str]:
    """Växlar en kanal i manuellt läge. Returnerar (utfört, meddelande)."""
    with CTRL_LOCK:
        st = load_state(state_path)
        if not is_manual(st):
            msg = "Reläknapparna fungerar bara i manuellt läge. Byt till manuell reglering först."
            log.info("Manuell åtgärd nekad: CH%d – %s", ch, msg)
            return False, msg
        cur = {c: bool(relay.level.get(c, False)) for c in (1, 2, 3, 4)}
        target = not cur[ch]
        want = dict(cur)
        want[ch] = target
        notes = []
        if target and ch == 3 and cur[1]:
            msg = "CH3 kan inte slås till medan CH1 är till. Slå av CH1 först."
            log.info("Manuell åtgärd nekad: CH3 till – %s", msg)
            st["manual_message"] = msg
            save_state(state_path, st)
            return False, msg
        if target and ch == 1 and cur[3]:
            want[3] = False
            notes.append("CH3 släpptes eftersom CH1 slogs till")
        if target and ch == 2 and cur[3]:
            want[3] = False
            notes.append("CH3 släpptes först (CH2 och CH3 är antingen/eller)")
        if target and ch == 3 and cur[2]:
            want[2] = False
            notes.append("CH2 släpptes först (CH2 och CH3 är antingen/eller)")
        relay.apply(want, {c: "manuell" for c in (1, 2, 3, 4)})
        _store_manual(st, relay)
        msg = f"CH{ch} {'till' if target else 'av'}" + (" – " + "; ".join(notes) if notes else "")
        st["manual_message"] = msg
        st["last_manual_action"] = datetime.now(TZ).isoformat(timespec="seconds")
        save_state(state_path, st)
        log.info("Manuell åtgärd: %s (reläer: %s)", msg,
                 ", ".join(f"CH{c}={'till' if relay.level.get(c) else 'av'}" for c in (1, 2, 3, 4)))
        return True, msg


def set_mode(cfg: dict, relay, state_path: Path, manual: bool) -> str:
    """Byter mellan automatisk och manuell reglering."""
    with CTRL_LOCK:
        st = load_state(state_path)
        if manual:
            if is_manual(st):
                return "Manuell reglering är redan aktiv."
            st["mode"] = "manual"
            _store_manual(st, relay)
            msg = "Manuell reglering: reläerna står kvar som de var och styrs nu med knapparna."
            log.info("Manuell åtgärd: bytte till manuell reglering (reläer: %s)",
                     ", ".join(f"CH{c}={'till' if relay.level.get(c) else 'av'}" for c in (1, 2, 3, 4)))
        else:
            if not is_manual(st):
                return "Automatisk reglering är redan aktiv."
            st["mode"] = "auto"
            msg = "Automatisk reglering: styrningen tar över direkt."
            log.info("Manuell åtgärd: bytte till automatisk reglering")
        st["manual_message"] = msg
        save_state(state_path, st)
    if not manual:
        try:
            with CTRL_LOCK:
                step(cfg, relay, state_path)
        except Exception as exc:
            log.exception("Fel när automatiken tog över (%s) – fail-safe: alla reläer av", exc)
            with CTRL_LOCK:
                relay.all_off()
    return msg


def restore_after_start(cfg: dict, relay, state_path: Path) -> None:
    """Vid tjänstestart: i manuellt läge återställs de sparade manuella relälägena (med spärrarna)."""
    st = load_state(state_path)
    if is_manual(st):
        lv = enforce_interlocks(_manual_outputs(st))
        relay.apply(lv, {c: "återställt manuellt läge efter omstart" for c in (1, 2, 3, 4)})
        _store_manual(st, relay)
        save_state(state_path, st)
        log.info("Manuellt läge återställt efter start: %s",
                 ", ".join(f"CH{c}={'till' if lv[c] else 'av'}" for c in (1, 2, 3, 4)))
    else:
        st["mode"] = "auto"
        save_state(state_path, st)


def render_weather(cfg: dict) -> str:
    w = weather_summary(cfg)
    if not w:
        return "<h3>Väderprognos (SMHI)</h3><p>Prognosen är inte tillgänglig just nu.</p>"
    s = w["series"]; W, H = 960, 200
    vs = [v for _, v in s]; lo, hi = min(vs + [0]) - 1, max(vs + [0]) + 1
    t0 = s[0][0]; span = max((s[-1][0] - t0).total_seconds(), 1)
    x = lambda t: (t - t0).total_seconds() / span * (W - 20) + 10
    y = lambda v: H - 20 - (v - lo) / (hi - lo) * (H - 40)
    pts = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in s)
    ticks = "".join(f'<text x="{x(t):.0f}" y="{H-4}" font-size="11">{t:%d/%m %H}</text>' for t, v in s if t.hour % 6 == 0 and t.minute == 0)
    svg = (f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;background:#fafafa">'
           f'<line x1="0" x2="{W}" y1="{y(0):.1f}" y2="{y(0):.1f}" stroke="#999" stroke-dasharray="4 4"/>'
           f'<text x="4" y="{y(0)-3:.1f}" font-size="11" fill="#666">0 °C</text>'
           f'<polyline points="{pts}" fill="none" stroke="#f0ad4e" stroke-width="3"/>'
           f'<text x="{W-60}" y="14" font-size="12">{hi:.0f} °C</text><text x="{W-60}" y="{H-24}" font-size="12">{lo:.0f} °C</text>{ticks}</svg>')
    f = lambda v: "–" if v is None else f"{v:+.1f}".replace("+", "") + " °C"
    dd = lambda v: "–" if v is None else f"{v - w['now']:+.1f} °C"
    st = w["step"]; stxt = f"{st:+d} steg" if st else "0 (ingen justering)"
    return f"""<h3>Väderprognos Västerås (SMHI)</h3>
<table><tr><td>Ute nu (prognos)</td><td><b>{f(w['now'])}</b></td></tr>
<tr><td>Medel nästa 6 h</td><td>{f(w['avg6'])} ({dd(w['avg6'])})</td></tr>
<tr><td>Medel nästa 12 h</td><td>{f(w['avg12'])} ({dd(w['avg12'])})</td></tr>
<tr><td>Medel nästa 24 h</td><td>{f(w['avg24'])} ({dd(w['avg24'])})</td></tr>
<tr><td>Om {w['lead']} h</td><td>{f(w['t_lead'])} (Δ {w['delta']:+.1f} °C)</td></tr></table>
<div style="margin:10px 0;padding:10px;border:2px dashed #f0ad4e;border-radius:8px"><b>Föreslagen kurvjustering: {stxt}</b><br>
<small>Förslaget översätts till kanal 2 och 3, se tabellen nedan. Kallare om {w['lead']} h → höj kurvan, varmare → sänk (gränser ±{cfg['weather_step1_delta_c']:g}/±{cfg['weather_step2_delta_c']:g} °C).</small></div>
{svg}<p style="font-size:12px">Temperatur 48 h framåt. Data: SMHI öppna data, uppdateras ca varje timme.</p>"""



def render_channels(cfg: dict, st: dict) -> str:
    c = st.get("curve") or {}
    dry = bool(cfg["dry_run"])
    ch1_on = bool(st.get("block_compressor"))
    if ch1_on:
        ch1_state = "skulle slå till i torrkörning" if dry else "till"
    else:
        ch1_state = "av (torrkörning, skulle vara av)" if dry else "av"
    ch1_reason = "fjärrvärme billigare än värmepumpen" if ch1_on else "värmepumpen är billigast eller lika"
    manual = is_manual(st)
    out = relay_outputs(st)
    ch4_state = ("till" if out[4] else "av")
    ch4_reason = "styrs bara manuellt" if manual else "av i automatiskt läge"
    if manual:
        def mlabel(on):
            return ("till" if on else "av") + (" (torrkörning, pinnen rörs inte)" if dry else "")
        ch1_state = mlabel(out[1])
        ch4_state = mlabel(out[4])
        c = dict(c)
        c["ch2_state"] = mlabel(out[2])
        c["ch3_state"] = mlabel(out[3])
        ch1_reason = "manuellt läge – automatiken skulle: " + ch1_reason
        c["ch2_reason"] = "automatiken skulle: " + str(c.get("ch2_reason") or "–")
        c["ch3_reason"] = "automatiken skulle: " + str(c.get("ch3_reason") or "–")
    def cell(v):
        return html.escape(str(v if v is not None else "–"))
    steps = cfg["f370_extern_justering_steps"]
    return f"""<h3>Reläkanaler</h3>
<table>
<tr><th align="left">Kanal</th><th align="left">Funktion</th><th align="left">Läge</th><th align="left">Orsak</th></tr>
<tr><td>1 · GPIO{cfg['gpio_pin']}</td><td>Blockera kompressor (elpris)</td><td><b>{cell(ch1_state)}</b></td><td>{cell(ch1_reason)}</td></tr>
<tr><td>2 · GPIO{cfg['gpio_pin_ch2']}</td><td>Extern justering, höjer kurvan {steps:+g} steg</td><td><b>{cell(c.get('ch2_state', '–'))}</b></td><td>{cell(c.get('ch2_reason'))}</td></tr>
<tr><td>3 · GPIO{cfg['gpio_pin_ch3']}</td><td>Extern blockering av värme</td><td><b>{cell(c.get('ch3_state', '–'))}</b></td><td>{cell(c.get('ch3_reason'))}</td></tr>
<tr><td>4 · GPIO{cfg.get('gpio_pin_ch4', 23)}</td><td>CH4</td><td><b>{cell(ch4_state)}</b></td><td>{cell(ch4_reason)}</td></tr>
<tr><td>Kanal 3 blockerad idag</td><td colspan="3">{cell(c.get('ch3_today_min'))} min (senaste 24 h: {cell(c.get('ch3_24h_min'))} min, max {cfg['heatblock_ch3_max_minutes_per_24h']:g} min)</td></tr>
<tr><td>Kanal 3 nästa tillåtna blockering</td><td colspan="3">{cell(c.get('ch3_next_allowed'))}</td></tr>
</table>

<p style="font-size:12px">{"Torrkörning: reläerna styrs inte, tabellen visar vad de skulle göra." if dry else "Live: läget är det som reläerna styrs till."} Kanal 2 och 3 är aldrig till samtidigt, och kanal 3 är aldrig till samtidigt som kanal 1.{" I manuellt läge visar Läge reläernas verkliga läge; Orsak visar vad automatiken skulle göra." if manual else ""}</p>"""



# ---------- SoC-temperatur (Pi) ----------
SOC_TEMP_PATH = Path("/sys/class/thermal/thermal_zone0/temp")
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
SOC_MAX_FILE = Path(__file__).with_name("soc_temp_max.json")
SOC_CSV_FILE = Path(__file__).with_name("soc_temp.csv")
SOC_SAMPLE_SECONDS = 30
SOC_CSV_SECONDS = 60
SOC: dict = {"temp": None, "max": None, "max_time": None, "throttled": None, "boot_id": None, "sampled": None}
SOC_LOCK = threading.Lock()


def read_soc_temp() -> float | None:
    try:
        return int(SOC_TEMP_PATH.read_text().strip()) / 1000.0
    except Exception:
        return None


def read_boot_id() -> str:
    try:
        return BOOT_ID_PATH.read_text().strip()
    except Exception:
        return "unknown"


def read_throttled() -> str | None:
    try:
        import subprocess
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5).stdout.strip()
        return out.split("=", 1)[1] if "=" in out else (out or None)
    except Exception:
        return None


def throttled_text(v: str | None) -> str:
    if not v:
        return "okänd"
    try:
        n = int(v, 16)
    except ValueError:
        return v
    if n == 0:
        return f"{v} (ingen strypning eller underspänning)"
    bits = []
    names = {0: "underspänning nu", 1: "ARM-frekvens begränsad nu", 2: "strypning nu", 3: "temperaturgräns nådd nu",
             16: "underspänning har förekommit", 17: "ARM-frekvens har begränsats", 18: "strypning har förekommit",
             19: "temperaturgräns har nåtts"}
    for b, name in names.items():
        if n & (1 << b):
            bits.append(name)
    return f"{v} ({', '.join(bits)})"


def soc_sample(write_csv: bool) -> None:
    t = read_soc_temp()
    now = datetime.now(TZ)
    boot = read_boot_id()
    thr = read_throttled()
    with SOC_LOCK:
        if SOC.get("boot_id") != boot:
            SOC.update(boot_id=boot, max=None, max_time=None)
            try:
                saved = json.loads(SOC_MAX_FILE.read_text())
                if saved.get("boot_id") == boot:
                    SOC["max"] = saved.get("max")
                    SOC["max_time"] = saved.get("max_time")
            except Exception:
                pass
        SOC["temp"] = t
        SOC["throttled"] = thr
        SOC["sampled"] = now.isoformat(timespec="seconds")
        if t is not None and (SOC["max"] is None or t > float(SOC["max"])):
            SOC["max"] = round(t, 1)
            SOC["max_time"] = now.isoformat(timespec="seconds")
            try:
                SOC_MAX_FILE.write_text(json.dumps({"boot_id": boot, "max": SOC["max"], "max_time": SOC["max_time"]}))
            except Exception as exc:
                log.warning("Kunde inte spara max temperatur: %s", exc)
    if write_csv:
        try:
            rotate_soc_csv(now)
            new = not SOC_CSV_FILE.exists()
            with SOC_CSV_FILE.open("a", encoding="utf-8") as f:
                if new:
                    f.write("tid,soc_temp_c,throttled\n")
                f.write(f"{now.isoformat(timespec='seconds')},{'' if t is None else f'{t:.1f}'},{thr or ''}\n")
        except Exception as exc:
            log.warning("Kunde inte skriva temperaturlogg: %s", exc)


def rotate_soc_csv(now: datetime) -> None:
    """Byter namn på soc_temp.csv till soc_temp_ÅÅÅÅ-MM.csv när månaden har bytts. Ingen data raderas."""
    try:
        if not SOC_CSV_FILE.exists():
            return
        with SOC_CSV_FILE.open(encoding="utf-8") as f:
            f.readline()
            first = f.readline().strip()
        if not first:
            return
        t0 = datetime.fromisoformat(first.split(",", 1)[0])
        if (t0.year, t0.month) == (now.year, now.month):
            return
        target = SOC_CSV_FILE.with_name(f"soc_temp_{t0:%Y-%m}.csv")
        if target.exists():
            # Lägg till i befintlig månadsfil (utan rubrikrad).
            lines = SOC_CSV_FILE.read_text(encoding="utf-8").splitlines(keepends=True)[1:]
            with target.open("a", encoding="utf-8") as f:
                f.writelines(lines)
            SOC_CSV_FILE.unlink()
        else:
            os.replace(SOC_CSV_FILE, target)
        log.info("Temperaturloggen roterad till %s", target.name)
    except Exception as exc:
        log.warning("Kunde inte rotera temperaturloggen: %s", exc)


def start_soc_monitor() -> None:
    def loop():
        i = 0
        every = max(1, SOC_CSV_SECONDS // SOC_SAMPLE_SECONDS)
        while True:
            try:
                soc_sample(write_csv=(i % every == 0))
            except Exception as exc:
                log.warning("Temperaturmätning misslyckades: %s", exc)
            i += 1
            time.sleep(SOC_SAMPLE_SECONDS)
    threading.Thread(target=loop, daemon=True).start()
    log.info("SoC-temperatur övervakas var %d s, logg %s", SOC_SAMPLE_SECONDS, SOC_CSV_FILE)


def render_soc() -> str:
    with SOC_LOCK:
        d = dict(SOC)
    if d.get("temp") is None and d.get("sampled") is None:
        soc_sample(write_csv=False)
        with SOC_LOCK:
            d = dict(SOC)
    f = lambda v: "–" if v is None else f"{float(v):.1f} °C"
    mt = d.get("max_time")
    try:
        mt = datetime.fromisoformat(mt).strftime("%Y-%m-%d %H:%M:%S") if mt else "–"
    except Exception:
        pass
    return f"""<h3>Raspberry Pi – SoC-temperatur</h3>
<table>
<tr><td>SoC-temperatur nu</td><td><b>{f(d.get('temp'))}</b></td></tr>
<tr><td>Högsta sedan senaste omstart</td><td><b>{f(d.get('max'))}</b> ({html.escape(str(mt))})</td></tr>
<tr><td>Strypning (vcgencmd get_throttled)</td><td>{html.escape(throttled_text(d.get('throttled')))}</td></tr>
</table>
<p style="font-size:12px">Mäts var {SOC_SAMPLE_SECONDS} s. Maxvärdet gäller sedan Pi:n startades om och sparas över omstarter av tjänsten. Logg: soc_temp.csv.</p>"""


def render_controls(cfg: dict, st: dict) -> str:
    manual = is_manual(st)
    out = relay_outputs(st)
    mode_txt = "MANUELL REGLERING" if manual else "AUTOMATISK REGLERING"
    mode_col = "#f0ad4e" if manual else "#0275d8"
    dis = "" if manual else " disabled"
    btns = []
    for ch in (1, 2, 3, 4):
        on = out[ch]
        label = f"CH{ch}: {'till' if on else 'av'} – slå {'av' if on else 'till'}"
        style = "background:#5cb85c;color:#fff" if on else "background:#eee"
        btns.append(f'<form method="post" action="/relay" style="display:inline-block;margin:4px">'
                    f'<input type="hidden" name="ch" value="{ch}">'
                    f'<button type="submit"{dis} style="font-size:1.1em;padding:10px 16px;border-radius:8px;{style}">{html.escape(label)}</button></form>')
    toggle = "Byt till automatisk reglering" if manual else "Byt till manuell reglering"
    msg = st.get("manual_message")
    msg_html = f'<p><b>{html.escape(str(msg))}</b></p>' if msg else ""
    return f"""<h3>Styrning</h3>
<div style="display:inline-block;padding:8px 14px;border-radius:8px;color:#fff;font-size:1.2em;background:{mode_col}"><b>{mode_txt}</b></div>
<form method="post" action="/mode" style="display:inline-block;margin:4px 12px">
<input type="hidden" name="mode" value="{'auto' if manual else 'manual'}">
<button type="submit" style="font-size:1.1em;padding:10px 16px;border-radius:8px">{toggle}</button></form>
<div>{''.join(btns)}</div>
{msg_html}
<p style="font-size:12px">Reläknapparna fungerar bara i manuellt läge. CH2 och CH3 är antingen/eller: slås den ena till släpps den andra först.
CH3 kan inte slås till medan CH1 är till; slås CH1 till medan CH3 är till släpps CH3. CH4 styrs bara manuellt och är av i automatiskt läge.
När man går tillbaka till automatisk reglering tar styrningen över direkt.</p>"""


def render_page(cfg: dict, state_path: Path) -> str:
    now = datetime.now(TZ)
    with CTRL_LOCK:
        st = load_state(state_path)
    dh = dh_price(cfg, now); be = breakeven_spot(cfg, dh)
    rows = []
    for d in (now, now + timedelta(days=1)):
        try:
            rows += [(datetime.fromisoformat(e["time_start"]), float(e["SEK_per_kWh"])) for e in fetch_prices(cfg, d)]
        except Exception:
            pass
    cur = next((p for t, p in rows if t <= now < t + timedelta(minutes=15)), st.get("last_spot"))
    hp = el_total(cfg, cur) / cfg["cop"] if cur is not None else None
    block = bool(st.get("block_compressor"))
    # SVG-diagram
    svg = ""
    if rows:
        W, H = 960, 220
        vals = [p for _, p in rows] + [be, 0]
        lo, hi = min(vals), max(vals) or 1
        sy = lambda v: H - 20 - (v - lo) / ((hi - lo) or 1) * (H - 40)
        bw = W / len(rows)
        bars = "".join(f'<rect x="{i*bw:.1f}" y="{min(sy(p), sy(0)):.1f}" width="{max(bw-1,1):.1f}" height="{abs(sy(p)-sy(0)):.1f}" fill="{"#d9534f" if p > be else "#5cb85c"}"{" stroke=\"#000\"" if t <= now < t + timedelta(minutes=15) else ""}/>' for i, (t, p) in enumerate(rows))
        ticks = "".join(f'<text x="{i*bw:.0f}" y="{H-4}" font-size="11">{t:%d/%m %H}</text>' for i, (t, p) in enumerate(rows) if t.minute == 0 and t.hour % 6 == 0)
        svg = (f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;background:#fafafa">{bars}'
               f'<line x1="0" x2="{W}" y1="{sy(be):.1f}" y2="{sy(be):.1f}" stroke="#0275d8" stroke-dasharray="6 4" stroke-width="2"/>'
               f'<text x="4" y="{sy(be)-4:.1f}" font-size="12" fill="#0275d8">brytpunkt {be:.2f} kr</text>{ticks}</svg>')
    f = lambda v: "–" if v is None else f"{v:.3f}"
    logs = html.escape("\n".join(reversed(LOGBUF)))
    return f"""<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60"><title>NIBE F370 elprisstyrning</title>
<style>body{{font-family:system-ui,sans-serif;margin:12px;max-width:1000px}}.box{{padding:14px;border-radius:10px;color:#fff;font-size:1.4em;background:{'#d9534f' if block else '#5cb85c'}}}
table{{border-collapse:collapse}}td{{padding:4px 10px;border-bottom:1px solid #ddd}}pre{{background:#f4f4f4;padding:8px;font-size:12px;overflow-x:auto}}</style></head><body>
<h2>NIBE F370 – elprisstyrning</h2>
<div class="box">{'FJÄRRVÄRME (kompressor blockerad)' if block else 'VÄRMEPUMP (normal drift)'}{' – TESTLÄGE (dry-run, reläet styrs inte)' if cfg['dry_run'] else ''}</div>
<table>
<tr><td>Spotpris nu ({cfg['price_zone']}, 15 min)</td><td><b>{f(cur)}</b> kr/kWh exkl. moms</td></tr>
<tr><td>Värmekostnad värmepump (COP {cfg['cop']})</td><td><b>{f(hp)}</b> kr/kWh värme</td></tr>
<tr><td>Fjärrvärme denna månad ({cfg['district_heating_tariff'].replace('_',' ')})</td><td><b>{dh:.3f}</b> kr/kWh</td></tr>
<tr><td>Brytpunkt spotpris</td><td><b>{be:.3f}</b> kr/kWh exkl. moms</td></tr>
<tr><td>Senaste omslag</td><td>{html.escape(str(st.get('last_switch') or '–'))}</td></tr>
<tr><td>Senaste kontroll</td><td>{html.escape(str(st.get('last_check') or '–'))}</td></tr>
</table>
<h3>Spotpris idag/imorgon</h3>{svg or '<p>Inga priser</p>'}
<p style="font-size:12px">Grönt = värmepump billigast, rött = fjärrvärme billigast. Morgondagens priser publiceras ca 13:00.</p>
{render_controls(cfg, st)}
{render_weather(cfg)}
{render_channels(cfg, st)}
{render_soc()}
<h3>Logg</h3><pre>{logs}</pre><p style="font-size:12px">Uppdateras varje minut · {now:%Y-%m-%d %H:%M}</p></body></html>"""


class LimitedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer med tak på antal samtidiga anslutningar och timeout per anslutning."""
    daemon_threads = True

    def __init__(self, addr, handler, max_connections: int = 8):
        self._slots = threading.BoundedSemaphore(max_connections)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


CTRL: dict | None = None   # {"relay": Relay} sätts av main innan webben startas


def start_web(cfg: dict, state_path: Path) -> None:
    class H(BaseHTTPRequestHandler):
        timeout = 15  # långsamma/hängande klienter släpps efter 15 s

        def do_GET(self):
            try:
                body = render_page(cfg, state_path).encode()
                code = 200
            except Exception as exc:
                body = f"Fel: {html.escape(str(exc))}".encode(); code = 500
            self.send_response(code); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def _send(self, code, body: bytes, ctype="text/html; charset=utf-8", extra=None):
            self.send_response(code); self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers(); self.wfile.write(body)

        def do_POST(self):
            from urllib.parse import parse_qs, urlsplit
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 4096:
                self._send(413, b"For stor begaran"); return
            # Enkel CSRF-kontroll: om webblasaren skickar Origin maste den vara samma vard som sidan.
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
                log.warning("POST nekad: Origin %s matchar inte Host %s", origin, self.headers.get("Host"))
                self._send(403, b"Nekad"); return
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            path = urlsplit(self.path).path
            client = self.client_address[0]
            try:
                if CTRL is None or CTRL.get("relay") is None:
                    self._send(503, b"Styrningen ar inte redo"); return
                relay = CTRL["relay"]
                if path == "/relay":
                    try:
                        ch = int((form.get("ch") or [""])[0])
                    except ValueError:
                        ch = 0
                    if ch not in (1, 2, 3, 4):
                        self._send(400, b"Okand kanal"); return
                    log.info("Webbknapp: CH%d fran %s", ch, client)
                    manual_toggle(cfg, relay, state_path, ch)
                elif path == "/mode":
                    want = (form.get("mode") or [""])[0]
                    if want not in ("auto", "manual"):
                        self._send(400, b"Okant lage"); return
                    log.info("Webbknapp: lage %s fran %s", want, client)
                    set_mode(cfg, relay, state_path, want == "manual")
                else:
                    self._send(404, b"Finns inte"); return
            except Exception as exc:
                log.exception("Fel vid webbåtgärd: %s", exc)
                self._send(500, f"Fel: {html.escape(str(exc))}".encode()); return
            self._send(303, b"", extra={"Location": "/"})

        def log_message(self, *a):
            pass
    bind = str(cfg.get("web_bind", "0.0.0.0"))
    srv = LimitedThreadingHTTPServer((bind, int(cfg["web_port"])), H, int(cfg.get("web_max_connections", 8)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("Webbsida på %s port %d (max %d samtidiga anslutningar)", bind, cfg["web_port"],
             int(cfg.get("web_max_connections", 8)))


def sd_notify(msg: str) -> bool:
    """Skickar ett meddelande till systemd (NOTIFY_SOCKET), t.ex. READY=1 eller WATCHDOG=1. Utan nytt beroende."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(addr)
            sock.sendall(msg.encode())
        return True
    except OSError as exc:
        log.warning("sd_notify(%s) misslyckades: %s", msg, exc)
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    ap.add_argument("--daemon", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="tvinga dry-run oavsett config")
    ap.add_argument("--test-price", type=float)
    ap.add_argument("--test-forecast-delta", type=float,
                    help="simulera temperaturändring om weather_lead_hours, t.ex. -6 (kallare) eller +6 (varmare)")
    ap.add_argument("--test-outdoor", type=float, help="simulera aktuell utetemperatur (°C)")
    ap.add_argument("--show-thresholds", action="store_true")
    a = ap.parse_args()
    try:
        cfg = load_config(a.config)
    except Exception as exc:
        log.error("Kan inte läsa config %s: %s", a.config, exc)
        return 2
    if a.dry_run:
        cfg["dry_run"] = True
    if a.show_thresholds:
        for m in range(1, 13):
            dh = float(cfg["district_heating_prices"][cfg["district_heating_tariff"]][str(m)])
            print(f"mån {m:2d}: fjärrvärme {dh:.3f} kr/kWh -> brytpunkt spot {breakeven_spot(cfg, dh):.3f} kr/kWh exkl. moms")
        return 0
    sp = Path(cfg["state_file"]).expanduser()
    relay = Relay(cfg, False)  # alla reläer av vid start
    global CTRL
    CTRL = {"relay": relay}
    log.info("Startar (dry_run=%s, zon %s, COP %.2f, tariff %s)", cfg["dry_run"], cfg["price_zone"], cfg["cop"], cfg["district_heating_tariff"])
    if not a.daemon:
        try:
            step(cfg, relay, sp, a.test_price, a.test_forecast_delta, a.test_outdoor)
        finally:
            relay.close()
        return 0
    # Vid start av tjänsten: kanal 2 och 3 börjar av, och en öppen blockering från förra körningen avslutas.
    st0 = load_state(sp)
    now0 = datetime.now(TZ)
    if st0.get("ch3_on"):
        for iv in st0.get("ch3_intervals") or []:
            if iv.get("end") is None:
                iv["end"] = now0.isoformat(timespec="seconds")
    st0["ch2_on"] = False
    st0["ch3_on"] = False
    st0["ch3_started"] = None
    st0.pop("manual_message", None)
    save_state(sp, st0)
    restore_after_start(cfg, relay, sp)
    start_soc_monitor()
    if int(cfg.get("web_port", 0)):
        start_web(cfg, sp)
    purge_price_cache(cfg)
    sd_notify("READY=1")
    run = [True]
    def stop(*_):
        run[0] = False
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    try:
        while run[0]:
            try:
                with CTRL_LOCK:
                    step(cfg, relay, sp)
            except Exception as exc:
                log.exception("Fel i styrsteget (%s) – fail-safe: alla reläer av", exc)
                with CTRL_LOCK:
                    relay.all_off()
            purge_price_cache(cfg)
            sd_notify("WATCHDOG=1")
            WAKE.clear()
            for i in range(int(cfg["interval_seconds"])):
                if not run[0]:
                    break
                if i and i % 60 == 0:
                    sd_notify("WATCHDOG=1")
                if WAKE.wait(1):
                    break
    finally:
        log.info("Avslutar – alla reläer av (normal drift)")
        relay.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
