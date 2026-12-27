from pathlib import Path

import importlib.util, json, os, sys, time, logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
spec = importlib.util.spec_from_file_location("n", str(Path(__file__).resolve().parent.parent / "nibe_price_control.py"))
n = importlib.util.module_from_spec(spec); spec.loader.exec_module(n)
TZ = ZoneInfo("Europe/Stockholm")
UTC = timezone.utc
cfg = json.loads(json.dumps(n.DEFAULTS))
cfg["dry_run"] = True
fails = 0
def check(name, cond, info=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, info)
    if not cond: fails += 1

def run(st, t, delta, outdoor=0.0, c=cfg, ch1_on=False):
    w = None if delta is None else {"delta": delta, "now": outdoor}
    return n.update_curve_channels(c, st, t, w, ch1_on=ch1_on)

t0 = datetime(2026, 12, 27, 8, 0, tzinfo=TZ)

# colder -> ch2
st = {}
i = run(st, t0, -6)
check("kallare -6: kanal 2 till", i["ch2_on"] and not i["ch3_on"], i["ch2_reason"])
check("torrkörningstext", i["ch2_state"] == "skulle slå till i torrkörning", i["ch2_state"])

# hysteresis: -3.5 stays on
i = run(st, t0 + timedelta(minutes=90), -3.5)
check("hysteres -3.5: kanal 2 kvar", i["ch2_on"], i["ch2_reason"])
# release above -3 after min on
i = run(st, t0 + timedelta(minutes=120), -2.0)
check("släpp -2: kanal 2 av", not i["ch2_on"], i["ch2_reason"])

# min off
i = run(st, t0 + timedelta(minutes=130), -6)
check("min av-tid: kanal 2 väntar", not i["ch2_on"], i["ch2_reason"])
i = run(st, t0 + timedelta(minutes=190), -6)
check("efter min av-tid: kanal 2 till", i["ch2_on"], i["ch2_reason"])

# min on hold
st = {}
run(st, t0, -6)
i = run(st, t0 + timedelta(minutes=20), 0)
check("min till-tid: kanal 2 hålls", i["ch2_on"], i["ch2_reason"])

# warmer -> ch3
st = {}
i = run(st, t0, 6, outdoor=1)
check("varmare +6: kanal 3 till", i["ch3_on"] and not i["ch2_on"], i["ch3_reason"])
i = run(st, t0 + timedelta(minutes=30), 6, outdoor=1)
check("efter 30 min: kanal 3 kvar", i["ch3_on"], i["ch3_reason"])
i = run(st, t0 + timedelta(minutes=45), 6, outdoor=1)
check("efter 45 min: kanal 3 av (max)", not i["ch3_on"], i["ch3_reason"])
check("nästa tillåtna satt", "10:45" in i["ch3_next_allowed"] or "12:45" not in i["ch3_next_allowed"], i["ch3_next_allowed"])
print("   next:", i["ch3_next_allowed"], "idag", i["ch3_today_min"])

# gap 2h
i = run(st, t0 + timedelta(minutes=60), 6, outdoor=1)
check("inom 2 h paus: kanal 3 av", not i["ch3_on"], i["ch3_reason"])
i = run(st, t0 + timedelta(minutes=45 + 120), 6, outdoor=1)
check("efter 2 h paus: kanal 3 till igen", i["ch3_on"], i["ch3_reason"])
# second block 45 min
i = run(st, t0 + timedelta(minutes=45 + 120 + 45), 6, outdoor=1)
check("andra blocket slut efter 45", not i["ch3_on"], i["ch3_reason"])
print("   idag", i["ch3_today_min"], "24h", i["ch3_24h_min"])
# third would exceed 120 min / 24h? two blocks = 90, third allowed until budget
i = run(st, t0 + timedelta(minutes=45 + 120 + 45 + 120), 6, outdoor=1)
check("tredje blocket till (90 < 120)", i["ch3_on"], i["ch3_reason"])
i = run(st, t0 + timedelta(minutes=45 + 120 + 45 + 120 + 30), 6, outdoor=1)
check("budget 120 min stoppar tredje blocket", not i["ch3_on"], i["ch3_reason"])
print("   idag", i["ch3_today_min"], "24h", i["ch3_24h_min"], "nästa", i["ch3_next_allowed"])

# cold outdoor
st = {}
i = run(st, t0, 6, outdoor=-8)
check("ute -8: ingen blockering", not i["ch3_on"], i["ch3_reason"])

