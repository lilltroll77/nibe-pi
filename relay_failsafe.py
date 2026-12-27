#!/usr/bin/env python3
"""Slår av reläpinnarna (kanal 1-4) efter att tjänsten stoppats, t.ex. vid SIGKILL eller krasch.

Körs av systemd som ExecStopPost. I torrkörning (dry_run true) rör skriptet aldrig GPIO,
så pinnarna lämnas som de är. Av = pinne hög när relay_active_low är true.
Utan läsbar config antas dry_run true (standardvärdet), och pinnarna lämnas orörda.
"""
import json, subprocess, sys
from pathlib import Path


def main() -> int:
    cfg_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("config.json")
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"relay_failsafe: kan inte läsa {cfg_path} ({exc}) – pinnarna lämnas orörda")
        return 0
    if cfg.get("dry_run", True) is not False:
        print("relay_failsafe: dry_run – GPIO rörs inte")
        return 0
    level = "dh" if cfg.get("relay_active_low", True) else "dl"
    pins = [cfg.get("gpio_pin", 17), cfg.get("gpio_pin_ch2", 27), cfg.get("gpio_pin_ch3", 22), cfg.get("gpio_pin_ch4", 23)]
    for pin in pins:
        try:
            subprocess.run(["pinctrl", "set", str(int(pin)), "op", level], check=False, timeout=10)
        except Exception as exc:
            print(f"relay_failsafe: GPIO {pin}: {exc}")
    print(f"relay_failsafe: GPIO {', '.join(map(str, pins))} satta {level} (reläer av)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
