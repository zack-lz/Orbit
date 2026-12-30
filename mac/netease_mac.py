"""NetEase Cloud Music (网易云音乐) on macOS, through the system's Now Playing service.

The app has no AppleScript support, so this asks the same system service that Control Center uses. It is a private
Apple interface reached through osascript; a macOS update could break it, in which case the bridge simply carries on
with Apple Music. Commands are sent only after checking that NetEase is the current player.
"""
import json
import subprocess

BUNDLE = "com.netease.163music"
PLAY, PAUSE, TOGGLE, NEXT, PREVIOUS = 0, 1, 2, 4, 5

_PRELUDE = r"""
ObjC.import('Foundation');
$.NSBundle.bundleWithPath('/System/Library/PrivateFrameworks/MediaRemote.framework/').load;
function current() {
  const p = $.NSClassFromString('MRNowPlayingRequest').localNowPlayingPlayerPath;
  return p.isNil() ? null : ObjC.unwrap(p.client.bundleIdentifier);
}
"""

_READ = _PRELUDE + r"""
function run(argv) {
  const app = current();
  if (app !== argv[0]) return JSON.stringify({app});
  const item = $.NSClassFromString('MRNowPlayingRequest').localNowPlayingItem;
  if (item.isNil()) return JSON.stringify({app: null});
  const info = item.nowPlayingInfo, get = k => ObjC.unwrap(info.valueForKey('kMRMediaRemoteNowPlayingInfo' + k));
  const stamp = info.valueForKey('kMRMediaRemoteNowPlayingInfoTimestamp');
  const me = Application.currentApplication();
  me.includeStandardAdditions = true;
  const sound = me.getVolumeSettings();
  return JSON.stringify({app, title: get('Title'), artist: get('Artist'), album: get('Album'), duration: get('Duration'),
    elapsed: get('ElapsedTime'), rate: get('PlaybackRate'), age: stamp.isNil() ? 0 : -stamp.timeIntervalSinceNow,
    volume: sound.outputVolume, muted: sound.outputMuted});
}
"""

_SEND = _PRELUDE + r"""
ObjC.bindFunction('MRMediaRemoteSendCommand', ['bool', ['int', 'id']]);
ObjC.bindFunction('MRMediaRemoteSetElapsedTime', ['void', ['double']]);
function run(argv) {
  if (current() !== argv[0]) return 'other';
  if (argv[1] === 'seek') $.MRMediaRemoteSetElapsedTime(Number(argv[2]));
  else if (!$.MRMediaRemoteSendCommand(Number(argv[2]), $())) return 'refused';
  delay(0.2);   // the request is delivered asynchronously; leaving at once can drop it
  return 'ok';
}
"""


def _run(args, timeout=6):
    r = subprocess.run(["osascript", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "osascript failed")
    return r.stdout.strip()


def _number(value):
    return float(value) if isinstance(value, (int, float)) and value == value and abs(value) < 1e9 else 0.0


def parse(raw):
    """Player state fields from the reader's answer, or None when NetEase is not the current player."""
    d = json.loads(raw)
    if d.get("app") != BUNDLE or not d.get("title"):
        return None
    playing = _number(d.get("rate")) > 0
    duration = _number(d.get("duration"))
    position = _number(d.get("elapsed"))
    if playing:       # the system reports where playback was at a moment in the past
        position += max(0.0, _number(d.get("age"))) * _number(d.get("rate"))
    if duration:
        position = min(position, duration)
    volume = d.get("volume")
    volume = int(volume) if isinstance(volume, (int, float)) else None    # some outputs have no software volume
    return {"playing": playing, "title": str(d["title"]), "artist": str(d.get("artist") or ""),
            "album": str(d.get("album") or ""), "duration": duration, "position": position,
            "volume": volume, "muted": bool(d.get("muted")) or volume == 0,
            "controls": {"toggle": True, "next": True, "previous": True, "seek": duration > 0}}


def read():
    try:
        return parse(_run(["-l", "JavaScript", "-e", _READ, BUNDLE]))
    except Exception:  # noqa: BLE001  never take Apple Music down with us
        return None


def command(action, value=None):
    if action == "volume":
        _run(["-e", f"set volume output volume {max(0, min(100, int(value)))} without output muted"])
        return
    if action == "mute":
        _run(["-e", "set volume output muted (not (output muted of (get volume settings)))"])
        return
    if action == "seek":
        args = ["seek", str(max(0.0, float(value)))]
    elif action in ("toggle", "next", "previous"):
        args = ["send", str({"toggle": TOGGLE, "next": NEXT, "previous": PREVIOUS}[action])]
    else:
        raise ValueError("unknown action")
    answer = _run(["-l", "JavaScript", "-e", _SEND, BUNDLE, *args])
    if answer != "ok":
        raise ValueError("网易云音乐现在不是正在播放的应用" if answer == "other" else "网易云音乐没有接受这个操作")