# ch2 active blocks ch3: force both? can't from delta. Simulate ch2 on then warmer while held by min on
st = {}
run(st, t0, -6)
i = run(st, t0 + timedelta(minutes=10), 6, outdoor=1)
check("kanal 2 hålls, kanal 3 spärrad", i["ch2_on"] and not i["ch3_on"], i["ch3_reason"])

# missing forecast
st = {"ch2_on": True, "ch3_on": True, "ch3_intervals": [{"start": t0.isoformat(), "end": None}]}
i = run(st, t0 + timedelta(minutes=5), None)
check("prognos saknas: båda av", not i["ch2_on"] and not i["ch3_on"], i["ch2_reason"] + " | " + i["ch3_reason"])

# neutral
st = {}
i = run(st, t0, 1)
check("neutral: båda av", not i["ch2_on"] and not i["ch3_on"])

# disabled
c2 = dict(cfg); c2["curve_ch2_enabled"] = False
st = {}
i = run(st, t0, -6, c=c2)
check("kanal 2 avstängd", not i["ch2_on"] and i["ch2_state"] == "avstängd", i["ch2_state"])

# early end when forecast stops wanting
st = {}
run(st, t0, 6, 1)
i = run(st, t0 + timedelta(minutes=15), 1, 1)
check("prognos ej längre varmare: kanal 3 av tidigt", not i["ch3_on"], i["ch3_reason"])

# ================= nya tester (kodgranskning) =================
import tempfile, shutil, io
TMP = Path(tempfile.mkdtemp(prefix="nibe-test-"))

class FakeRelay:
    def __init__(self):
        self.level = {1: False, 2: False, 3: False}
    def set(self, block):
        self.level[1] = bool(block)
    def set_channel(self, ch, on, reason=""):
        self.level[ch] = bool(on)
    def all_off(self):
        self.level = {1: False, 2: False, 3: False, 4: False}
    def apply(self, want, reasons=None):
        for ch, v in want.items():
            if ch == 1:
                self.set(v)
            else:
                self.set_channel(ch, v)
        self.level.setdefault(4, False)

def mkcfg(name):
    c = json.loads(json.dumps(cfg))
    d = TMP / name; d.mkdir()
    c["state_file"] = str(d / "state.json")
    c["cache_dir"] = str(d / "cache")
    c["web_port"] = 0
    return c, d

# ---- kanal 1 och kanal 3 aldrig samtidigt
st = {}
i = run(st, t0, 6, outdoor=1, ch1_on=True)
check("kanal 1 till: kanal 3 slår inte till", not i["ch3_on"], i["ch3_reason"])
st = {}
run(st, t0, 6, outdoor=1)
i = run(st, t0 + timedelta(minutes=10), 6, outdoor=1, ch1_on=True)
check("kanal 1 slår till: kanal 3 släpps", not i["ch3_on"] and "kanal 1" in i["ch3_reason"], i["ch3_reason"])
check("släppt blockering bokförd", st["ch3_intervals"][0]["end"] is not None, st["ch3_intervals"])

# ---- step(): kanal 1 via pris, kanal 3 via prognos
c, d = mkcfg("step")
real_weather = n.weather_summary
fc = {"delta": 6.0, "outdoor": 1.0}
n.weather_summary = lambda cfg_, td=None, to=None: {"now": fc["outdoor"], "lead": 6, "t_lead": fc["outdoor"] + fc["delta"],
                                                     "delta": fc["delta"], "step": 0, "avg6": None, "avg12": None,
                                                     "avg24": None, "series": []}
sp = Path(c["state_file"]); r = FakeRelay()
n.step(c, r, sp, test_spot=0.0)
check("step: lågt pris, varmare -> kanal 3 till, kanal 1 av", r.level[3] and not r.level[1], r.level)
n.step(c, r, sp, test_spot=5.0)
st = json.loads(sp.read_text())
check("step: högt pris -> kanal 1 till och kanal 3 släppt", r.level[1] and not r.level[3], (r.level, st.get("ch3_reason")))
check("step: state sparad atomärt, ingen tmp kvar", not list(d.glob(".state.json*tmp")) and sp.exists())

