"""Read account counters through the signed-in Codex app server. Never read auth.json."""
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
from datetime import datetime

def binary():
    for p in (os.getenv("ORBIT_CODEX_BIN"), "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
              "/Applications/Codex.app/Contents/Resources/codex", str(Path.home()/".local/bin/codex"),
              "/opt/homebrew/bin/codex", "/usr/local/bin/codex", shutil.which("codex.exe" if os.name=="nt" else "codex")):
        if p and Path(p).is_file() and os.access(p, os.X_OK):
            return p

def read_account(executable):
    # Only initialize and read counters. Never start a thread or request inference.
    proc = subprocess.Popen([executable,"app-server"],cwd=Path.home(),stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding="utf-8",
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    inbox = queue.Queue()
    def reader():
        try:
            for line in proc.stdout:
                try: msg=json.loads(line)
                except ValueError: continue
                if isinstance(msg,dict) and "id" in msg and "method" not in msg:
                    inbox.put(msg)
        finally:
            inbox.put(None)
    threading.Thread(target=reader,daemon=True).start()
    def send(method, params, idx=None):
        data=dict(method=method,params=params)
        if idx is not None: data["id"]=idx
        proc.stdin.write(json.dumps(data)+"\n")
        proc.stdin.flush()
    answers={}
    try:
        send("initialize",{"clientInfo":{"name":"orbit","title":"Orbit","version":"3.0.0"},
                           "capabilities":{"experimentalApi":True}},0)
        first=inbox.get(timeout=5)
        if not first or "result" not in first: return {}
        send("initialized",{})
        send("account/rateLimits/read",{},1)
        send("account/usage/read",{},2)
        deadline=time.monotonic()+12
        while len(answers)<2:
            msg=inbox.get(timeout=max(0,deadline-time.monotonic()))
            if not msg: break
            if msg["id"] in (1,2): answers[msg["id"]]=msg.get("result") or {}
    except (queue.Empty,OSError):
        pass
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=1)
        except (OSError,subprocess.TimeoutExpired):
            proc.terminate()
            try: proc.wait(timeout=1)
            except subprocess.TimeoutExpired: proc.kill();proc.wait()
    return answers

def limits(data, now):
    by=data.get("rateLimitsByLimitId") or {}
    snap=by.get("codex") or data.get("rateLimits") or {}
    if snap.get("limitId") not in (None,"codex"): return {}
    out={}
    for key in ("primary","secondary"):
        w=snap.get(key) or {}
        prefix={300:"five_hour",10080:"seven_day"}.get(w.get("windowDurationMins"))
        pct=w.get("usedPercent")
        end=w.get("resetsAt")
        if not prefix or type(pct) not in (int,float) or not 0<=pct<=100: continue
        if end is not None and (type(end) not in (int,float) or end<=now): continue
        out[prefix+"_pct"]=pct
        if end: out[prefix+"_resets_at"]=end
    if out: out.update(plan=snap.get("planType"),source="live",updated_at=now)
    return out

def today(data, day):
    for bucket in data.get("dailyUsageBuckets") or []:
        n=bucket.get("tokens")
        if str(bucket.get("startDate"))[:10]==day and type(n) is int and n>=0:
            return n

