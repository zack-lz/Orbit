"""Orbit 3 local adapter. No output means the host retains its native prompt."""
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile

HOME = Path.home() / ".claude-watch"
ROOT = Path(__file__).resolve().parent


def sign(token, data):
    return hmac.new(token.encode(), b"orbit-hook-v3:" + data, hashlib.sha256).hexdigest()


def prove(token, nonce, address):
    """Answer to GET /identify: shows this computer holds the pairing key without revealing it, so the phone can find
    its computer again after the router hands out a new address. The address it was asked on is part of the proof, so
    another device cannot pass the question on and pose as this computer. None for a malformed question."""
    if not token or not re.fullmatch(r"[0-9a-f]{32}", nonce or ""):
        return None
    address = address.removeprefix("::ffff:")
    return hmac.new(token.encode(), f"orbit-identify-v1:{nonce}:{address}".encode(), hashlib.sha256).hexdigest()


def handle(event, provider, token, port):
    kind = event.get("hook_event_name")
    if kind not in ("Stop", "PermissionRequest") or not token:
        return
    body = {"provider": provider, "kind": kind, "nonce": secrets.token_hex(16),
            "cwd": os.path.basename(event.get("cwd", "").rstrip("/\\"))[:80]}
    if kind == "Stop":
        body["turn"] = hashlib.sha256(str(event.get("turn_id") or event.get("transcript_path","")
                                           + str(event.get("last_assistant_message",""))).encode()).hexdigest()
    else:
        if provider != "Codex" or event.get("tool_name") not in ("Bash", "apply_patch"):
            return
        ti = event.get("tool_input") or {}
        cmd = ti.get("command")
        # Long, sensitive or visually ambiguous requests stay in the native UI.
        if not isinstance(cmd, str) or not cmd.strip() or len(cmd.encode()) > 900 or any(
                not c.isprintable() and c != "\n" for c in cmd):
            return
        if re.search(r"(?i)password|secret|bearer |api[_-]?key|token|private key|sk-[\w-]{12,}|gh[pous]_", cmd):
            return
        body.update(tool_name=event["tool_name"], tool_input={"command": cmd})
    data = json.dumps(body).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4 if kind == "Stop" else 100)
    try:
        conn.request("POST", "/orbit-hook", data, {"Content-Type":"application/json","X-Orbit-Signature":sign(token,data)})
        response = conn.getresponse()
        if response.status != 200 or kind == "Stop":
            return
        answer = json.loads(response.read(2048))
        decision = answer.get("decision") or {}
        action = decision.get("behavior")
        if action not in ("allow","deny") or not hmac.compare_digest(
                answer.get("proof",""), sign(token, data+b":"+action.encode())):
            return
        return {"hookSpecificOutput":{"hookEventName":kind, "decision":{"behavior":action}}}
    finally:
        conn.close()


def configure(provider, remove=False):
    codex = provider == "Codex"
    path = ((Path(os.environ.get("CODEX_HOME") or Path.home()/".codex") / "hooks.json")
            if codex else Path.home()/".claude"/"settings.json")
    if path.is_symlink():
        raise ValueError("Review symlinked settings manually")
    if remove and not path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes() if path.exists() else None
    obj = json.loads(raw) if raw is not None else {}
    hooks = obj.setdefault("hooks", {})
    args = [sys.executable, str(Path(__file__).resolve()), "event", provider]
    command = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
    def ours(group):
        handlers = group.get("hooks",[])
        if len(handlers)!=1:
            return False
        line = handlers[0].get("command","")
        if os.name=="nt":
            return line.endswith(" " + subprocess.list2cmdline(args[1:]))
        try:
            return shlex.split(line)[1:] == args[1:]
        except ValueError:
            return False
    for name in (["PermissionRequest","Stop"] if codex else ["Stop"]):
        groups = hooks.setdefault(name, [])
        groups[:] = [g for g in groups if not ours(g)]
        if not remove:
            group = {"hooks":[{"type":"command","command":command,"timeout":110 if name=="PermissionRequest" else 6}]}
            if name == "PermissionRequest":
                group["matcher"] = "^(Bash|apply_patch)$"
            groups.append(group)
        if not groups:
            hooks.pop(name)
    if not hooks:
        obj.pop("hooks")
    if raw is not None and obj==json.loads(raw):
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write((json.dumps(obj,indent=2)+"\n").encode())
    if (path.read_bytes() if path.exists() else None) != raw:
        Path(f.name).unlink()
        raise RuntimeError("Configuration changed concurrently")
    os.replace(f.name,path)
    print(path)


if __name__ == "__main__":
    if len(sys.argv)!=3 or sys.argv[2] not in ("Codex","Claude") or sys.argv[1] not in ("event","install","remove"):
        sys.exit("orbit_hooks.py install|remove|event Codex|Claude")
    op, provider = sys.argv[1:]
    if op != "event":
        configure(provider, op=="remove")
    else:
        try:
            key = ROOT/".state"/"pairing.key" if os.name=="nt" else HOME/"token"
            port = int((HOME/"port").read_text().strip()) if (HOME/"port").exists() else 8765
            result = handle(json.load(sys.stdin),provider,key.read_text().strip(),port)
            if result:
                print(json.dumps(result))
        except Exception:
            pass  # malformed input, missing pairing, offline or timeout: yield to the native prompt
