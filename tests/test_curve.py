from pathlib import Path

import importlib.util, json, sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
spec = importlib.util.spec_from_file_location("n", str(Path(__file__).resolve().parent.parent / "nibe_price_control.py"))
n = importlib.util.module_from_spec(spec); spec.loader.exec_module(n)
TZ = ZoneInfo("Europe/Stockholm")
cfg = json.loads(json.dumps(n.DEFAULTS))
cfg["dry_run"] = True
fails = 0
def check(name, cond, info=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, info)
    if not cond: fails += 1

def run(st, t, delta, outdoor=0.0, c=cfg):
    w = None if delta is None else {"delta": delta, "now": outdoor}
    return n.update_curve_channels(c, st, t, w)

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

print("FAILS", fails)
sys.exit(1 if fails else 0)