class LocalActivity:
    """Index new usage events, retaining only counters and model names."""
    def __init__(self):
        self.files={}
        self.day=None

    def scan(self, home, day):
        if day!=self.day: self.files.clear();self.day=day
        midnight=datetime.fromisoformat(day).timestamp()
        for folder in ("sessions","archived_sessions"):
            for path in (home/folder).rglob("rollout-*.jsonl"):
                try:
                    stat=path.stat()
                    if stat.st_mtime<midnight: continue
                    key=path.name
                    state=self.files.setdefault(key,dict(offset=0,model="Codex",last=None,events=[],turns=set()))
                    if state["offset"]>stat.st_size: continue
                    if state["offset"]==stat.st_size: continue
                    with path.open("rb") as f:
                        f.seek(state["offset"])
                        for line in f:
                            if not line.endswith(b"\n"): break
                            state["offset"]+=len(line)
                            if not any(tag in line[:480] for tag in (b'token_count',b'turn_context',b'task_complete')): continue
                            try:
                                event=json.loads(line)
                                stamp=datetime.fromisoformat(event["timestamp"].replace("Z","+00:00")).astimezone()
                                p=event["payload"]
                                if event["type"]=="turn_context":
                                    state["model"]=str(p.get("model") or "Codex")[:80]
                                    continue
                                if event["type"]!="event_msg": continue
                                if p.get("type")=="task_complete" and stamp.date().isoformat()==day:
                                    state["turns"].add(p.get("turn_id") or event["timestamp"])
                                if p.get("type")!="token_count": continue
                                info=p.get("info") or {}
                                last=info.get("last_token_usage") or {}
                                total=(info.get("total_token_usage") or {}).get("total_tokens")
                                if not last or (total is not None and total==state["last"]): continue
                                state["last"]=total
                                if stamp.date().isoformat()!=day: continue
                                nums=[max(0,int(last.get(k) or 0)) for k in ("input_tokens","output_tokens","cached_input_tokens","reasoning_output_tokens")]
                                state["events"].append((stamp.hour,state["model"],*nums))
                            except (ValueError,KeyError,AttributeError,TypeError,OverflowError): continue
                except OSError: continue
        models={}
        s=dict(messages=0,sessions=0,input=0,output=0,cache_read=0,reasoning=0,hourly=[0]*24)
        for state in self.files.values():
            if not state["events"] and not state["turns"]: continue
            s["sessions"]+=1
            s["messages"]+=len(state["turns"])
            for hour,model,i,o,c,r in state["events"]:
                s["input"]+=i
                s["output"]+=o
                s["cache_read"]+=c
                s["reasoning"]+=r
                s["hourly"][hour]+=i+o
                models[model]=models.get(model,0)+i+o
        if not models: return None
        s["models"]=[dict(name=k,tokens=v) for k,v in sorted(models.items(),key=lambda a:-a[1])[:3]]
        return s

class Meter:
    def __init__(self):
        self.snapshot={}
        self.local=LocalActivity()
        self.samples=[]
        self.wake=threading.Event()
        self.guard=threading.Lock()

    def update(self):
        with self.guard:
            now=time.time()
            if now-self.snapshot.get("checked",0)<15: return
            cli=binary()
            result=read_account(cli) if cli else {}
            now=time.time()
            day=datetime.fromtimestamp(now).date().isoformat()
            fresh=limits(result.get(1,{}),now)
            usage=fresh or dict(self.snapshot.get("usage",{}))
            usage["status"]="ok" if fresh else ("unavailable" if cli else "missing")
            n=today(result.get(2,{}),day)
            home=Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
            stats=self.local.scan(home,day)
            view=dict(usage=usage,stats=stats,day=day,tokens=n,checked=now)
            if stats: usage["model"]=stats["models"][0]["name"]
            else: usage.pop("model",None)
            pct=fresh.get("five_hour_pct")
            reset=fresh.get("five_hour_resets_at")
            if pct is not None and reset:
                self.samples=[s for s in self.samples if s[0]>now-5400 and s[2]==reset and s[1]<=pct]
                self.samples.append((now,pct,reset))
                t,p,_=self.samples[0]
                if now-t>=120 and p<pct<100:
                    rate=(pct-p)/(now-t)
                    seconds=(100-pct)/rate
                    if now+seconds<reset:
                        view["forecast"]=dict(seconds_to_full=seconds,pct_per_hour=rate*3600)
                    else: view["steady"]=True
            self.snapshot=view

    def loop(self):
        while True:
            try: self.update()
            except Exception:
                self.snapshot=dict(usage=dict(status="unavailable"),checked=time.time())
            self.wake.wait(180)
            self.wake.clear()
