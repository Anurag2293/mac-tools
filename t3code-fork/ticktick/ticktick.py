#!/usr/bin/env python3
"""TickTick for the T3 Code desktop UI. See ../README.md.

GET /today[?fresh=1]    -> {"tasks": [row]}   undone tasks of the last 14 days, today included, JST
GET /open[?fresh=1]     -> {"tasks": [row], "full": bool}   every undone task and note; not full above TickTick's 200
GET /completed          -> {"tasks": [row]}   completed in the last 30 days
GET /search?q=          -> {"tasks": [row]}
GET /lists[?fresh=1]    -> {"lists": [...], "groups": [...], "tags": [...]}
GET /columns?projectId=[&fresh=1] -> {"columns": [...]}
GET /task?projectId=&taskId=     -> {"task": detail}   with notes, checklist items and etag
GET /comments?projectId=&taskId= -> {"comments": [...]}
POST /create {projectId, fields}                 -> {"task": detail}
POST /update {projectId, taskId, etag, changes}  -> {"result": "saved" | "changed", "task": detail}
POST /move {projectId, taskId, etag, toProjectId}  -> the same
POST /delete {projectId, taskId, etag}           -> {"result": "deleted" | "changed"}
POST /complete {projectId, taskId, startDate, dueDate} -> {"result": "done" | "already-done" | "changed"}
POST /comment {projectId, taskId, text}, POST /uncomment {projectId, taskId, id} -> {"comments": [...]}
     changes and fields: any of title, notes, priority (0, 1, 3, 5), tags, items [{id or none, title, done}],
     when {day, time or null} or null, reminders, repeat {rule, from} or null, columnId, parentId ("" for none),
     status (0 reopens, -1 is "won't do")
Failures answer {"error": "..."} with a 4xx or 5xx. A 504 to a POST means TickTick may have done it anyway.
"""
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PORT = int(os.environ.get("T3_TICKTICK_PORT", "47143"))
API = os.environ.get("T3_TICKTICK_API", "https://api.ticktick.com") + "/open/v1"
TOKEN_FILE = os.environ.get("T3_TICKTICK_TOKEN_FILE", os.path.expanduser("~/.config/t3-ticktick/token"))
ALLOWED_ORIGIN = "t3code://app"
JST = timezone(timedelta(hours=9))
CACHE_SECONDS = 5
LIST_CACHE_SECONDS = 600
UPSTREAM_TIMEOUT = 15
MAX_BODY = 1024 * 1024
ID = re.compile(r"[A-Za-z0-9]{1,64}")
TRIGGER = re.compile(r"TRIGGER:-?P[0-9DTHMS]{1,20}")
RULE = re.compile(r"[A-Z]+:[A-Za-z0-9_=;,:+\-]{1,300}")
CHECK_LINE = re.compile(r"^\s*[-*+] \[([ xX])\] (.+)$")

# Held for every TickTick call, so a list read never overlaps a completion.
lock = threading.Lock()
# What was read, by name: (when, answer). Any write forgets the tasks in it.
cache = {}
TASK_READS = ("today", "open")


class Failure(Exception):
    """`refused`: TickTick did nothing, as opposed to an answer that leaves it open."""
    def __init__(self, status, message, refused=False):
        super().__init__(message)
        self.status = status
        self.refused = refused


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """urllib would follow one from a write as a read, and report that the write worked."""
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(NoRedirects)


