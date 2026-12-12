#!/usr/bin/env python3
"""Keeps the Orbit bridge up to date.

Once a day the running bridge reads a small signed file from the latest GitHub release. A newer version is installed
only when that file carries a valid Ed25519 signature from Orbit's offline release key and the download matches the
hash inside it. The key is not on GitHub, so control of the repository alone is not enough to update anybody.

The swap is done by a separate process running this (old) file: it keeps a backup, restarts the bridge, and puts the
backup back if the new version does not answer. Pairing keys, settings and registrations are never touched.

  python orbit_update.py status | on | off | now
  python orbit_update.py install DIR      install an unpacked download you fetched yourself (same backup and rollback)
"""
import base64
import hashlib
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

# Public halves of the release keys. To replace a key, ship a release signed by the old one that lists both.
PUBLIC_KEYS = ("DunHS5Hd1vn3eZpeCoM66J2VZVRdF7dvzXrM5eN+ZLw=",)
RELEASES = "https://github.com/zack-lz/Orbit/releases"
DOMAIN = b"orbit-bridge-update-v1\n"
DAY = 86400
MAX_PACKAGE = 30 * 1024 * 1024
MAX_UNPACKED = 80 * 1024 * 1024

ROOT = Path(__file__).resolve().parent
WIN = sys.platform == "win32"
SYSTEM = "windows" if WIN else "mac"
NEEDED = ("VERSION", "server.py", "orbit_bridge.py", "orbit_update.py")
log = logging.getLogger("orbit.update")
_gate = threading.Lock()


class Refused(Exception):
    """This update must not be installed."""


def home():
    return ROOT / ".state" / "update"


def parse(text):
    m = re.fullmatch(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})", str(text).strip())
    if not m:
        raise Refused("bad version number")
    return tuple(map(int, m.groups()))


def installed(root=None):
    """The installed version, or None for a copy that was not installed from a release."""
    try:
        return ".".join(map(str, parse(((root or ROOT) / "VERSION").read_text(encoding="ascii"))))
    except (OSError, ValueError, Refused):
        return None