# ---- kanal 1 hysteres och hålltid
c, d = mkcfg("hyst")
sp = Path(c["state_file"]); r = FakeRelay()
fc["delta"] = 0.0
dh = n.dh_price(c, datetime.now(TZ))
be = n.breakeven_spot(c, dh)
h = c["hysteresis_kr_kwh"]
k = c["cop"] / (1 + c["vat_rate"])  # spot-skillnad per kr/kWh värme
n.step(c, r, sp, test_spot=be + k * h / 2)
check("kanal 1: inom hysteres över brytpunkt -> förblir av", not r.level[1], be)
n.step(c, r, sp, test_spot=be + k * (h + 0.01))
check("kanal 1: över brytpunkt + hysteres -> till", r.level[1])
st = json.loads(sp.read_text())
check("kanal 1: last_switch har tidszon", datetime.fromisoformat(st["last_switch"]).tzinfo is not None, st["last_switch"])
n.step(c, r, sp, test_spot=be - k * h / 2)
check("kanal 1: inom hysteres under brytpunkt -> kvar till", r.level[1])
n.step(c, r, sp, test_spot=be - k * (h + 0.01))
check("kanal 1: under men hålltid ej passerad -> kvar till", r.level[1])
st = json.loads(sp.read_text()); st["last_switch"] = (datetime.now(TZ) - timedelta(minutes=60)).isoformat(); sp.write_text(json.dumps(st))
n.step(c, r, sp, test_spot=be - k * (h + 0.01))
check("kanal 1: under och hålltid passerad -> av", not r.level[1])

# ---- last_switch utan tidszon
c, d = mkcfg("notz")
sp = Path(c["state_file"]); r = FakeRelay()
sp.write_text(json.dumps({"block_compressor": False, "last_switch": (datetime.now() - timedelta(minutes=5)).replace(tzinfo=None).isoformat()}))
try:
    n.step(c, r, sp, test_spot=5.0)
    ok = not r.level[1]
    err = ""
except Exception as exc:
    ok, err = False, repr(exc)
check("last_switch utan tidszon: inget TypeError, hålltid gäller", ok, err)
check("_parse lägger på tidszon", n._parse("2026-12-27T10:00:00").tzinfo is not None)

# ---- prisfel -> kanal 1 av (fail-safe)
c, d = mkcfg("priceerr")
sp = Path(c["state_file"]); r = FakeRelay()
sp.write_text(json.dumps({"block_compressor": True, "last_switch": datetime.now(TZ).isoformat()}))
real_cs = n.current_spot
def boom(*a, **k):
    raise OSError("nätet nere")
n.current_spot = boom
n.step(c, r, sp)
st = json.loads(sp.read_text())
check("prisfel: kanal 1 av", not r.level[1] and st["block_compressor"] is False)
n.current_spot = real_cs

# ---- trasig state.json
c, d = mkcfg("broken")
sp = Path(c["state_file"])
sp.write_text('{"block_compressor": tru')
recs = []
class LH(logging.Handler):
    def emit(self, rec): recs.append(rec.getMessage())
lh = LH(); n.log.addHandler(lh)
st = n.load_state(sp)
n.log.removeHandler(lh)
check("trasig state: standardläge", st == {"block_compressor": False, "last_switch": None}, st)
check("trasig state: varning loggad", any("Kunde inte läsa" in m for m in recs), recs)
check("trasig state: sparad som .corrupt", (d / "state.json.corrupt").exists() and not sp.exists())
sp.write_text("[1, 2]")
check("state som lista: standardläge", n.load_state(sp) == {"block_compressor": False, "last_switch": None})
n.save_state(sp, {"a": 1})
check("save_state atomärt", json.loads(sp.read_text()) == {"a": 1} and not list(d.glob(".state*tmp")))

