#!/bin/bash
# Upgrade only the two metering files on a paired Orbit 3.0 Mac.
set -euo pipefail
cd "$(dirname "$0")"
dst="$HOME/.claude-watch"
py="$dst/venv/bin/python"
label="gui/$(id -u)/com.orbit.bridge"
test -s "$dst/token" && test -f "$dst/orbit_hooks.py" && test -x "$py" || { echo "Orbit 3.0 bridge required."; exit 1; }
launchctl print "$label" >/dev/null
"$py" -B -c 'import codex_usage; assert codex_usage.binary(), "Codex not found"; compile(open("orbit_bridge.py").read(),"orbit_bridge.py","exec")'
umask 077
backup="$(mktemp -d "$dst/before-meter.XXXXXXXX")"
cp -p "$dst/orbit_bridge.py" "$backup/"
if test -e "$dst/codex_usage.py"; then cp -p "$dst/codex_usage.py" "$backup/"; fi
echo "Backup: $backup"
restore() {
  cp -p "$backup/orbit_bridge.py" "$dst/"
  if test -e "$backup/codex_usage.py"; then cp -p "$backup/codex_usage.py" "$dst/"; fi
  launchctl kickstart -k "$label"
  echo "Previous Bridge restored."
}
trap restore ERR
cp codex_usage.py "$dst/codex_usage.py"
cp orbit_bridge.py "$dst/orbit_bridge.py"
launchctl kickstart -k "$label"
"$py" - "$dst" <<'PY'
import http.client,json,time,sys,pathlib
d=pathlib.Path(sys.argv[1])
port=int((d/"port").read_text()) if (d/"port").exists() else 8765
for i in range(45):
    time.sleep(1)
    c=http.client.HTTPConnection("127.0.0.1",port,timeout=2)
    try:
        c.request("GET","/state",headers={"X-Token":(d/"token").read_text().strip()})
        r=c.getresponse()
        if r.status!=200: raise SystemExit("Pairing check failed")
        data=json.loads(r.read())
        if "codex" not in data: continue
        meter=data["codex"]
        if not meter: continue
        usage=meter["usage"]
        print("Orbit Bridge 3.0.0 active. Codex:",usage.get("status"))
        print("5h:", "five_hour_pct" in usage, "7d:", "seven_day_pct" in usage, "Today:",meter.get("tokens") is not None)
        break
    except (OSError,http.client.HTTPException): pass
    finally: c.close()
else: raise SystemExit("Bridge restart timed out")
PY
trap - ERR
