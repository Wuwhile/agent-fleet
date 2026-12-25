"""Project-local cooperating worker queue, Python 3.10+."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import webbrowser

HERE = Path(__file__).resolve().parent
DSH = "opencode-go/deepseek-v4.1-flash"
MODES = {"off": (), "native": ("native",), "dsh": ("dsh",), "both": ("native", "dsh")}
LEASE = 900


def require(ok, message):
    if not ok:
        raise ValueError(message)


def ident(s):
    require(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9][\w./:@+-]{0,99}", s), "无效编号或身份")
    return s


def initial(root):
    return dict(project=root.name, mode="off", limit=4, jobs={}, events=[], revision=0)


def current(t, now):
    return t["state"] == "running" and t["until"] > now


def available(s, t, now):
    if t["kind"] != "main":
        if t["kind"] not in MODES[s["mode"]]:
            return "委派关闭"
        if sum(current(j, now) and j["kind"] != "main" for j in s["jobs"].values()) >= s["limit"]:
            return "并发已满"
    for dep in t["deps"]:
        if s["jobs"][dep]["state"] != "done":
            return "等待 " + dep
    for j in s["jobs"].values():
        if current(j, now) and any((x+"/").startswith(y+"/") or (y+"/").startswith(x+"/")
                                   for x in j["files"] for y in t["files"]):
            return "范围占用 " + j["id"]
    return ""


def act(s, a, now):
    jobs = s["jobs"]
    cmd = a["cmd"]
    agent = a.get("agent", "")
    model = a.get("model", "")
    key = a.get("id", "")
    kind = a.get("kind", "main")
    note = a.get("note", "").strip()

    def log(t, event, text=""):
        s["revision"] += 1
        s["events"].append(dict(ts=now, id=t["id"] if t else "", action=event, note=text,
                                agent=agent or "operator", model=model, epoch=t["epoch"] if t else 0))

    if cmd in ("list", "init"):
        # Present derived state without writing it back.
        for t in jobs.values():
            if t["state"] == "running" and not current(t, now):
                t["state"] = "expired"
            if t["state"] in ("expired", "ready"):
                t["wait"] = available(s, t, now)
        return dict(s, now=now)
    if cmd == "policy":
        require(a.get("revision", s["revision"]) == s["revision"], "设置已过期，请重新打开")
        mode, limit = a["mode"], int(a.get("limit") or s["limit"])
        require(mode in MODES and 1 <= limit <= 20, "请检查委派模式或并发上限")
        s.update(mode=mode, limit=limit)
        for j in jobs.values():
            if j["kind"] != "main" and j["kind"] not in MODES[mode] and j["state"] == "running":
                log(j, "revoke", j["agent"]+" / "+j["model"])
                j.update(state="ready", until=0, target="")
        log(None, cmd, f"{mode} / {limit}")
        return dict(mode=mode, limit=limit)
    if cmd == "add":
        ident(key)
        require(key not in jobs and a["title"].strip(), "编号重复或目标为空")
        require(kind in ("main", "native", "dsh"), "未知通道")
        deps = a.get("deps", [])
        parent = a.get("parent", "")
        require(all(d in jobs for d in deps) and (not parent or parent in jobs), "未知依赖或父任务")
        files = []
        for raw in a.get("files", []):
            f = raw.replace("\\", "/").rstrip("/").casefold()
            require(f and ":" not in f and not set(f.split("/")) & {"", ".", ".."}, "请用项目相对路径")
            files.append(f)
        target = a.get("target", "")
        if target:
            require(kind != "dsh", "DSH 自动分配身份")
            ident(target)
        t = jobs[key] = dict(id=key, title=a["title"].strip(), kind=kind, files=files, parent=parent,
                             deps=deps, target=target, agent="", model="", epoch=0, until=0, state="ready",
                             progress=0, note="", next="", priority=1)
        log(t, cmd, t["title"])
        return t
    if cmd in ("claim", "next", "run"):
        ident(agent)
        ident(model)
        require(model.lower() not in ("unknown","auto","default","codex","gpt","dsh","deepseek","none","model","main","native","agent","claude","gemini"),
                "请填写实际型号")
        require(kind in ("main", "native", "dsh") and (kind != "dsh" or (cmd=="run" and model==DSH)), "DSH 请用 run")
        own = next((j for j in jobs.values() if current(j, now) and j["agent"] == agent), None)
        if own:
            require(own["model"] == model and own["kind"] == kind and cmd=="next", "已有租约或身份冲突")
            return own
        choices = sorted(jobs.values(), key=lambda j:(j["state"] != "running", j["priority"]))
        for t in choices:
            if cmd != "next" and key != t["id"]:
                continue
            expired = t["state"] == "running" and not current(t, now)
            if t["kind"] != kind or not (expired or t["state"]=="ready"):
                continue
            if not expired and t["target"] and t["target"] != agent:
                continue
            reason = available(s, t, now)
            if reason and cmd != "next":
                raise ValueError(reason)
            if reason:
                continue
            prev = t["agent"]+" / "+t["model"] if expired else ""
            t.update(agent=agent, model=model, state="running", epoch=t["epoch"]+1, until=now+LEASE, target="")
            log(t, "takeover" if expired else "claim", prev)
            return t
        require(cmd=="next", "不可领取，请检查通道、指派或租约")
        return None
    require(key in jobs, "找不到任务")
    t = jobs[key]
    if cmd in ("pause","resume","assign","priority"):
        require(int(a["revision"]) == s["revision"], "数据已变更，请刷新")
        if cmd=="pause":
            require(t["state"] in ("ready","running"), "不可暂停")
            t.update(state="paused", until=0)
        elif cmd=="resume":
            require(t["state"]=="paused", "未暂停")
            t.update(state="ready", target="")
        elif cmd=="assign":
            require(t["kind"]!="dsh" and t["state"]!="done" and not current(t, now), "请先暂停或选择可指派的任务")
            note = a["target"].strip()
            t.update(target=ident(note) if note else "", state="ready", until=0)
        else:
            t["priority"] = 1-t["priority"]
            note = "P"+str(t["priority"])
        log(t, cmd, note)
        return t
    require(current(t, now) and agent==t["agent"] and model==t["model"] and int(a["epoch"])==t["epoch"],
            "租约失效或身份不符，停止写入")
    if cmd == "check":
        return t
    require(note and cmd in ("save", "release", "done"), "请提供成果或交接记录")
    if cmd == "save":
        p = int(a["progress"])
        require(0<=p<100 and a["next"].strip(), "请填写 0–99 和下一步")
        t.update(progress=p, next=a["next"], until=now+LEASE)
    elif cmd == "done":
        t.update(state="done", progress=100, until=0, next="")
    else:
        t.update(state="ready", until=0, next=note)
    if cmd!="release":
        t["note"] = note
    log(t, cmd, note if cmd!="save" else f"{p}% {note}")
    return t



class GitHubError(ValueError):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def gh_bin():
    found = shutil.which("gh")
    if found:
        return found
    for candidate in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GitHub CLI" / "gh.exe",
        Path.home() / "AppData/Local/Programs/GitHub CLI/gh.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    raise ValueError("未找到 gh。请先安装 GitHub CLI 并登录，不要发送密码")


def gh_api(args, payload=None):
    cmd = [gh_bin(), "api", *args]
    raw = None if payload is None else json.dumps(payload)
    err = ""
    for attempt in range(3):
        proc = subprocess.run(cmd, input=raw, capture_output=True, text=True, encoding="utf-8")
        err = (proc.stderr or proc.stdout or "").strip()
        if not proc.returncode:
            return json.loads(proc.stdout) if proc.stdout.strip() else {}
        transient = any(word in err.lower() for word in ("dial tcp", "timeout", "connection", "http 502", "http 503"))
        if not transient or attempt == 2:
            break
        time.sleep(1 + attempt)
    status = 404 if "HTTP 404" in err or "Not Found" in err else 409 if "HTTP 409" in err or "does not match" in err else 0
    raise GitHubError(err or "GitHub 请求失败", status)


def remote_path(root):
    return root / ".agent-fleet" / "remote.json"


def load_remote(root):
    path = remote_path(root)
    if not path.is_file():
        return None
    cfg = json.loads(path.read_text(encoding="utf-8"))
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", cfg.get("repo", "")), "远程仓库格式应为 owner/repo")
    require(cfg.get("path") and ".." not in cfg["path"] and not cfg["path"].startswith("/"), "远程路径无效")
    require(re.fullmatch(r"[A-Za-z0-9._/-]+", cfg.get("branch", "")), "远程分支无效")
    return cfg


def remote_get(cfg):
    try:
        info = gh_api(["repos/%s/contents/%s?ref=%s" % (cfg["repo"], cfg["path"], cfg["branch"])])
    except GitHubError as e:
        if e.status == 404:
            return None, None
        raise ValueError("无法读取 GitHub 队列：" + str(e))
    body = base64.b64decode(info["content"]).decode("utf-8")
    return json.loads(body), info["sha"]


def remote_put(cfg, state, sha, message):
    payload = dict(message=message, branch=cfg["branch"],
                   content=base64.b64encode(json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")).decode("ascii"))
    if sha:
        payload["sha"] = sha
    try:
        gh_api(["--method", "PUT", "repos/%s/contents/%s" % (cfg["repo"], cfg["path"]), "--input", "-"], payload)
    except GitHubError as e:
        if e.status == 409 or "sha" in str(e).lower() or "409" in str(e):
            raise GitHubError("conflict", 409)
        raise ValueError("无法写入 GitHub 队列：" + str(e))


def save_local(path, state):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS fleet (id INTEGER PRIMARY KEY, body TEXT)")
        row = db.execute("SELECT body FROM fleet WHERE id=1").fetchone()
        blob = json.dumps(state, ensure_ascii=False)
        if row:
            db.execute("UPDATE fleet SET body=? WHERE id=1", (blob,))
        else:
            db.execute("INSERT INTO fleet VALUES (1,?)", (blob,))


def read_local(path, root):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS fleet (id INTEGER PRIMARY KEY, body TEXT)")
        row = db.execute("SELECT body FROM fleet WHERE id=1").fetchone()
        return json.loads(row[0]) if row else initial(root)


def configure_remote(root, repo, path, branch):
    folder = root / ".agent-fleet"
    require((folder / "queue.sqlite3").is_file(), "请先在项目根目录执行 init")
    if repo == "off":
        remote_path(root).unlink(missing_ok=True)
        return dict(remote=None)
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "远程仓库格式应为 owner/repo")
    info = gh_api(["repos/" + repo])
    require(info.get("private") is True, "队列仓库必须是私有仓库")
    cfg = dict(repo=repo, path=path or "queue.json", branch=branch or info.get("default_branch") or "main")
    remote_path(root).write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return sync_remote(root)


def sync_remote(root):
    cfg = load_remote(root)
    require(cfg, "尚未配置 GitHub 远程队列")
    path = root / ".agent-fleet" / "queue.sqlite3"
    require(path.is_file(), "请先在项目根目录执行 init")
    remote, sha = remote_get(cfg)
    if remote is None:
        local = read_local(path, root)
        remote_put(cfg, local, None, "Initialize fleet queue")
        return dict(remote=cfg["repo"], revision=local["revision"], created=True)
    save_local(path, remote)
    return dict(remote=cfg["repo"], revision=remote["revision"], created=False)


def transaction(root, a, now=None):
    folder = root/".agent-fleet"
    path = folder/"queue.sqlite3"
    if a["cmd"]=="init":
        folder.mkdir(exist_ok=True, mode=0o700)
        if not (folder/".gitignore").exists():
            (folder/".gitignore").write_text("*\n")
    else:
        require(path.is_file(), "请先在项目根目录执行 init")
    cfg = None if a["cmd"]=="init" else load_remote(root)
    if cfg:
        last = None
        for _ in range(6):
            remote, sha = remote_get(cfg)
            s = remote if remote is not None else read_local(path, root)
            rev = s["revision"]
            out = act(s, a, int(time.time()) if now is None else now)
            save_local(path, s)
            if s["revision"]==rev and remote is not None:
                if a["cmd"]=="list":
                    out = dict(out, remote=cfg["repo"]+"@"+cfg["branch"])
                return out
            try:
                remote_put(cfg, s, sha, "fleet "+a["cmd"]+" "+(a.get("id") or ""))
                if a["cmd"]=="list":
                    out = dict(out, remote=cfg["repo"]+"@"+cfg["branch"])
                return out
            except GitHubError as e:
                last = e
                if e.status != 409:
                    raise
        raise ValueError("GitHub 队列冲突，请重试" + ("" if last is None else ""))
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS fleet (id INTEGER PRIMARY KEY, body TEXT)")
        row = db.execute("SELECT body FROM fleet WHERE id=1").fetchone()
        s = json.loads(row[0]) if row else initial(root)
        if not row:
            require(a["cmd"]=="init", "未初始化")
            db.execute("INSERT INTO fleet VALUES (1,?)", (json.dumps(s),))
        rev = s["revision"]
        out = act(s, a, int(time.time()) if now is None else now)
        if s["revision"] != rev:
            db.execute("UPDATE fleet SET body=? WHERE id=1", (json.dumps(s, ensure_ascii=False),))
    if a["cmd"]=="init":
        cfg = load_remote(root)
        if cfg:
            remote, sha = remote_get(cfg)
            if remote is None:
                remote_put(cfg, read_local(path, root), sha, "Initialize fleet queue")
            else:
                save_local(path, remote)
                out = remote
    return out


def run_dsh(root, args):
    agent = "dsh-"+secrets.token_hex(6)
    args.update(agent=agent, model=DSH, kind="dsh")
    t = transaction(root, args)
    auth = dict(id=t["id"], epoch=t["epoch"], agent=agent, model=DSH)
    prompt = ("仅返回候选文本，禁止工具。完成阶段时单独一行输出 @@DSH_PROGRESS 加简短成果，"
              "不用披露思考过程。任务如下\n"+t["title"])
    env = dict(os.environ, FLEET_ROOT=str(root), FLEET_PY=sys.executable,
               FLEET_GUARD=str(Path(args["guard"]).resolve()) if args.get("guard") else "")
    try:
        result = ""
        with subprocess.Popen(["node", str(HERE/"worker.mjs")], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="utf8", env=env) as proc:
            try:
                proc.stdin.write(json.dumps(dict(prompt=prompt, seconds=210, owner=agent,
                                                key=t["id"], epoch=t["epoch"]))+"\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    e = json.loads(line)
                    for field in ("http","fatal","error","request"):
                        if field in e:
                            print(field, str(e[field])[:100], file=sys.stderr, flush=True)
                    if e.get("report") or e.get("stage"):
                        msg = str(e.get("report") or e["stage"])
                        transaction(root, dict(auth, cmd="save", progress=t["progress"], note=msg, next="等待候选"))
                        print(msg, file=sys.stderr, flush=True)
                    if e.get("result"):
                        result = e["result"].strip()
                require(proc.wait()==0 and result, "DSH 无有效交付，请检查 Harness、配置及请求许可")
            finally:
                if proc.poll() is None:
                    proc.terminate()
        return transaction(root, dict(auth, cmd="done", note=result))
    except BaseException:
        try:
            transaction(root, dict(auth, cmd="release", note="DSH 中断，核实请求状态后手动重试"))
        except ValueError:
            pass
        raise


def serve(root, port=0, launch=False):
    transaction(root, dict(cmd="list"))
    token = secrets.token_hex(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, obj, html=False):
            data = (obj if html else json.dumps(obj, ensure_ascii=False)).encode()
            self.send_response(status)
            self.send_header("Content-Type", ("text/html" if html else "application/json")+"; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'nonce-"+token+"'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get("Host")!=host:
                return self.reply(403, {})
            if self.path=="/":
                html = (HERE.parent/"assets/index.html").read_text(encoding="utf8")
                return self.reply(200, html.replace("__TOKEN__", token), True)
            if self.path=="/api":
                return self.reply(200, transaction(root, dict(cmd="list")))
            self.reply(404, {})

        def do_POST(self):
            if (self.path!="/api" or self.headers.get("Host")!=host or
                self.headers.get("Origin")!="http://"+host or self.headers.get("X-Fleet")!=token):
                return self.reply(403, {})
            try:
                n = int(self.headers.get("Content-Length", 0))
                require(0<n<=32000, "请求过大")
                obj = json.loads(self.rfile.read(n))
                require(isinstance(obj, dict), "格式错误")
                allowed = {"add":"id title kind parent deps files target", "policy":"mode limit revision",
                           "pause":"id revision", "resume":"id revision", "assign":"id revision target",
                           "priority":"id revision"}
                cmd = obj["cmd"]
                require(cmd in allowed and set(obj)<=set(allowed[cmd].split())|{"cmd"}, "操作不允许")
                if cmd=="add":
                    require(all(isinstance(obj.get(k,[]),list) for k in ("deps","files")), "格式错误")
                transaction(root, obj)
                self.reply(200, {"ok":True})
            except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as e:
                self.reply(400, {"error":str(e)})

    with ThreadingHTTPServer(("127.0.0.1",port), Handler) as server:
        host = "127.0.0.1:"+str(server.server_port)
        url = "http://"+host+"/"
        print(url, flush=True)
        if launch:
            webbrowser.open(url)
        server.serve_forever()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--agent", default=os.getenv("FLEET_AGENT",""))
    p.add_argument("--model", default=os.getenv("FLEET_MODEL",""))
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd in ("init","list","add","policy","claim","next","check","save","done","release","run","web","remote","sync"):
        q = sub.add_parser(cmd)
        if cmd in ("add","claim","check","save","done","release","run"):
            q.add_argument("id")
        if cmd in ("check","save","done","release"):
            q.add_argument("epoch", type=int)
        if cmd in ("save","done","release"):
            q.add_argument("--note", required=True)
        if cmd in ("add","claim","next"):
            q.add_argument("--kind", default="main", choices=["main","native"]+(["dsh"] if cmd=="add" else []))
        if cmd=="next":
            q.add_argument("--wait",type=int,default=0,help="自动等待接手的秒数，最多 1800")
        if cmd=="add":
            q.add_argument("--title",required=True)
            q.add_argument("--files",nargs="+",default=[])
            q.add_argument("--deps",nargs="+",default=[])
            q.add_argument("--parent",default="")
            q.add_argument("--target",default="")
        if cmd=="policy":
            q.add_argument("mode",choices=MODES)
            q.add_argument("--limit", type=int, choices=range(1,21))
        if cmd=="save":
            q.add_argument("progress",type=int)
            q.add_argument("--next", required=True)
        if cmd=="run":
            q.add_argument("--guard")
        if cmd=="web":
            q.add_argument("--port",type=int,default=0)
            q.add_argument("--open",action="store_true")
        if cmd=="remote":
            q.add_argument("repo", nargs="?", default="")
            q.add_argument("--path", default="queue.json")
            q.add_argument("--branch", default="")
    a = vars(p.parse_args())
    root = a.pop("root").resolve()
    if a["cmd"]=="web":
        return serve(root,a["port"],a["open"])
    if a["cmd"]=="remote":
        if not a["repo"]:
            cfg = load_remote(root)
            print(json.dumps(cfg or {"remote": None}, ensure_ascii=False))
            return
        print(json.dumps(configure_remote(root, a["repo"], a["path"], a["branch"]), ensure_ascii=False))
        return
    if a["cmd"]=="sync":
        print(json.dumps(sync_remote(root), ensure_ascii=False))
        return
    if a["cmd"]=="next":
        require(0<=a["wait"]<=1800, "等待时间范围 0–1800 秒")
        end=time.monotonic()+a["wait"]
        while True:
            out=transaction(root,a)
            left=end-time.monotonic()
            if out or left<=0:
                break
            time.sleep(min(5,left))
    else:
        out = run_dsh(root,a) if a["cmd"]=="run" else transaction(root,a)
    print(json.dumps(out, ensure_ascii=False))


if __name__=="__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        pass