# ---- gammal vädercache
c, d = mkcfg("weather")
cache = Path(c["cache_dir"]); cache.mkdir()
src = Path(__file__).resolve().parent / "fixtures" / "smhi.json"
def write_cache(age_h, ref_age_h=None):
    data = json.loads(src.read_text())
    base = datetime.now(UTC)
    shift = timedelta(hours=0)
    # flytta seriens tider så att "nu" finns i serien
    first = datetime.fromisoformat(data["timeSeries"][0]["time"].replace("Z", "+00:00"))
    shift = base - first - timedelta(hours=1)
    for e in data["timeSeries"]:
        t = datetime.fromisoformat(e["time"].replace("Z", "+00:00")) + shift
        e["time"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    ra = age_h if ref_age_h is None else ref_age_h
    data["referenceTime"] = (base - timedelta(hours=ra)).strftime("%Y-%m-%dT%H:%M:%SZ")
    f = cache / "smhi.json"; f.write_text(json.dumps(data))
    ts = time.time() - age_h * 3600
    os.utime(f, (ts, ts))
real_urlopen = n.urllib.request.urlopen
def no_net(*a, **k):
    raise OSError("SMHI nere")
n.urllib.request.urlopen = no_net
n.weather_summary = real_weather
write_cache(5 * 24)
check("5 dagar gammal cache + SMHI nere: prognos saknas", n.fetch_weather(c) == [] and n.weather_summary(c) is None)
write_cache(2)
check("2 h gammal cache + SMHI nere: cachen används", len(n.fetch_weather(c)) > 0 and n.weather_summary(c) is not None)
write_cache(0.1, ref_age_h=30)
check("nyskriven fil men gammalt innehåll (referenceTime 30 h) + SMHI nere: saknas", n.fetch_weather(c) == [])
# gammal cache -> kanal 2/3 släpps via step
c2_, d2 = c, d
write_cache(5 * 24)
sp = Path(c["state_file"]); r = FakeRelay()
sp.write_text(json.dumps({"ch2_on": True, "ch2_changed": (datetime.now(TZ) - timedelta(hours=3)).isoformat()}))
n.step(c, r, sp, test_spot=0.0)
st = json.loads(sp.read_text())
check("gammal cache: kanal 2 släpps", not r.level[2] and st["ch2_on"] is False, st.get("ch2_reason"))
n.urllib.request.urlopen = real_urlopen

# ---- DST: jämförelse i UTC
real_fw = n.fetch_weather
real_dt = n.datetime
class FakeDT(datetime):
    fixed = None
    @classmethod
    def now(cls, tz=None):
        return cls.fixed.astimezone(tz) if tz else cls.fixed
# 2026-10-25: 03:00 CEST -> 02:00 CET. Nu = 02:30 CET (fold=1, efter omställningen).
now_dst = datetime(2026, 10, 25, 2, 30, tzinfo=TZ, fold=1)
FakeDT.fixed = now_dst
n.datetime = FakeDT
# punkt 02:15 CEST (fold=0) ligger 75 min före nu -> ska inte räknas som "nu"
p_before = datetime(2026, 10, 25, 2, 15, tzinfo=TZ, fold=0)
p_now = datetime(2026, 10, 25, 2, 30, tzinfo=TZ, fold=1)
series = [(p_before, 10.0), (p_now, 5.0)] + [(p_now + timedelta(hours=k), 5.0 - k) for k in range(1, 12)]
n.fetch_weather = lambda c_: series
w = n.weather_summary(cfg)
check("DST: 'nu' är punkten efter omställningen (5 °C), inte 75 min tidigare", w is not None and w["now"] == 5.0, w and w["now"])
n.fetch_weather = real_fw
n.datetime = real_dt

# ---- config-validering
def invalid(mod):
    c = json.loads(json.dumps(cfg)); c.update(mod)
    try:
        n.validate_config(c); return False
    except ValueError:
        return True
check("config: standard är giltig", not invalid({}))
check("config: cop 0 ogiltig", invalid({"cop": 0}))
check("config: cop negativ ogiltig", invalid({"cop": -1}))
check("config: dry_run som text ogiltig", invalid({"dry_run": "false"}))
check("config: samma GPIO på två kanaler ogiltig", invalid({"gpio_pin_ch2": 17}))
check("config: web_port 70000 ogiltig", invalid({"web_port": 70000}))
check("config: okänd tariff ogiltig", invalid({"district_heating_tariff": "x"}))

# ---- priscache rensas
c, d = mkcfg("purge")
cache = Path(c["cache_dir"]); cache.mkdir()
old = cache / "2026-12-20_SE3.json"; old.write_text("[]")
new = cache / "2026-12-27_SE3.json"; new.write_text("[]")
sm = cache / "smhi.json"; sm.write_text("{}")
ts = time.time() - 5 * 86400
os.utime(old, (ts, ts)); os.utime(sm, (ts, ts))
n.purge_price_cache(c)
check("priscache: gammal prisfil rensad, ny kvar, smhi.json kvar", not old.exists() and new.exists() and sm.exists())

# ---- rotation av soc_temp.csv
real_csv = n.SOC_CSV_FILE
n.SOC_CSV_FILE = TMP / "soc_temp.csv"
n.SOC_CSV_FILE.write_text("tid,soc_temp_c,throttled\n2026-11-30T23:59:00+01:00,41.0,0x0\n")
n.rotate_soc_csv(datetime(2026, 12, 1, 0, 1, tzinfo=TZ))
check("csv-rotation: novemberfil skapad", (TMP / "soc_temp_2026-11.csv").exists() and not n.SOC_CSV_FILE.exists())
n.SOC_CSV_FILE.write_text("tid,soc_temp_c,throttled\n2026-12-02T10:00:00+01:00,41.0,0x0\n")
n.rotate_soc_csv(datetime(2026, 12, 3, 0, 1, tzinfo=TZ))
check("csv-rotation: samma månad roteras inte", n.SOC_CSV_FILE.exists())
n.SOC_CSV_FILE = real_csv

# ---- html-escape
c, d = mkcfg("html")
sp = Path(c["state_file"])
sp.write_text(json.dumps({"last_switch": "<script>x</script>", "last_check": "<b>y</b>"}))
page = n.render_page(c, sp)
check("html.escape på last_switch/last_check", "<script>x" not in page and "&lt;script&gt;x" in page and "<b>y</b>" not in page)

# ---- web: bind-adress och anslutningstak
import socket, threading, http.client
def get(port):
    c_ = http.client.HTTPConnection("127.0.0.1", port, timeout=10); c_.request("GET", "/"); rr = c_.getresponse(); rr.read(); c_.close(); return rr.status
c, d = mkcfg("web")
s0 = socket.socket(); s0.bind(("127.0.0.1", 0)); port = s0.getsockname()[1]; s0.close()
c["web_port"] = port; c["web_bind"] = "127.0.0.1"; c["web_max_connections"] = 2
n.urllib.request.urlopen = no_net
n.start_web(c, Path(c["state_file"]))
time.sleep(0.3)
code = get(port)
check("webb: svarar 200 på web_bind", code == 200, code)
held = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]
time.sleep(0.3)
try:
    resp = socket.create_connection(("127.0.0.1", port)); resp.settimeout(5)
    data = resp.recv(100); resp.close()
