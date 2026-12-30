"""NetEase Cloud Music (网易云音乐) on macOS, through the system's Now Playing service.

The app has no AppleScript support, so this asks the same system service that Control Center uses. It is a private
Apple interface reached through osascript; a macOS update could break it, in which case the bridge simply carries on
with Apple Music. Commands are sent only after checking that NetEase is the current player.

The play queue is read from NetEase's own playlist file on this Mac. Cover art and lyrics are fetched from NetEase for
the current song, anonymously: only the song's number or picture address is sent. ORBIT_NETEASE_ONLINE=0 turns that off.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.parse
import urllib.request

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


# ---- queue, cover and lyrics -----------------------------------------------------------------------------------

PLAYLIST = Path.home() / "Library/Application Support/com.netease.163music/Documents/storage/file_storage/webdata/file/playingList"
_playlist = {"stamp": None, "tracks": []}
_cache = {}      # (kind, song id) -> fetched answer, a few songs only


def playlist():
    """Songs in NetEase's current list, re-read only when the file changes."""
    try:
        stamp = PLAYLIST.stat().st_mtime_ns
        if stamp != _playlist["stamp"]:
            rows = sorted(json.loads(PLAYLIST.read_bytes().decode("utf-8", "replace"))["list"],
                          key=lambda r: r.get("displayOrder") or 0)
            tracks = []
            for row in rows:
                t = row.get("track") or {}
                album = t.get("album") or {}
                tracks.append({"id": str(t.get("id") or ""), "title": str(t.get("name") or ""),
                               "artists": [str(a.get("name") or "") for a in t.get("artists") or []],
                               "album": str(album.get("name") or ""), "picture": str(album.get("picUrl") or ""),
                               "duration": _number(t.get("duration")) / 1000})
            _playlist.update(stamp=stamp, tracks=tracks)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        _playlist.update(stamp=None, tracks=[])
    return _playlist["tracks"]


def find(title, artist, duration):
    """Index of the current song in the list, or None. The system reports names and length, not NetEase's number."""
    best, score = None, 0
    for i, t in enumerate(playlist()):
        if t["title"] != title or not t["id"].isdigit():
            continue
        points = 1 + 2 * (bool(duration) and abs(t["duration"] - duration) < 2) + 2 * any(a and a in artist for a in t["artists"])
        if points > score and points > 1:
            best, score = i, points
    return best


def online():
    return os.environ.get("ORBIT_NETEASE_ONLINE") != "0"


def _get(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": "OrbitBridge", "Referer": "https://music.163.com/"})
    with urllib.request.urlopen(request, timeout=10) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("answer too large")
    return data


def _remember(key, value):
    while len(_cache) >= 8:
        _cache.pop(next(iter(_cache)))
    _cache[key] = value
    return value


def picture_url(address):
    """The album picture at a phone-sized resolution; only NetEase's picture servers are ever contacted."""
    u = urllib.parse.urlsplit(address)
    if u.scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9-]+\.music\.126\.net", u.netloc):
        return None
    return f"https://{u.netloc}{u.path}?param=600y600"


def cover(track):
    """(bytes, content type) or None."""
    url = picture_url(track["picture"])
    if not url or not online():
        return None
    key = ("cover", track["id"])
    if key in _cache:
        return _cache[key]
    data = _get(url, 4 * 1024 * 1024)
    kind = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg" if data[:2] == b"\xff\xd8" else None
    return _remember(key, (data, kind)) if kind else None


def parse_lrc(raw, duration):
    lines = []
    for row in raw.splitlines():
        stamps = re.findall(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]", row)
        text = re.sub(r"\[[^\]]*\]", "", row).strip()
        if text:
            lines += [{"text": text, "start": int(m) * 60 + float(sec.replace(":", ".")), "words": []}
                      for m, sec in stamps]
    lines.sort(key=lambda line: line["start"])
    for line, following in zip(lines, lines[1:] + [None]):
        line["end"] = max(line["start"], following["start"] if following else max(duration, line["start"] + 4))
    return lines[:2000]


def lyrics(track):
    empty = {"available": False, "lines": []}
    if not online():
        return {**empty, "message": "这台电脑关闭了网易云联网歌词"}
    key = ("lyrics", track["id"])
    if key in _cache:
        return _cache[key]
    query = urllib.parse.urlencode({"id": track["id"], "lv": 1})
    answer = json.loads(_get("https://music.163.com/api/song/lyric?" + query, 512 * 1024))
    raw = str((answer.get("lrc") or {}).get("lyric") or "")
    timed = parse_lrc(raw, track["duration"])
    plain = [] if timed else [x.strip() for x in raw.splitlines() if x.strip() and not x.lstrip().startswith(("{", "["))]
    if answer.get("code") != 200 or not (timed or plain):
        return {**empty, "message": "网易云没有这首歌的歌词"}
    return _remember(key, {"available": True, "source": "netease", "mode": "line" if timed else "text",
                           "synced": bool(timed), "timed_lines": timed,
                           "lines": [x["text"] for x in timed] or plain})


def upcoming(index, limit=30):
    def clock(seconds):
        return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"
    return [{"title": t["title"], "detail": " — ".join(x for x in ("/".join(t["artists"]), t["album"]) if x),
             "duration": clock(t["duration"])} for t in playlist()[index + 1:index + 1 + limit]]
