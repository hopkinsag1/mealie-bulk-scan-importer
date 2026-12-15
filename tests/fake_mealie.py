"""A small in-memory Mealie, served over real HTTP on 127.0.0.1 (standard library only).

It is strict on purpose: it wants the bearer token, the list calls must ask for every item
(perPage=-1), and creating or patching things needs the fields real Mealie needs.
Every request is recorded, and a call can be made to fail on demand.
"""

from __future__ import annotations

import email
import email.policy
import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


@dataclass
class Request:
    method: str
    path: str
    query: dict
    body: object  # parsed JSON, or {"extension": ..., "image": bytes} for the picture
    auth: str | None

    @property
    def write(self) -> bool:
        return self.method != "GET"


@dataclass
class Failure:
    method: str
    pattern: str
    status: int = 500
    drop: bool = False  # close the connection without any reply
    skip: int = 0  # let this many matching calls through first
    times: int = 1
    echo_auth: bool = False  # put the Authorization header in the error text, to test redaction

    def hit(self, method: str, path: str) -> bool:
        if method != self.method or not re.fullmatch(self.pattern, path):
            return False
        if self.skip > 0:
            self.skip -= 1
            return False
        if self.times <= 0:
            return False
        self.times -= 1
        return True


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


@dataclass
class FakeMealie:
    token: str = "test-token-1234"
    group_slug: str = "family"
    household_id: str = "household-1"
    requests: list[Request] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    tags: list[dict] = field(default_factory=list)
    foods: list[dict] = field(default_factory=list)
    units: list[dict] = field(default_factory=list)
    cookbooks: list[dict] = field(default_factory=list)
    recipes: list[dict] = field(default_factory=list)
    recipe_by_id: bool = False  # real Mealie may or may not accept an id where a slug goes
    html_reply: bool = False  # answer everything with a login page, like a proxy would
    redirect_to: str | None = None
    delay: float = 0.0

    def __post_init__(self):
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fake._handle(self, "GET")

            def do_POST(self):
                fake._handle(self, "POST")

            def do_PATCH(self):
                fake._handle(self, "PATCH")

            def do_PUT(self):
                fake._handle(self, "PUT")

            def do_DELETE(self):
                fake._handle(self, "DELETE")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---- helpers for tests
    def fail(self, method: str, pattern: str, **kw) -> Failure:
        failure = Failure(method, pattern, **kw)
        self.failures.append(failure)
        return failure

    def add_tag(self, name: str) -> dict:
        tag = {"id": str(uuid.uuid4()), "name": name, "slug": slugify(name), "groupId": "g1"}
        self.tags.append(tag)
        return tag

    def add_cookbook(self, name: str, query: str, household_id: str | None = None) -> dict:
        book = {"id": str(uuid.uuid4()), "name": name, "slug": slugify(name), "description": "", "public": False,
                "queryFilterString": query, "position": 1, "groupId": "g1",
                "householdId": household_id or self.household_id}
        self.cookbooks.append(book)
        return book

    def add_recipe(self, name: str, tags: list[dict] | None = None) -> dict:
        slug = self._free_slug(slugify(name))
        recipe = {"id": str(uuid.uuid4()), "slug": slug, "name": name, "tags": tags or [],
                  "recipeIngredient": [], "recipeInstructions": [], "image": None}
        self.recipes.append(recipe)
        return recipe

    def delete_recipe(self, slug: str) -> None:
        self.recipes = [r for r in self.recipes if r["slug"] != slug]

    def rename_recipe(self, slug: str, name: str, new_slug: str) -> None:
        recipe = next(r for r in self.recipes if r["slug"] == slug)
        recipe["name"], recipe["slug"] = name, new_slug

    def calls(self, method: str | None = None, path: str | None = None) -> list[Request]:
        return [r for r in self.requests
                if (method is None or r.method == method) and (path is None or re.fullmatch(path, r.path))]

    def writes(self) -> list[Request]:
        return [r for r in self.requests if r.write]

    def _free_slug(self, slug: str) -> str:
        taken, candidate, n = {r["slug"] for r in self.recipes}, slug, 0
        while candidate in taken:
            n += 1
            candidate = f"{slug}-{n}"
        return candidate

    # ---- the server
    def _reply(self, h, status: int, payload, content_type="application/json") -> None:
        data = payload.encode() if isinstance(payload, str) and content_type != "application/json" \
            else json.dumps(payload).encode()
        h.send_response(status)
        h.send_header("Content-Type", content_type)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def _error(self, h, status: int, detail) -> None:
        self._reply(h, status, {"detail": detail})

    def _handle(self, h, method: str) -> None:
        raw = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        parts = urlsplit(h.path)
        ctype = h.headers.get("Content-Type", "")
        body: object = None
        if raw and ctype.startswith("application/json"):
            body = json.loads(raw)
        elif raw and ctype.startswith("multipart/form-data"):
            msg = email.message_from_bytes(f"Content-Type: {ctype}\r\n\r\n".encode() + raw, policy=email.policy.default)
            body = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                    for p in msg.iter_parts()}
            if "extension" in body:
                body["extension"] = body["extension"].decode()
        with self.lock:
            self.requests.append(Request(method, parts.path, parse_qs(parts.query), body,
                                         h.headers.get("Authorization")))
            if self.delay:
                threading.Event().wait(self.delay)
            if self.redirect_to:
                h.send_response(302)
                h.send_header("Location", self.redirect_to + h.path)
                h.send_header("Content-Length", "0")
                h.end_headers()
                return
            if self.html_reply:
                return self._reply(h, 200, "<html><body>Please sign in</body></html>", "text/html")
            if h.headers.get("Authorization") != f"Bearer {self.token}":
                return self._error(h, 401, "Unauthorized")
            for failure in self.failures:
                if failure.hit(method, parts.path):
                    if failure.drop:
                        h.close_connection = True
                        h.connection.close()
                        return
                    text = f"injected failure ({h.headers.get('Authorization')})" if failure.echo_auth \
                        else "injected failure"
                    return self._error(h, failure.status, text)
            self._route(h, method, parts, body)

    def _route(self, h, method: str, parts, body) -> None:
        path, query = parts.path, parse_qs(parts.query)
        if path == "/api/users/self" and method == "GET":
            return self._reply(h, 200, {"id": "u1", "username": "cook", "groupSlug": self.group_slug,
                                        "groupId": "g1", "householdId": self.household_id})
        lists = {"/api/organizers/tags": self.tags, "/api/foods": self.foods, "/api/units": self.units,
                 "/api/households/cookbooks": self.cookbooks, "/api/recipes": self.recipes}
        if path in lists and method == "GET":
            if query.get("perPage") != ["-1"] or query.get("page") != ["1"]:
                return self._error(h, 422, "list calls must send page=1&perPage=-1")
            items = lists[path]
            if path == "/api/recipes":
                items = [{k: r[k] for k in ("id", "slug", "name", "tags")} for r in items]
            return self._reply(h, 200, {"page": 1, "per_page": -1, "total": len(items), "total_pages": 1,
                                        "items": items})
        if path in lists and method == "POST":
            return self._create(h, path, body)
        found = re.fullmatch(r"/api/recipes/([^/]+)(/image)?", path)
        if found:
            return self._recipe(h, method, found.group(1), bool(found.group(2)), body)
        self._error(h, 404, f"no route for {method} {path}")

    def _create(self, h, path: str, body) -> None:
        if not isinstance(body, dict):
            return self._error(h, 422, "JSON body needed")
        if not isinstance(body.get("name"), str) or not body["name"].strip():
            return self._error(h, 422, "name is required")
        name = body["name"]
        if path == "/api/recipes":
            # Like the real one, which gives a second recipe with the same title a number
            base, n = name, 0
            while any(r["name"] == name for r in self.recipes):
                n += 1
                name = f"{base} ({n})"
            recipe = self.add_recipe(name)
            return self._reply(h, 201, recipe["slug"])
        if path == "/api/households/cookbooks":
            for key, kind in (("description", str), ("public", bool), ("queryFilterString", str)):
                if not isinstance(body.get(key), kind):
                    return self._error(h, 422, f"{key} is required")
            for ident in re.findall(r'"([^"]*)"', body["queryFilterString"]):
                if ident not in {t["id"] for t in self.tags}:
                    return self._error(h, 422, "the filter names a tag that does not exist")
            book = self.add_cookbook(name, body["queryFilterString"])
            book.update(description=body["description"], public=body["public"])
            return self._reply(h, 201, book)
        if path == "/api/organizers/tags":
            tag = self.add_tag(name)
            return self._reply(h, 201, tag)
        store = self.foods if path == "/api/foods" else self.units
        item = {"id": str(uuid.uuid4()), "name": name, "pluralName": None, "abbreviation": "", "aliases": []}
        store.append(item)
        self._reply(h, 201, item)

    def _recipe(self, h, method: str, ident: str, image: bool, body) -> None:
        recipe = next((r for r in self.recipes if r["slug"] == ident), None)
        if recipe is None and self.recipe_by_id:
            recipe = next((r for r in self.recipes if r["id"] == ident), None)
        if recipe is None:
            return self._error(h, 404, "Recipe not found")
        if image and method == "PUT":
            if not isinstance(body, dict) or body.get("extension") != "jpg" or not body.get("image"):
                return self._error(h, 422, "extension and image are required")
            recipe["image"] = body["image"]
            return self._reply(h, 200, {"image": "ok"})
        if method == "GET" and not image:
            return self._reply(h, 200, {k: v for k, v in recipe.items() if k != "image"})
        if method == "PATCH" and not image:
            problem = self._check_patch(body)
            if problem:
                return self._error(h, 422, problem)
            recipe.update(body)
            return self._reply(h, 200, {k: v for k, v in recipe.items() if k != "image"})
        self._error(h, 405, "method not allowed")

    def _check_patch(self, body) -> str | None:
        if not isinstance(body, dict):
            return "JSON body needed"
        for row in body.get("recipeIngredient", []):
            if not isinstance(row.get("quantity"), int | float) or not isinstance(row.get("note"), str):
                return "ingredient needs a numeric quantity and a note"
            if not row.get("referenceId") or "originalText" not in row:
                return "ingredient needs referenceId and originalText"
            for key, store in (("unit", self.units), ("food", self.foods)):
                value = row.get(key)
                if value is not None and value.get("id") not in {x["id"] for x in store}:
                    return f"ingredient {key} must be an existing {key} with its id"
        for step in body.get("recipeInstructions", []):
            if not isinstance(step.get("text"), str) or not isinstance(step.get("title"), str):
                return "step needs text and a title string"
        for tag in body.get("tags", []):
            if tag.get("id") not in {t["id"] for t in self.tags}:
                return "tag must be an existing tag with its id"
        return None