except OSError as exc:
    data = b""
check("webb: över anslutningstaket -> 503", b"503" in data, data[:40])
for h_ in held: h_.close()
time.sleep(0.2)
code = get(port)
check("webb: fungerar igen när anslutningar stängts", code == 200)
n.urllib.request.urlopen = real_urlopen

# ---- sd_notify
import socket as sk
ns = TMP / "notify.sock"
srv = sk.socket(sk.AF_UNIX, sk.SOCK_DGRAM); srv.bind(str(ns)); srv.settimeout(2)
os.environ["NOTIFY_SOCKET"] = str(ns)
sent = n.sd_notify("WATCHDOG=1")
try:
    got = srv.recv(100)
except Exception:
    got = b""
check("sd_notify skickar WATCHDOG=1", sent and got == b"WATCHDOG=1", got)
del os.environ["NOTIFY_SOCKET"]
check("sd_notify utan NOTIFY_SOCKET gör inget", n.sd_notify("READY=1") is False)
srv.close()

# ---- manuell styrning
class RecRelay(n.Relay):
    """Riktig Relay i torrkörning som dessutom sparar ordningen på ändringarna."""
    def __init__(self, c):
        super().__init__(c)
        self.hist = []
    def set(self, block):
        super().set(block); self.hist.append((1, bool(block)))
    def set_channel(self, ch, on, reason=""):
        super().set_channel(ch, on, reason); self.hist.append((ch, bool(on)))

def lv(r):
    return tuple(bool(r.level.get(c)) for c in (1, 2, 3, 4))

c, d = mkcfg("manual")
sp = Path(c["state_file"])
r = RecRelay(c)
n.BREAK_BEFORE_MAKE_SECONDS = 0

# auto: knappar vägras
sp.write_text(json.dumps({"mode": "auto"}))
ok, msg = n.manual_toggle(c, r, sp, 2)
check("auto: reläknapp vägras", not ok and lv(r) == (False,)*4, msg)

# byt till manuell: läget behålls
r.level.update({1: False, 2: True, 3: False, 4: False})
msg = n.set_mode(c, r, sp, True)
st = json.loads(sp.read_text())
check("till manuell: läge sparat och reläer kvar", st["mode"] == "manual" and lv(r) == (False, True, False, False), (msg, lv(r)))

