#!/usr/bin/env python3
"""Checks ticktick.py against a fake TickTick, so no real task is touched: python3 verify.py"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 47943
INBOX, CODE = "inbox1", "c0de"
D1, D2 = "2026-12-24T02:00:00.000+0000", "2026-12-25T02:00:00.000+0000"
tasks = {}
completed, ranges, updates, others = [], [], [], []
comments = {}
fail = {}
section_reads = []


def reset():
    tasks.clear(), completed.clear(), updates.clear(), others.clear(), comments.clear(), fail.clear()
    tasks["a1"] = {"id": "a1", "projectId": CODE, "title": "A1 One ", "startDate": D1, "dueDate": D1, "status": 0,
                   "isAllDay": False, "kind": "TEXT", "etag": "v1",
                   "content": "x\n- [x] [15 3Sum](https://l/3)\n- [ ] reply \\(3 can\\)\n- plain"}
    tasks["b1"] = {"id": "b1", "projectId": INBOX, "title": "B1 Routine", "startDate": D1, "dueDate": D1, "status": 0,
                   "isAllDay": False, "repeatFlag": "RRULE:FREQ=DAILY", "kind": "CHECKLIST",
                   "desc": "about", "etag": "v1", "priority": 3, "tags": ["home"],
                   "items": [{"id": "i2", "title": "two", "status": 0, "sortOrder": 2, "timeZone": "Asia/Tokyo"},
                             {"id": "i1", "title": "one", "status": 1, "sortOrder": 1}]}
    tasks["n1"] = {"id": "n1", "projectId": CODE, "title": "Note", "status": 0, "kind": "NOTE"}


class Fake(BaseHTTPRequestHandler):
    def send(self, status, body=None):
        data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/open/v1/project")
        self.send_header("Content-Length", str(len(data) + fail.get("missing", 0)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path[len("/open/v1"):]
        assert self.headers["Authorization"] == "Bearer secret"
        if fail.get("status") and path.endswith(fail.get("path", "")):
            return self.send(fail["status"], fail.get("body", {}))
        if path == "/project":
            return self.send(200, [{"id": CODE, "name": "\U0001F4BB Code", "color": "#F678AC", "groupId": "g1", "sortOrder": 2},
                                   {"id": "read", "name": "Reading", "kind": "NOTE", "sortOrder": 1},
                                   {"id": "old", "name": "Old", "closed": True}])
        if path == "/project/group":
            return self.send(200, [{"id": "g1", "name": "Work"}])
        if path == "/tag" and self.command == "GET":
            return self.send(200, [{"name": "home", "label": "Home", "color": "#111"}])
        if path.endswith("/column"):
            section_reads.append(path)
            return self.send(200, [{"id": "c2", "name": "Doing", "sortOrder": 2}, {"id": "c1", "name": "To do", "sortOrder": 1}])
        if path in ("/task/filter", "/task/completed", "/task/search"):
            others.append((path, json.loads(body)))
            status = {"/task/filter": (0,), "/task/completed": (2,)}.get(path, (0, 2))
            return self.send(200, [t for t in tasks.values() if t["status"] in status])
        if path == "/task/move":
            [step] = json.loads(body)
            others.append((path, step))
            tasks[step["taskId"]].update(projectId=step["toProjectId"], etag="moved")
            return self.send(200, [])
        if path in ("/tag", "/task"):
            made = json.loads(body)
            others.append((path, made))
            if path == "/task":
                made = tasks["new"] = {"id": "new", "status": 0, "etag": "v1", **made}
            return self.send(200, made)
        if "/comment" in path:
            others.append((self.command, path))
            if self.command == "GET":
                return self.send(200, list(comments.values()))
            if self.command == "POST":
                comments["k1"] = {"id": "k1", "createdTime": 5, **json.loads(body)}
            else:
                del comments[path.rsplit("/", 1)[1]]
            return self.send(200)
        if path == "/task/undone":
            ranges.append(json.loads(body))
            if "list" in fail:
                return self.send(200, fail["list"])
            return self.send(200, [t for t in tasks.values() if t["status"] == 0])
        if path.startswith("/task/"):
            change = json.loads(body)
            updates.append(change)
            found = tasks[path[len("/task/"):]]
            found.update(change, etag="v%d" % (len(updates) + 1))
            return self.send(200, found)
        _, _, project, _, task, *rest = path.split("/")
        found = tasks.get(task)
        if not found or found["projectId"] != project:
            return self.send(404, {})
        if self.command == "DELETE":
            others.append(("DELETE", path))
            del tasks[task]
            return self.send(200)
        if not rest:
            return self.send(200, found)
        completed.append((task, found["startDate"]))
        if found.get("repeatFlag"):
            found["startDate"] = found["dueDate"] = D2
        else:
            found["status"] = 2
        self.send(200)

    do_GET = do_POST = do_DELETE = handle_any

    def log_message(self, *args):
        pass


def call(method, path, body=None, origin="t3code://app", ctype="application/json", host=None):
    headers = {k: v for k, v in (("Origin", origin), ("Content-Type", ctype), ("Host", host)) if v}
    data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None, response.headers
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw) if raw else None, error.headers


def check(name, got, want):
    if got != want:
        raise SystemExit(f"FAIL {name}\n  got  {got!r}\n  want {want!r}")
    print(f"ok   {name}")


def done(task, project, start=D1, due=D1, **kw):
    return call("POST", "/complete", {"projectId": project, "taskId": task, "startDate": start, "dueDate": due}, **kw)


def update(task, project, changes, etag="v1"):
    return call("POST", "/update", {"projectId": project, "taskId": task, "etag": etag, "changes": changes})[:2]


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory() as tmp:
    token = os.path.join(tmp, "token")
    env = {**os.environ, "T3_TICKTICK_PORT": str(PORT), "T3_TICKTICK_TOKEN_FILE": token,
           "T3_TICKTICK_API": f"http://127.0.0.1:{fake.server_port}"}
    service = subprocess.Popen([sys.executable, os.path.join(HERE, "ticktick.py")], env=env, stdout=subprocess.DEVNULL)
    try:
        reset()
        for _ in range(50):
            try:
                call("GET", "/health")
                break
            except OSError:
                time.sleep(0.1)
        check("no token says so", call("GET", "/today")[:2], (503, {"error": f"No TickTick token in {token}"}))
        with open(token, "w") as f:
            f.write("secret\n")
        status, body, headers = call("GET", "/today")
        rows = {t["id"]: t for t in body["tasks"]}
        check("lists tasks, not notes", (status, sorted(rows)), (200, ["a1", "b1"]))
        check("project names", (rows["a1"]["project"], rows["b1"]["project"]),
              ({"name": "Code", "color": "#F678AC"}, {"name": "Inbox", "color": None}))
        check("checklist from notes", rows["a1"]["checklist"],
              [{"title": "15 3Sum", "done": True}, {"title": "reply (3 can)", "done": False}])
        check("checklist from items, in order", rows["b1"]["checklist"],
              [{"title": "one", "done": True}, {"title": "two", "done": False}])
        check("title trimmed, repeats set", (rows["a1"]["title"], rows["a1"]["repeats"], rows["b1"]["repeats"]),
              ("A1 One", False, True))
        check("cors", headers["Access-Control-Allow-Origin"], "t3code://app")
        reads = len(ranges)
        call("GET", "/today")
        check("cached", len(ranges), reads)
        call("GET", "/today?fresh=1")
        check("fresh skips the cache", len(ranges), reads + 1)

        check("complete", done("a1", CODE)[:2], (200, {"result": "done"}))
        check("completion clears the cache", [t["id"] for t in call("GET", "/today")[1]["tasks"]], ["b1"])
        check("again: already done", done("a1", CODE)[:2], (200, {"result": "already-done"}))
        check("repeating task", done("b1", INBOX, "2026-12-24T11:00:00.000+0900")[:2], (200, {"result": "done"}))
        check("again: next day's task untouched", done("b1", INBOX)[:2], (200, {"result": "changed"}))
        check("unknown task", done("zz", CODE)[:2], (200, {"result": "changed"}))
        check("completed exactly once each", completed, [("a1", D1), ("b1", D1)])

        reset()
        plain = D1.replace(".000", "")
        check("shown without a fraction, stored with one", done("a1", CODE, plain, plain)[:2], (200, {"result": "done"}))
        reset()
        check("another fraction is another date", done("a1", CODE, D1.replace(".000", ".900"))[:2], (200, {"result": "changed"}))
        tasks["a1"].update(startDate=plain, dueDate=plain)
        shown = next(t for t in call("GET", "/today?fresh=1")[1]["tasks"] if t["id"] == "a1")
        check("listed and stored without a fraction", done("a1", CODE, shown["startDate"], shown["dueDate"])[:2],
              (200, {"result": "done"}))

        reset()
        one = call("GET", f"/task?projectId={INBOX}&taskId=b1")[1]["task"]
        check("one task in full", {k: one[k] for k in ("title", "notes", "etag", "open", "priority", "tags", "repeats")},
              {"title": "B1 Routine", "notes": "about", "etag": "v1", "open": True, "priority": 3, "tags": ["home"], "repeats": True})
        check("its items, in order", one["items"],
              [{"id": "i1", "title": "one", "done": True}, {"id": "i2", "title": "two", "done": False}])
        check("no such task", (call("GET", f"/task?projectId={CODE}&taskId=zz")[0], call("GET", "/task?taskId=a1")[0]), (404, 400))
        status, body = update("b1", INBOX, {"items": [
            {"id": "i1", "title": "one", "done": True}, {"id": "i2", "title": "two", "done": True}]})
        check("tick an item", (status, body["result"], [i["done"] for i in body["task"]["items"]]), (200, "saved", [True, True]))
        check("items sent as they were", updates[-1], {"id": "b1", "projectId": INBOX, "items": [
            {"id": "i1", "title": "one", "status": 1, "sortOrder": 0},
            {"id": "i2", "title": "two", "status": 1, "sortOrder": 1, "timeZone": "Asia/Tokyo"}]})
        check("old copy refused", (update("b1", INBOX, {"title": "x"})[1]["result"], len(updates)), ("changed", 1))
        etag = body["task"]["etag"]
        check("notes of a checklist task", (update("b1", INBOX, {"notes": "new"}, etag)[1]["task"]["notes"], updates[-1]["desc"]),
              ("new", "new"))
        update("a1", CODE, {"title": " A1 Two ", "notes": "n", "priority": 5})
        check("only the changed fields are sent", updates[-1],
              {"id": "a1", "projectId": CODE, "title": "A1 Two", "content": "n", "priority": 5})
        reset()
        update("a1", CODE, {"when": {"day": "2026-12-26", "time": "17:30"}})
        check("a time is in JST", updates[-1], {"id": "a1", "projectId": CODE, "isAllDay": False, "timeZone": "Asia/Tokyo",
              "startDate": "2026-12-26T08:30:00.000+0000", "dueDate": "2026-12-26T08:30:00.000+0000"})
        update("a1", CODE, {"when": {"day": "2026-12-26", "time": None}}, "v2")
        check("a whole day starts at JST midnight", (updates[-1]["isAllDay"], updates[-1]["startDate"]),
              (True, "2026-12-25T15:00:00.000+0000"))
        reset()
        for bad in ({}, {"title": " "}, {"priority": 2}, {"items": [{"id": "zz", "title": "x", "done": True}]}, [],
                    {"notes": 5}, {"when": {"day": "x", "time": None}}, {"tags": [""]}, {"reminders": ["soon"]},
                    {"repeat": {"rule": "daily", "from": ""}}, {"parentId": "../x"}, {"status": 2}):
            check(f"bad change refused: {bad}", update("a1", CODE, bad)[0], 400)
        tasks["a1"]["dueDate"] = D2
        check("a task with a length keeps its dates", update("a1", CODE, {"when": {"day": "2026-12-26", "time": None}})[0], 400)
        tasks["a1"]["status"] = 2
        check("a completed task is not edited", (update("a1", CODE, {"title": "x"})[1]["result"], updates), ("changed", []))

        reset()
        both = [{"id": None, "title": " milk ", "done": False}, {"title": "rice", "done": True}]
        status, body = update("a1", CODE, {"items": both})
        check("the first items take the notes along", updates[-1], {
            "id": "a1", "projectId": CODE, "kind": "CHECKLIST", "content": "", "desc": "x\n- [x] [15 3Sum](https://l/3)\n- [ ] reply \\(3 can\\)\n- plain",
            "items": [{"title": "milk", "status": 0, "sortOrder": 0}, {"title": "rice", "status": 1, "sortOrder": 1}]})
        update("b1", INBOX, {"items": []})
        check("the last item gives them back", updates[-1],
              {"id": "b1", "projectId": INBOX, "kind": "TEXT", "content": "about", "desc": "", "items": []})
        reset()
        update("a1", CODE, {"tags": ["Home", "New One"]})
        check("a new tag is made first", (others, updates[-1]["tags"]),
              ([("/tag", {"name": "new one", "label": "New One"})], ["home", "new one"]))
        update("a1", CODE, {"when": None}, "v2")
        check("no date also means no reminder and no repeat", updates[-1], {"id": "a1", "projectId": CODE,
              "startDate": None, "dueDate": None, "isAllDay": False, "reminders": [], "repeatFlag": ""})
        update("a1", CODE, {"reminders": ["TRIGGER:-PT30M", "TRIGGER:P0DT9H0M0S"], "columnId": "c1", "parentId": "",
                            "repeat": {"rule": "RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,FR", "from": "2"}}, "v3")
        check("reminders, repeat, column and parent", updates[-1], {"id": "a1", "projectId": CODE,
              "reminders": ["TRIGGER:-PT30M", "TRIGGER:P0DT9H0M0S"], "repeatFlag": "RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,FR",
              "repeatFrom": "2", "columnId": "c1", "parentId": ""})
        reset()
        check("won't do", (update("a1", CODE, {"status": -1})[1]["task"]["open"], tasks["a1"]["status"]), (False, -1))
        check("a closed task reopens", (update("a1", CODE, {"status": 0}, "v2")[1]["result"], tasks["a1"]["status"]), ("saved", 0))

        reset()
        status, body, _ = call("POST", "/create", {"projectId": "inbox", "fields": {
            "title": " Call ", "priority": 5, "tags": ["home"], "when": {"day": "2026-12-26", "time": None}}})
        check("create", (status, body["task"]["title"], others[-1]), (200, "Call", ("/task", {
            "projectId": "inbox", "title": "Call", "priority": 5, "tags": ["home"], "isAllDay": True, "timeZone": "Asia/Tokyo",
            "startDate": "2026-12-25T15:00:00.000+0000", "dueDate": "2026-12-25T15:00:00.000+0000"})))
        check("a new task needs a title", call("POST", "/create", {"projectId": CODE, "fields": {"priority": 1}})[0], 400)
        act = lambda path, **more: call("POST", path, {"projectId": CODE, "taskId": "a1", **more})[:2]
        status, body = act("/move", etag="v1", toProjectId=INBOX)
        check("move", (status, body["result"], body["task"]["projectId"]), (200, "saved", INBOX))
        reset()
        check("an old copy is not moved or deleted", (act("/move", etag="v0", toProjectId=INBOX)[1]["result"],
              act("/delete", etag="v0")[1]["result"], others), ("changed", "changed", []))
        check("comment", act("/comment", text=" hi "), (200, {"comments": [{"id": "k1", "text": "hi", "at": 5}]}))
        check("read comments", call("GET", f"/comments?projectId={CODE}&taskId=a1")[1]["comments"][0]["text"], "hi")
        check("delete a comment", act("/uncomment", id="k1"), (200, {"comments": []}))
        check("no empty comment", act("/comment", text=" ")[0], 400)
        check("delete", (act("/delete", etag="v1"), "a1" in tasks), ((200, {"result": "deleted"}), False))

        reset()
        body = call("GET", "/lists?fresh=1")[1]
        check("lists in order, closed ones left out", [(entry["name"], entry["groupId"], entry["notes"]) for entry in body["lists"]],
              [("Reading", None, True), ("Code", "g1", False)])
        check("groups and tags", (body["groups"], body["tags"]),
              ([{"id": "g1", "name": "Work"}], [{"name": "home", "label": "Home", "color": "#111"}]))
        check("columns in order", [c["name"] for c in call("GET", f"/columns?projectId={CODE}")[1]["columns"]], ["To do", "Doing"])
        call("GET", f"/columns?projectId={CODE}")
        before = len(section_reads)
        call("GET", f"/columns?projectId={CODE}&fresh=1")
        check("sections come from the cache unless asked for fresh ones", (before, len(section_reads)), (1, 2))
        body = call("GET", "/open")[1]
        check("every open task, notes too", ([(t["id"], t["note"]) for t in body["tasks"]], body["full"]),
              ([("a1", False), ("b1", False), ("n1", True)], True))
        update("a1", CODE, {"title": "Renamed"})
        check("an edit clears that list too", call("GET", "/open")[1]["tasks"][0]["title"], "Renamed")
        tasks["a1"]["status"] = 2
        check("completed", [t["id"] for t in call("GET", "/completed")[1]["tasks"]], ["a1"])
        check("search", (len(call("GET", "/search?q=one%20two")[1]["tasks"]), others[-1]),
              (3, ("/task/search", {"keywords": "one two"})))
        check("blank search asks nothing", (call("GET", "/search?q=%20")[1], len(others)), ({"tasks": []}, 4))

        reset()
        results = []
        threads = [threading.Thread(target=lambda: results.append(done("b1", INBOX)[1]["result"])) for _ in range(5)]
        [t.start() for t in threads], [t.join() for t in threads]
        check("five at once complete one", (sorted(results), len(completed)), (["changed"] * 4 + ["done"], 1))

        check("other origin refused", (done("a1", CODE, origin="https://evil.example")[0],
                                       call("GET", "/today", origin="https://evil.example")[0]), (403, 403))
        check("other host refused", call("GET", "/today", host="evil.example")[0], 403)
        check("text/plain refused", done("a1", CODE, ctype="text/plain")[0], 415)
        check("bad id refused", (done("../a1", CODE)[0], done("a1\n", CODE)[0]), (400, 400))
        check("bad json refused", (call("POST", "/complete", b"[]")[0], call("POST", "/complete", b"{")[0]), (400, 400))
        status, _, headers = call("OPTIONS", "/complete")
        check("preflight", (status, headers["Access-Control-Allow-Methods"], headers["Access-Control-Allow-Headers"]),
              (204, "GET, POST", "Content-Type"))
        check("nothing completed by refused calls", len(completed), 1)
        # The packaged app strips Origin on the way out, and its page still needs the CORS answer.
        for method, path, body in (("GET", "/today", None), ("OPTIONS", "/complete", None)):
            check(f"cors without an Origin: {method}",
                  call(method, path, body, origin=None)[2]["Access-Control-Allow-Origin"], "t3code://app")
        status, body, headers = done("a1", CODE, origin=None)
        check("complete without an Origin", (status, body, headers["Access-Control-Allow-Origin"]),
              (200, {"result": "done"}, "t3code://app"))
        reset()
        tasks["a1"]["status"] = -1
        check("abandoned is not done", done("a1", CODE)[:2], (200, {"result": "changed"}))
        reset()
        tasks["a1"]["title"] = None
        check("a task without a title", {t["id"]: t["title"] for t in call("GET", "/today?fresh=1")[1]["tasks"]},
              {"a1": "", "b1": "B1 Routine"})
        reset()
        fail["missing"] = 5
        check("cut-off list", call("GET", "/today?fresh=1")[0], 504)
        check("cut-off read before the write", (done("a1", CODE)[0], completed), (503, []))
        fail.clear()
        fail.update(status=302, path="/complete")
        check("a redirected write is not done", done("a1", CODE)[:2], (502, {"error": "TickTick answered 302"}))
        reset()
        fail.update(status=500, path="/complete")
        check("failed write is not a refusal", done("a1", CODE)[:2], (504, {"error": "TickTick answered 500"}))
        fail.update(status=200, body=b"<html>")
        check("unreadable write answer is not a refusal", done("a1", CODE)[0], 504)
        fail.pop("body")
        fail["status"] = 429
        check("limited write is a refusal", done("a1", CODE)[0], 502)
        fail.clear()
        for shape in (None, {}, False, b"<html>"):
            fail["list"] = shape
            check(f"{shape!r} is not an empty list", call("GET", "/today?fresh=1")[0], 502)
        fail.clear()
        fail["status"] = 401
        check("refused token says so", call("GET", "/today?fresh=1")[:2], (502, {"error": "TickTick refused the token"}))
        fail["status"] = 500
        check("failed read before the write", done("a1", CODE)[:2], (503, {"error": "TickTick answered 500"}))
        fake.shutdown(), fake.server_close()
        check("TickTick down", call("GET", "/today?fresh=1")[0], 504)
    finally:
        service.terminate()
        service.wait()
print("all checks passed")