def read(name):
    try:
        data = json.loads((home() / name).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write(name, data):
    home().mkdir(parents=True, exist_ok=True)
    tmp = home() / f"{name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, home() / name)


def note(**values):
    write("status.json", {**read("status.json"), **values})


def enabled():
    return not (home() / "off").exists() and os.environ.get("ORBIT_AUTO_UPDATE") != "0"


# ---- what is trusted -------------------------------------------------------------------------------------------

def verify(envelope, keys=None):
    """The manifest inside a signed envelope. Nothing in it is looked at before the signature is checked."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        outer = json.loads(envelope)
        body, sig = outer["manifest"].encode(), base64.b64decode(outer["signature"], validate=True)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("unreadable update file") from None
    for key in PUBLIC_KEYS if keys is None else keys:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(sig, DOMAIN + body)
            break
        except InvalidSignature:
            continue
    else:
        raise Refused("signature does not match")
    manifest = json.loads(body)
    parse(manifest["version"])
    return manifest


def fetch(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent": "OrbitBridge"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise Refused("download is too large")
    return data


def wanted(path):
    """Mac installs keep only the program itself; Windows runs from the unpacked folder."""
    return WIN or path == "VERSION" or path.startswith("web/") or ("/" not in path and path.endswith(".py"))


def unpack(data, dest):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
            raise Refused("package is too large")
        for i in z.infolist():
            if i.is_dir():
                continue
            parts = PurePosixPath(i.filename).parts
            if (len(parts) < 2 or parts[0] != "Orbit-Bridge" or ".." in parts or re.search(r'[\\:]', i.filename)
                    or (i.external_attr >> 16) & 0o170000 == 0o120000):
                raise Refused("unexpected file in package")
            target = dest.joinpath(*parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(i))


def files_of(stage):
    found = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file())
    return [p for p in found if wanted(p) and p != "settings.json"
            and not {".state", ".venv", "venv", "__pycache__"} & set(p.split("/"))]


def inspect(stage, version):
    names = files_of(stage)
    if any(n not in names for n in NEEDED):
        raise Refused("package is incomplete")
    if installed(stage) != version:
        raise Refused("package holds another version")
    for n in names:
        if n.endswith(".py"):
            try:
                compile((stage / n).read_bytes(), n, "exec")
            except (SyntaxError, ValueError):
                raise Refused(f"{n} does not run on this Python") from None


# ---- finding an update -----------------------------------------------------------------------------------------

def prepare():
    """Download and check a newer release. Returns its version when it is staged, otherwise None."""
    current = installed()
    url = os.environ.get("ORBIT_UPDATE_URL", RELEASES)      # a mirror; what it serves still needs the signature
    try:
        envelope = fetch(f"{url}/latest/download/Orbit-Bridge-update.json", 65536)
    except urllib.error.HTTPError as e:
        if e.code == 404:                                   # the newest release is not signed (yet)
            return None
        raise
    manifest = verify(envelope)
    version = manifest["version"]
    if parse(version) <= parse(current) or read("status.json").get("failed", {}).get(version, 0) >= 2:
        return None
    package = manifest.get("packages", {}).get(SYSTEM)
    if not package:                                         # released for the other system only
        return None
    data = fetch(f"{url}/download/v{version}/Orbit-Bridge-{SYSTEM}.zip", MAX_PACKAGE)
    if hashlib.sha256(data).hexdigest() != package["sha256"]:
        raise Refused("download does not match its signature")
    stage = home() / "new"
    shutil.rmtree(stage, ignore_errors=True)
    unpack(data, stage)
    inspect(stage, version)
    return version


def supervised():
    """Only replace ourselves when something will start us again."""
    if WIN:
        return os.environ.get("ORBIT_SUPERVISED") == "1"
    return os.environ.get("XPC_SERVICE_NAME", "").startswith("com.orbit.bridge")


def handover(version, pid, ports):
    """Start the installer from a copy of this file, outside the process that is about to be replaced."""
    helper = home() / "installer.py"
    shutil.copyfile(__file__, helper)
    write("job.json", {"phase": "ready", "version": version, "from": installed(), "started": time.time(),
                       "pid": pid, "ports": ports, "root": str(ROOT)})
    extra = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if WIN
             else {"start_new_session": True})
    with open(home() / "update.log", "a", encoding="utf-8") as out:
        return subprocess.Popen([sys.executable, str(helper), "_apply", str(ROOT)], cwd=str(home()),
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out, **extra)


def tick(idle, ports, now=None):
    now = time.time() if now is None else now
    job = read("job.json")
    if job:
        if 0 <= now - job.get("started", 0) < 900:
            return
        (home() / "job.json").unlink(missing_ok=True)       # the installer was cut off; we are up, so carry on
    if not enabled():
        return
    if 0 <= now - read("status.json").get("checked", 0) < DAY:
        return
    if not idle():
        return                                              # try again in a minute
    try:
        version = prepare()
        note(checked=now, result="up to date" if not version else f"installing {version}")
    except Refused as e:
        log.warning("Update refused: %s", e)
        note(checked=now, result=f"refused: {e}")
        return
    except Exception as e:  # noqa: BLE001  offline, GitHub unreachable: try again in an hour
        note(checked=now - DAY + 3600, result=f"could not check: {type(e).__name__}")
        return
    if not version:
        return
    while not idle():                                       # never cut off a question waiting for an answer
        time.sleep(2)
    if enabled():
        handover(version, os.getpid(), ports)


def start(idle, ports):
    """Called by the running bridge. `idle` says whether nothing is waiting for an answer."""
    if not installed() or not supervised() or not PUBLIC_KEYS:
        return None

    def loop():
        time.sleep(random.uniform(30, 120))
        while True:
            try:
                with _gate:
                    tick(idle, ports)
            except Exception:  # noqa: BLE001  updating must never disturb the bridge
                log.exception("Update check failed")
            time.sleep(60)
    t = threading.Thread(target=loop, name="orbit-update", daemon=True)
    t.start()
    return t


# ---- installing ------------------------------------------------------------------------------------------------

def place(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".orbit-new")
    shutil.copyfile(source, tmp)
    if not WIN:
        os.chmod(tmp, 0o755 if target.suffix == ".py" else 0o644)
    for attempt in range(20):                               # antivirus may hold a file for a moment on Windows
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.25)


def swap(stage, backup):
    names = files_of(stage)
    shutil.rmtree(backup, ignore_errors=True)
    backup.mkdir(parents=True)
    added = []
    for n in names:
        if (ROOT / n).exists():
            (backup / n).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / n, backup / n)
        else:
            added.append(n)
    job = read("job.json")
    write("job.json", {**job, "phase": "swapping", "added": added})
    for n in names:
        place(stage / n, ROOT / n)
    write("job.json", {**job, "phase": "testing", "added": added})


def restore(backup, added):
    for p in sorted(backup.rglob("*")):
        if p.is_file():
            place(p, ROOT / p.relative_to(backup))
    for n in added:
        (ROOT / n).unlink(missing_ok=True)


def recover():
    """Run first at start-up: finish undoing a swap that a power cut interrupted."""
    try:
        write("server.json", {"pid": os.getpid()})
        job = read("job.json")
        if job.get("phase") == "swapping":
            restore(home() / "old", job.get("added", []))
            (home() / "job.json").unlink(missing_ok=True)
            note(result="interrupted update undone")
    except Exception:  # noqa: BLE001
        log.exception("Could not undo an interrupted update")


def answer(port, path):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
        return r.read()


def healthy(version, ports, old_pid, seconds=120, steady=8):
    """One process of the expected version that keeps answering, bridge and music page both."""
    end, since, pid = time.monotonic() + seconds, None, None
    while time.monotonic() < end:
        try:
            h = json.loads(answer(ports[0], "/health"))
            answer(ports[-1], "/app/9/")
            good = h.get("ok") is True and h.get("version") == version and h.get("pid") not in (None, old_pid)
        except (OSError, ValueError):
            good = False
        if not good:
            since = None
        elif since is None or h["pid"] != pid:
            since, pid = time.monotonic(), h["pid"]
        elif time.monotonic() - since >= steady:
            return True
        time.sleep(1)
    return False


def stop(pid):
    try:
        os.kill(pid, signal.SIGTERM)                        # launchd or background.py starts it again
    except OSError:
        pass


def stop_current(old_pid):
    """Stop whatever the failed version left running, even when it does not answer."""
    pid = read("server.json").get("pid")
    if not pid or pid == old_pid:
        return
    if not WIN:
        seen = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        if "server.py" not in seen:
            return
    stop(pid)


def apply():
    job = read("job.json")
    version, ports, backup = job["version"], job["ports"], home() / "old"
    say = lambda text: print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)  # noqa: E731
    say(f"Installing {version} over {job['from']}")
    ok = False
    try:
        inspect(home() / "new", version)
        pip(home() / "new")
        swap(home() / "new", backup)
        stop(job["pid"])
        ok = healthy(version, ports, job["pid"])
    except Exception as e:  # noqa: BLE001
        say(f"Failed: {type(e).__name__}: {e}")
    if ok:
        status = read("status.json")
        note(result=f"updated to {version}", updated=time.time(), previous=job["from"],
             failed={k: v for k, v in status.get("failed", {}).items() if k != version})
        say(f"{version} is running")
    else:
        job = read("job.json")
        failed = read("status.json").get("failed", {})
        note(result=f"{version} did not start, kept {job['from']}", failed={**failed, version: failed.get(version, 0) + 1})
        if job.get("phase") in ("swapping", "testing"):
            restore(backup, job.get("added", []))
            stop_current(job["pid"])
            say(f"{version} did not answer; {job['from']} restored")
    (home() / "job.json").unlink(missing_ok=True)
    shutil.rmtree(home() / "new", ignore_errors=True)
    return ok


def pip(stage):
    """Install changed requirements first; if that fails nothing has been replaced yet."""
    new, old = stage / "requirements.txt", ROOT / "requirements.txt"
    if new.exists() and (not old.exists() or new.read_bytes() != old.read_bytes()):
        extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if WIN else {}
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(new)],
                       check=True, timeout=900, stdin=subprocess.DEVNULL, **extra)


def install_from(folder):
    """Manual upgrade from an unpacked download, into ~/.claude-watch on a Mac."""
    global ROOT
    folder = Path(folder).resolve()
    version = installed(folder)
    if WIN or not version:
        sys.exit("Use this on a Mac, with the folder of an unpacked Orbit download.")
    ROOT = Path.home() / ".claude-watch"
    if not (ROOT / "token").exists():
        sys.exit("Orbit is not installed yet. Run install.sh instead.")
    label = "com.orbit.bridge"
    out = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True).stdout
    m = re.search(r"^\s*pid = (\d+)", out, re.M)
    if not m:
        sys.exit("The Orbit bridge is not running. Run install.sh instead.")
    if 0 <= time.time() - read("job.json").get("started", 0) < 900:
        sys.exit("An update is already being installed. Try again in a few minutes.")
    port = int(os.environ.get("CLAUDE_WATCH_PORT", "8765"))
    stage = home() / "new"
    shutil.rmtree(stage, ignore_errors=True)
    for n in files_of(folder):
        (stage / n).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(folder / n, stage / n)
    write("job.json", {"phase": "ready", "version": version, "from": installed() or "the previous version",
                       "started": time.time(), "pid": int(m[1]), "ports": [port], "root": str(ROOT)})
    return 0 if apply() else 1


def main(args):
    global ROOT
    if args[:1] == ["_apply"] and len(args) == 2:
        ROOT = Path(args[1])
        return 0 if apply() else 1
    if args[:1] == ["install"] and len(args) == 2:
        return install_from(args[1])
    if args == ["off"]:
        home().mkdir(parents=True, exist_ok=True)
        (home() / "off").touch()
    elif args == ["on"]:
        (home() / "off").unlink(missing_ok=True)
    elif args == ["now"]:
        note(checked=0)
        print("The running bridge checks within two minutes. See the result with: status")
    elif args not in ([], ["status"]):
        sys.exit(__doc__)
    s = read("status.json")
    print("Installed:        ", installed() or "unknown (not from a release, no automatic updates)")
    print("Automatic updates:", "on" if enabled() else "off")
    if s.get("checked"):
        print("Last check:       ", time.strftime("%Y-%m-%d %H:%M", time.localtime(s["checked"])))
    print("Last result:      ", s.get("result", "not checked yet"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