# CH3 på medan CH2 på: CH2 släpps först
r.hist.clear()
ok, msg = n.manual_toggle(c, r, sp, 3)
check("manuell: CH3 till släpper CH2 först", ok and lv(r) == (False, False, True, False) and r.hist.index((2, False)) < r.hist.index((3, True)), (msg, r.hist))
# CH2 på medan CH3 på
r.hist.clear()
ok, msg = n.manual_toggle(c, r, sp, 2)
check("manuell: CH2 till släpper CH3 först", ok and lv(r) == (False, True, False, False) and r.hist.index((3, False)) < r.hist.index((2, True)), (msg, r.hist))
# CH4 oberoende
ok, msg = n.manual_toggle(c, r, sp, 4)
check("manuell: CH4 till, påverkar inte CH2", ok and lv(r) == (False, True, False, True), (msg, lv(r)))
ok, msg = n.manual_toggle(c, r, sp, 4)
check("manuell: CH4 av igen", ok and not r.level[4])

# CH1 till medan CH3 till -> CH3 släpps
n.manual_toggle(c, r, sp, 2)   # CH2 av
ok, msg = n.manual_toggle(c, r, sp, 3)
check("förbered: CH3 till", lv(r) == (False, False, True, False), lv(r))
ok, msg = n.manual_toggle(c, r, sp, 1)
check("manuell: CH1 till släpper CH3", ok and lv(r) == (True, False, False, False), (msg, lv(r)))
ok, msg = n.manual_toggle(c, r, sp, 3)
st = json.loads(sp.read_text())
check("manuell: CH3 vägras medan CH1 är till", (not ok) and lv(r) == (True, False, False, False) and "CH1" in msg, msg)
check("vägran visas i state", "CH1" in st.get("manual_message", ""), st.get("manual_message"))
page = n.render_page(c, sp)
check("sidan visar vägran och MANUELL", "Slå av CH1 först" in page and "MANUELL REGLERING" in page)
check("sidan har 5 formulär (4 reläer + läge)", page.count('<form method="post"') == 5, page.count('<form method="post"'))
check("knappar aktiva i manuellt läge", "disabled" not in page.split("<h3>Styrning</h3>")[1].split("</p>")[0])
n.manual_toggle(c, r, sp, 1)  # CH1 av

# persistens: manuella lägen sparas
n.manual_toggle(c, r, sp, 2)
n.manual_toggle(c, r, sp, 4)
st = json.loads(sp.read_text())
check("manuella lägen sparade i state.json", st["mode"] == "manual" and st["manual_outputs"] == {"1": False, "2": True, "3": False, "4": True}, st.get("manual_outputs"))
check("inga tmp-filer kvar efter manuell åtgärd", not list(d.glob(".state*tmp")))
# omstart: ny Relay (alla av), återställ
r2 = RecRelay(c)
n.restore_after_start(c, r2, sp)
check("omstart i manuellt läge återställer reläerna", lv(r2) == (False, True, False, True), lv(r2))
# styrsteget i manuellt läge ändrar inte reläerna
fc["delta"] = 6.0
n.step(c, r2, sp, test_spot=5.0)
check("manuellt läge: styrsteget rör inte reläerna", lv(r2) == (False, True, False, True), lv(r2))

# tillbaka till auto: styrningen tar över direkt
st = json.loads(sp.read_text()); st["block_compressor"] = False; st["last_switch"] = None; sp.write_text(json.dumps(st))
real_ws = n.weather_summary
n.weather_summary = lambda cfg_, td=None, to=None: {"now": 0.0, "lead": 6, "t_lead": -6.0, "delta": -6.0, "step": 1,
                                                     "avg6": None, "avg12": None, "avg24": None, "series": []}
real_cs2 = n.current_spot
n.current_spot = lambda cfg_, now_: (0.0, "TEST")
msg = n.set_mode(c, r2, sp, False)
n.weather_summary = real_ws
n.current_spot = real_cs2
st = json.loads(sp.read_text())
check("till auto: läge auto", st["mode"] == "auto", msg)
check("till auto: automatikens beslut tillämpas direkt (kallare -> CH2 till, CH4 av)", lv(r2) == (False, True, False, False), lv(r2))
page = n.render_page(c, sp)
check("sidan visar AUTOMATISK och grå knappar", "AUTOMATISK REGLERING" in page and page.count(" disabled") == 4, page.count(" disabled"))