def api(method, path, body=None):
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
    except OSError:
        token = ""
    if not token:
        raise Failure(503, f"No TickTick token in {TOKEN_FILE}", refused=True)
    request = urllib.request.Request(
        API + path, method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with opener.open(request, timeout=UPSTREAM_TIMEOUT) as response:
            raw = response.read()
        return json.loads(raw) if raw.strip() else None
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise Failure(502, "TickTick refused the token", refused=True)
        if error.code == 404:
            raise Failure(404, "TickTick has no such task", refused=True)
        if error.code == 429:
            raise Failure(502, "TickTick is limiting requests; try again in a minute", refused=True)
        raise Failure(502, f"TickTick answered {error.code}", refused=error.code < 500)
    except ValueError:
        raise Failure(502, "TickTick returned something unexpected")
    except (OSError, http.client.HTTPException) as error:
        raise Failure(504, f"TickTick did not answer: {getattr(error, 'reason', error)}")


def instant(value):
    """A TickTick date as a datetime, None when absent."""
    if not value:
        return None
    # Its docs show dates with and without a fraction of a second.
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f%z" if "." in value else "%Y-%m-%dT%H:%M:%S%z")


def plain(text):
    """Markdown links as their text, without TickTick's backslash escapes."""
    text = re.sub(r"(?<!\\)\[((?:\\.|[^\]\\])*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\\([\\`*_{}\[\]()#+\-.!~|>])", r"\1", text).strip()


def checklist(task):
    if task.get("items"):
        items = sorted(task["items"], key=lambda item: item.get("sortOrder") or 0)
        return [{"title": (item.get("title") or "").strip(), "done": item.get("status", 0) != 0} for item in items]
    lines = map(CHECK_LINE.match, (task.get("content") or "").splitlines())
    return [{"title": plain(line[2]), "done": line[1] != " "} for line in lines if line]


def cached(name, seconds, fresh, read):
    """Call with the lock held."""
    if not fresh and name in cache and time.monotonic() - cache[name][0] < seconds:
        return cache[name][1]
    answer = read()
    cache[name] = (time.monotonic(), answer)
    return answer


def forget_tasks():
    for name in TASK_READS:
        cache.pop(name, None)


def expect_list(answer):
    # Anything but a list is a failure: an empty list would read as "nothing there".
    if not isinstance(answer, list):
        raise Failure(502, "TickTick returned something unexpected")
    return answer


def projects(fresh=False):
    def read():
        found = {}
        for project in api("GET", "/project") or []:
            name = project.get("name") or ""
            found[project["id"]] = {"name": re.sub(r"^\W+", "", name) or name, "color": project.get("color"),
                                    "groupId": project.get("groupId"), "sortOrder": project.get("sortOrder") or 0,
                                    "notes": project.get("kind") == "NOTE", "closed": bool(project.get("closed"))}
        return found
    return cached("projects", LIST_CACHE_SECONDS, fresh, read)


def tags(fresh=False):
    return cached("tags", LIST_CACHE_SECONDS, fresh, lambda: expect_list(api("GET", "/tag")))


def project_of(project_id):
    if project_id.startswith("inbox"):
        return {"name": "Inbox", "color": None}
    project = projects().get(project_id) or {}
    return {"name": project.get("name", ""), "color": project.get("color")}


def row(task):
    return {
        "id": task["id"],
        "projectId": task["projectId"],
        "project": project_of(task["projectId"]),
        "title": (task.get("title") or "").strip(),
        "startDate": task.get("startDate"),
        "dueDate": task.get("dueDate"),
        "isAllDay": bool(task.get("isAllDay")),
        "repeats": bool(task.get("repeatFlag")),
        "checklist": checklist(task),
        "open": task.get("status", 0) == 0,
        "note": task.get("kind") == "NOTE",
        "priority": task.get("priority") or 0,
        "tags": task.get("tags") or [],
        "columnId": task.get("columnId"),
        "parentId": task.get("parentId") or None,
        "sortOrder": task.get("sortOrder") or 0,
        "completedTime": task.get("completedTime"),
    }


def notes_field(task):
    """TickTick keeps the notes of a task with checklist items apart from other notes."""
    return "desc" if task.get("kind") == "CHECKLIST" else "content"


def detail(task):
    items = sorted(task.get("items") or [], key=lambda item: item.get("sortOrder") or 0)
    return {
        **row(task),
        "etag": task.get("etag") or "",
        "abandoned": task.get("status", 0) == -1,
        "notes": task.get(notes_field(task)) or "",
        "childIds": task.get("childIds") or [],
        "reminders": task.get("reminders") or [],
        "repeat": {"rule": task["repeatFlag"], "from": task.get("repeatFrom") or ""} if task.get("repeatFlag") else None,
        "items": [{"id": item["id"], "title": (item.get("title") or "").strip(), "done": item.get("status", 0) != 0}
                  for item in items],
    }


def stamp(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000%z")


def midnight():
    return datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0)


def today(fresh):
    def read():
        # The API allows at most 14 days in one range.
        tasks = expect_list(api("POST", "/task/undone", {
            "startDate": stamp(midnight() - timedelta(days=13)),
            "endDate": stamp(midnight() + timedelta(days=1, seconds=-1)),
        }))
        return {"tasks": [row(task) for task in tasks if task.get("status", 0) == 0 and task.get("kind") != "NOTE"]}
    with lock:
        return cached("today", CACHE_SECONDS, fresh, read)


def open_tasks(fresh):
    def read():
        tasks = expect_list(api("POST", "/task/filter", {"status": [0]}))
        return {"tasks": [row(task) for task in tasks if task.get("status", 0) == 0], "full": len(tasks) < 200}
    with lock:
        return cached("open", CACHE_SECONDS, fresh, read)


def completed_tasks():
    with lock:
        tasks = expect_list(api("POST", "/task/completed", {
            "startDate": stamp(midnight() - timedelta(days=30)), "endDate": stamp(midnight() + timedelta(days=1))}))
        return {"tasks": [row(task) for task in tasks]}


def search(words):
    if not words.strip():
        return {"tasks": []}
    with lock:
        return {"tasks": [row(task) for task in expect_list(api("POST", "/task/search", {"keywords": words}))]}


def lists(fresh):
    with lock:
        groups = cached("groups", LIST_CACHE_SECONDS, fresh, lambda: expect_list(api("GET", "/project/group")))
        by_order = lambda entry: entry.get("sortOrder") or 0
        return {
            "lists": [{"id": key, **{name: project[name] for name in ("name", "color", "groupId", "notes")}}
                      for key, project in sorted(projects(fresh).items(), key=lambda entry: by_order(entry[1]))
                      if not project["closed"]],
            "groups": [{"id": group["id"], "name": group.get("name") or ""} for group in sorted(groups, key=by_order)],
            "tags": [{"name": tag["name"], "label": tag.get("label") or tag["name"], "color": tag.get("color")}
                     for tag in sorted(tags(fresh), key=by_order)],
        }


def columns(project_id, fresh):
    with lock:
        found = cached(f"columns {project_id}", LIST_CACHE_SECONDS, fresh,
                       lambda: expect_list(api("GET", f"/project/{project_id}/column")))
        return {"columns": [{"id": column["id"], "name": column.get("name") or ""}
                            for column in sorted(found, key=lambda column: column.get("sortOrder") or 0)]}


def read_comments(project_id, task_id):
    comments = expect_list(api("GET", f"/project/{project_id}/task/{task_id}/comments"))
    return {"comments": [{"id": comment["id"], "text": comment.get("title") or "", "at": comment.get("createdTime")}
                         for comment in comments]}


def comments(project_id, task_id):
    with lock:
        return read_comments(project_id, task_id)


def change_comments(project_id, task_id, method, path, body=None):
    with lock:
        write(f"/project/{project_id}/task/{task_id}/comment{path}", body, method)
        return read_after_write(lambda: read_comments(project_id, task_id))


def read_task(project_id, task_id):
    task = api("GET", f"/project/{project_id}/task/{task_id}")
    if not isinstance(task, dict) or task.get("id") != task_id:
        raise Failure(502, "TickTick returned an unexpected task")
    return task


def read_before_write(project_id, task_id):
    """A read that fails here is no doubt about the write: a 504 would say there is one."""
    try:
        return read_task(project_id, task_id)
    except Failure as failure:
        raise Failure(404 if failure.status == 404 else 503, str(failure))


def read_after_write(read):
    """The write is done, so failing to read what it made leaves its outcome open."""
    try:
        return read()
    except Failure as failure:
        raise Failure(504, str(failure))


def write(path, body=None, method="POST"):
    try:
        return api(method, path, body)
    except Failure as failure:
        if failure.refused:
            raise
        raise Failure(504, str(failure))


def one_task(project_id, task_id):
    with lock:
        return {"task": detail(read_task(project_id, task_id))}


def with_items(task, items, notes):
    """All items, as TickTick had them but for what changed: it takes them only as a whole."""
    known = {item["id"]: item for item in task.get("items") or []}
    sent = []
    for order, item in enumerate(items):
        title, done = item["title"].strip(), bool(item["done"])
        if item.get("id") is not None and item["id"] not in known:
            raise Failure(400, "no such checklist item")
        before = known.get(item.get("id"), {})
        status = before.get("status", 0) if (before.get("status", 0) != 0) == done else int(done)
        sent.append({**before, "title": title, "status": status, "sortOrder": order})
    # The first item turns the task into a checklist and the last one back, which keeps the notes elsewhere.
    if sent:
        return {"items": sent, "kind": "CHECKLIST", "desc": notes, "content": ""}
    return {"items": [], "kind": "TEXT", "content": notes, "desc": ""}


def know_tags(names):
    """TickTick lists only tags that were made as such, not those a task merely carries."""
    known = {tag["name"] for tag in tags()}
    for label in names:
        if label.lower() not in known:
            write("/tag", {"name": label.lower(), "label": label})
            cache.pop("tags", None)


def upstream_changes(task, changes):
    """The fields to send for `changes`; TickTick keeps every field that is left out."""
    body = {}
    if "title" in changes:
        body["title"] = changes["title"].strip()
        if not body["title"]:
            raise Failure(400, "A task needs a title")
    if "notes" in changes:
        body[notes_field(task)] = changes["notes"] + ""
    if "priority" in changes:
        if changes["priority"] not in (0, 1, 3, 5):
            raise Failure(400, "bad priority")
        body["priority"] = changes["priority"]
    if "tags" in changes:
        names = [name.strip() for name in changes["tags"]]
        if not all(0 < len(name) <= 64 for name in names):
            raise Failure(400, "bad tag")
        body["tags"] = [name.lower() for name in names]
    if "items" in changes:
        notes = changes.get("notes", task.get(notes_field(task)) or "")
        items = with_items(task, changes["items"], notes)
        if (task.get("kind") == "CHECKLIST") == bool(items["items"]):
            items = {"items": items["items"]}
        body.update(items)
    if "when" in changes:
        when = changes["when"]
        if when is None:
            body.update(startDate=None, dueDate=None, isAllDay=False, reminders=[], repeatFlag="")
        else:
            # The API drops the length of a task that has one.
            if instant(task.get("startDate")) != instant(task.get("dueDate")):
                raise Failure(400, "This task has a start and an end; TickTick's API would drop one of them")
            at = datetime.strptime(f"{when['day']} {when['time'] or '00:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=JST)
            body.update(startDate=stamp(at), dueDate=stamp(at), isAllDay=when["time"] is None, timeZone="Asia/Tokyo")
    if "reminders" in changes:
        if not all(map(TRIGGER.fullmatch, changes["reminders"])):
            raise Failure(400, "bad reminder")
        body["reminders"] = changes["reminders"]
    if "repeat" in changes:
        repeat = changes["repeat"]
        if repeat is not None and (not RULE.fullmatch(repeat["rule"]) or repeat["from"] not in ("", "0", "1", "2")):
            raise Failure(400, "bad repeat")
        body["repeatFlag"] = "" if repeat is None else repeat["rule"]
        if repeat is not None and repeat["from"]:
            body["repeatFrom"] = repeat["from"]
    for name in ("columnId", "parentId"):
        if name in changes:
            if changes[name] != "" and not ID.fullmatch(changes[name]):
                raise Failure(400, "bad id")
            body[name] = changes[name]
    if "status" in changes:
        if changes["status"] not in (0, -1):
            raise Failure(400, "bad status")
        body["status"] = changes["status"]
    if not body:
        raise Failure(400, "no changes")
    return body


def checked_changes(task, changes):
    try:
        return upstream_changes(task, changes)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Failure(400, "bad request")


def written_task(answer, task_id=None):
    if not isinstance(answer, dict) or not answer.get("id") or task_id not in (None, answer["id"]):
        raise Failure(504, "TickTick returned an unexpected task")
    return detail(answer)


def create(project_id, fields):
    with lock:
        try:
            body = checked_changes({}, fields)
            if "title" not in body:
                raise Failure(400, "A task needs a title")
            know_tags(fields.get("tags", []))
            return {"task": written_task(write("/task", {"projectId": project_id, **body}))}
        finally:
            forget_tasks()


def edit(project_id, task_id, etag, work, closed_too=False):
    """Runs `work` on the task if it is still the version the page showed."""
    with lock:
        try:
            task = read_before_write(project_id, task_id)
            # TickTick itself takes an update made from an old copy.
            if (task.get("status", 0) != 0 and not closed_too) or (task.get("etag") or "") != etag:
                return {"result": "changed", "task": detail(task)}
            return work(task)
        finally:
            forget_tasks()


def update(project_id, task_id, etag, changes):
    def work(task):
        body = checked_changes(task, changes)
        know_tags(changes.get("tags", []))
        answer = write(f"/task/{task_id}", {"id": task_id, "projectId": project_id, **body})
        return {"result": "saved", "task": written_task(answer, task_id)}
    return edit(project_id, task_id, etag, work, closed_too=list(changes) == ["status"])


def move(project_id, task_id, etag, to):
    def work(_task):
        write("/task/move", [{"fromProjectId": project_id, "toProjectId": to, "taskId": task_id}])
        return {"result": "saved", "task": detail(read_after_write(lambda: read_task(to, task_id)))}
    return edit(project_id, task_id, etag, work)


def delete(project_id, task_id, etag):
    def work(_task):
        write(f"/project/{project_id}/task/{task_id}", method="DELETE")
        return {"result": "deleted"}
    return edit(project_id, task_id, etag, work, closed_too=True)


def complete(project_id, task_id, start, due):
    with lock:
        try:
            try:
                task = read_before_write(project_id, task_id)
            except Failure as failure:
                if failure.status == 404:
                    return "changed"
                raise
            status = task.get("status", 0)
            if status == 2:
                return "already-done"
            if status != 0:
                return "changed"
            # A repeating task keeps its id and only moves its dates, so other dates mean another day's task.
            if instant(task.get("startDate")) != start or instant(task.get("dueDate")) != due:
                return "changed"
            write(f"/project/{project_id}/task/{task_id}/complete")
            return "done"
        finally:
            forget_tasks()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body=None, extra=()):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for name, value in (*self.cors_headers(), *extra):
            self.send_header(name, value)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def cors_headers(self):
        # Always sent: the packaged app strips Origin from its requests but still checks the answer.
        return (("Access-Control-Allow-Origin", ALLOWED_ORIGIN), ("Vary", "Origin"))

    def allowed(self):
        """Web pages always send their Origin with a POST, so none means the app or a local program."""
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            self.reply(403, {"error": "host not allowed"})
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin != ALLOWED_ORIGIN:
            self.reply(403, {"error": "origin not allowed"})
            return False
        return True

    def answer(self, work):
        try:
            self.reply(200, work())
        except Failure as failure:
            self.reply(failure.status, {"error": str(failure)})
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            print(f"unexpected answer: {error!r}", flush=True)
            self.reply(502, {"error": "TickTick returned something unexpected"})

    def do_OPTIONS(self):
        if self.allowed():
            self.reply(204, extra=(("Access-Control-Allow-Methods", "GET, POST"),
                                   ("Access-Control-Allow-Headers", "Content-Type"),
                                   # Chromium asks this before a page may call a local address.
                                   ("Access-Control-Allow-Private-Network", "true")))

    def do_GET(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        fresh = "fresh" in query
        value = lambda name: query.get(name, [""])[0]
        simple = {
            "/today": lambda: today(fresh), "/open": lambda: open_tasks(fresh), "/completed": completed_tasks,
            "/lists": lambda: lists(fresh), "/search": lambda: search(value("q")),
        }
        with_ids = {"/task": (one_task, ("projectId", "taskId")), "/comments": (comments, ("projectId", "taskId")),
                    "/columns": (lambda project_id: columns(project_id, fresh), ("projectId",))}
        if url.path == "/health":
            return self.reply(200, {"ok": True})
        if url.path in simple:
            return self.answer(simple[url.path])
        if url.path not in with_ids:
            return self.reply(404, {"error": "not found"})
        read, names = with_ids[url.path]
        ids = [value(name) for name in names]
        if not all(map(ID.fullmatch, ids)):
            return self.reply(400, {"error": "bad request"})
        self.answer(lambda: read(*ids))

    def work_for(self, path, body):
        """What a POST asks for, with every part of it checked but the changes."""
        def some_id(name):
            if not ID.fullmatch(body[name]):
                raise ValueError(name)
            return body[name]

        def text(name):
            if not isinstance(body[name], str):
                raise ValueError(name)
            return body[name]

        def fields(name):
            if not isinstance(body[name], dict):
                raise ValueError(name)
            return body[name]

        project_id = some_id("projectId")
        if path == "/create":
            new = fields("fields")
            return lambda: create(project_id, new)
        task_id = some_id("taskId")
        if path == "/complete":
            start, due = instant(body["startDate"]), instant(body["dueDate"])
            return lambda: {"result": complete(project_id, task_id, start, due)}
        if path == "/comment":
            comment = {"title": text("text").strip()}
            if not comment["title"]:
                raise ValueError("text")
            return lambda: change_comments(project_id, task_id, "POST", "", comment)
        if path == "/uncomment":
            comment_id = some_id("id")
            return lambda: change_comments(project_id, task_id, "DELETE", f"/{comment_id}")
        etag = text("etag")
        if path == "/update":
            changes = fields("changes")
            return lambda: update(project_id, task_id, etag, changes)
        if path == "/move":
            to = some_id("toProjectId")
            return lambda: move(project_id, task_id, etag, to)
        return lambda: delete(project_id, task_id, etag)

    def do_POST(self):
        if not self.allowed():
            return
        path = urlsplit(self.path).path
        if path not in ("/create", "/update", "/move", "/delete", "/complete", "/comment", "/uncomment"):
            return self.reply(404, {"error": "not found"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "send application/json"})
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 < length <= MAX_BODY:
                raise ValueError("body size")
            work = self.work_for(path, json.loads(self.rfile.read(length)))
        except (KeyError, TypeError, ValueError):
            return self.reply(400, {"error": "bad request"})
        self.answer(work)

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