# auto: CH2/CH3 bryt-före-slut i apply
r3 = RecRelay(c)
r3.level[3] = True
r3.hist.clear()
r3.apply({2: True, 3: False})
check("auto apply: CH3 av före CH2 till", r3.hist.index((3, False)) < r3.hist.index((2, True)), r3.hist)
r3.hist.clear()
r3.apply({2: True, 3: True})
check("apply: CH2 och CH3 begärda samtidigt -> CH3 av", r3.level[2] and not r3.level[3])
r3.level[1] = True
r3.apply({3: True})
check("apply: CH3 begärd medan CH1 till -> CH3 av", not r3.level[3])

# återställning med ogiltiga sparade lägen (2 och 3 till)
sp.write_text(json.dumps({"mode": "manual", "manual_outputs": {"1": False, "2": True, "3": True, "4": False}}))
r4 = RecRelay(c)
n.restore_after_start(c, r4, sp)
check("omstart: sparade lägen med CH2+CH3 till -> CH3 av", lv(r4) == (False, True, False, False), lv(r4))

# ---- POST-hantering
c, d = mkcfg("post")
sp = Path(c["state_file"])
s0 = socket.socket(); s0.bind(("127.0.0.1", 0)); port2 = s0.getsockname()[1]; s0.close()
c["web_port"] = port2; c["web_bind"] = "127.0.0.1"
rp = RecRelay(c)
n.CTRL = {"relay": rp}
sp.write_text(json.dumps({"mode": "auto"}))
n.urllib.request.urlopen = no_net
n.start_web(c, sp)
time.sleep(0.3)
def req(method, path, body=None, headers=None):
    cc = http.client.HTTPConnection("127.0.0.1", port2, timeout=10)
    cc.request(method, path, body=body, headers=headers or {})
    rr = cc.getresponse(); data = rr.read(); st_ = rr.status; cc.close()
    return st_, data
F = {"Content-Type": "application/x-www-form-urlencoded"}
st_, page = req("GET", "/")
check("POST-test: GET / 200 med 5 knappar", st_ == 200 and page.count(b'<form method="post"') == 5)
st_, _ = req("GET", "/relay?ch=2")
check("GET /relay ändrar inget", json.loads(sp.read_text()).get("mode") == "auto" and lv(rp) == (False,)*4)
st_, _ = req("POST", "/relay", "ch=2", F)
check("POST CH2 i auto: ignoreras", st_ == 303 and lv(rp) == (False,)*4, st_)
st_, _ = req("POST", "/mode", "mode=manual", F)
check("POST läge -> manuell", st_ == 303 and json.loads(sp.read_text())["mode"] == "manual", st_)
st_, _ = req("POST", "/relay", "ch=3", F)
check("POST CH3 i manuell -> CH3 till", lv(rp) == (False, False, True, False), lv(rp))
st_, _ = req("POST", "/relay", "ch=2", F)
check("POST CH2 -> CH2 till, CH3 av", lv(rp) == (False, True, False, False), lv(rp))
st_, _ = req("POST", "/relay", "ch=4", F)
check("POST CH4 -> CH4 till", rp.level[4] is True, lv(rp))
st_, _ = req("POST", "/relay", "ch=1", F)
check("POST CH1 -> CH1 till", rp.level[1] is True, lv(rp))
st_, _ = req("POST", "/relay", "ch=3", F)
check("POST CH3 medan CH1 till -> vägras", lv(rp) == (True, True, False, True), lv(rp))
st_, _ = req("POST", "/relay", "ch=9", F)
check("POST okänd kanal -> 400", st_ == 400, st_)
st_, _ = req("POST", "/relay", "ch=4", dict(F, Origin="http://evil.example"))
check("POST med främmande Origin -> 403, inget ändras", st_ == 403 and rp.level[4] is True, st_)
st_, _ = req("POST", "/mode", "mode=auto", F)
stj = json.loads(sp.read_text())
check("POST läge -> auto", st_ == 303 and stj["mode"] == "auto", st_)
check("efter auto: CH4 av", rp.level[4] is False, lv(rp))
n.urllib.request.urlopen = real_urlopen

# config: ch4
check("config: gpio_pin_ch4 standard 23", n.DEFAULTS["gpio_pin_ch4"] == 23)
check("config: CH4 på samma pin som CH3 ogiltig", invalid({"gpio_pin_ch4": 22}))

shutil.rmtree(TMP, ignore_errors=True)
print("FAILS", fails)
sys.exit(1 if fails else 0)
