import http.client
import json
import re
import socket
import threading
from importlib import resources

import pytest
from conftest import make_reading, make_recipe

from mealie_bulk_scan_importer import review, store

TOKEN = "test-token-123"
JPEG = b"\xff\xd8\xff\xe0fake jpeg bytes"


def add_scan(run, name, *recipes, page=True, **changes):
    (run.folder / name).write_bytes(b"scan")
    if recipes or changes:
        run.save_reading(name, make_reading(name, *recipes, **changes))
    if page:
        path = run.page_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(JPEG)


class Client:
    def __init__(self, port):
        self.port = port
        self.host = f"127.0.0.1:{port}"

    def request(self, method, path, body=None, *, token=True, headers=None, origin=True, json_type=True):
        head = {"Host": self.host}
        if method == "POST":
            if origin is True:
                head["Origin"] = f"http://{self.host}"
            elif origin:
                head["Origin"] = origin
            if json_type:
                head["Content-Type"] = "application/json"
        head.update(headers or {})
        if token and method == "POST":
            head["Cookie"] = f"review_{self.port}={TOKEN}"
        elif token and "t=" not in path:
            path += ("&" if "?" in path else "?") + "t=" + TOKEN
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = json.dumps(body).encode() if isinstance(body, dict | list) else body
        conn.request(method, path, data, head)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp, raw

    def page(self):
        """The page itself, the way a browser asks after the first visit."""
        return self.get("/", token=False, headers={"Cookie": f"review_{self.port}={TOKEN}"})

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.request("POST", path, body, **kw)

    def raw(self, text: str):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(text.encode())
            chunks = []
            while chunk := s.recv(4096):
                chunks.append(chunk)
        return b"".join(chunks).decode(errors="replace")


@pytest.fixture
def client(run):
    server, url = review.make_server(run, token=TOKEN)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    assert url == f"http://127.0.0.1:{server.server_address[1]}/?t={TOKEN}"
    yield Client(server.server_address[1])
    server.shutdown()
    server.server_close()
    thread.join(5)


@pytest.fixture
def two(run):
    add_scan(run, "a.jpg", make_recipe(name="Alpha"))
    add_scan(run, "b.jpg", make_recipe(name="Beta", uncertain=["amount of salt"]))
    return run


# ---------------------------------------------------------------- who may ask

@pytest.mark.parametrize("path", ["/", "/data", "/ping", "/page/a.jpg"])
def test_token_needed_for_every_page(client, two, path):
    assert client.get(path)[0].status == (303 if path == "/" else 200)
    assert client.get(path, token=False)[0].status == 403
    wrong = client.get(path.split("?")[0] + "?t=nope", token=False)
    assert wrong[0].status == 403


def test_token_needed_for_posts(client, two):
    body = {"scan": "a.jpg", "idx": 0, "status": "approved"}
    assert client.post("/save", body, token=False)[0].status == 403
    assert client.post("/save", body, headers={"Cookie": f"review_{client.port}=x"}, token=False)[0].status == 403
    assert client.post("/save", body, headers={"Cookie": "review_1=" + TOKEN}, token=False)[0].status == 403
    assert two.review("a.jpg")[0]["status"] == "pending"


def test_cookie_replaces_token_in_address(client, two):
    resp, _ = client.get("/")
    assert resp.status == 303 and resp.getheader("Location") == "/"
    cookie = resp.getheader("Set-Cookie")
    assert cookie.startswith(f"review_{client.port}={TOKEN}")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    pair = cookie.split(";")[0]
    resp, _ = client.get("/", token=False, headers={"Cookie": pair})
    assert resp.status == 200
    resp, _ = client.get("/page/a.jpg", token=False, headers={"Cookie": pair})
    assert resp.status == 200


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1", "localhost", "127.0.0.1:1", "localhost:1", ""])
def test_wrong_host_refused(client, two, host):
    assert client.get("/data", headers={"Host": host})[0].status == 403


def test_localhost_name_works_with_matching_origin(client, two):
    host = f"localhost:{client.port}"
    assert client.get("/data", headers={"Host": host})[0].status == 200
    body = {"scan": "a.jpg", "idx": 0, "status": "approved"}
    resp, _ = client.post("/save", body, headers={"Host": host}, origin=f"http://{host}")
    assert resp.status == 200


@pytest.mark.parametrize("origin", [False, "http://evil.example", "null", "https://127.0.0.1:{port}",
                                    "http://localhost:{port}"])
def test_post_needs_same_origin(client, two, origin):
    if isinstance(origin, str):
        origin = origin.format(port=client.port)
    body = {"scan": "a.jpg", "idx": 0, "status": "approved"}
    assert client.post("/save", body, origin=origin)[0].status == 403
    assert two.review("a.jpg")[0]["status"] == "pending"


def test_post_needs_json(client, two):
    body = {"scan": "a.jpg", "idx": 0, "status": "approved"}
    resp, _ = client.post("/save", body, headers={"Content-Type": "text/plain"})
    assert resp.status == 415
    resp, _ = client.post("/save", body, json_type=False)
    assert resp.status == 415
    resp, _ = client.post("/save", body, headers={"Content-Type": "application/json; charset=utf-8"})
    assert resp.status == 200


def test_body_limits(client, two):
    base = (f"POST /save HTTP/1.1\r\nHost: {client.host}\r\nOrigin: http://{client.host}\r\n"
            f"Cookie: review_{client.port}={TOKEN}\r\nContent-Type: application/json\r\n")
    assert " 411 " in client.raw(base + "\r\n").splitlines()[0]
    assert " 400 " in client.raw(base + "Content-Length: abc\r\n\r\n").splitlines()[0]
    assert " 400 " in client.raw(base + "Content-Length: -5\r\n\r\n").splitlines()[0]
    assert " 413 " in client.raw(base + "Content-Length: 2000000\r\n\r\n").splitlines()[0]
    resp, raw = client.post("/save", b"{not json")
    assert resp.status == 400
    resp, raw = client.post("/save", b"[1]")
    assert resp.status == 400


# ---------------------------------------------------------------- what is served

@pytest.mark.parametrize("path", [
    "/page/../../etc/passwd", "/page/%2e%2e%2f%2e%2e%2fetc%2fpasswd", "/page/..%5c..%5cx", "/page/run.json",
    "/page/a", "/page/", "/page/nothere.jpg", "/page/%00", "/pages/a.jpg", "/../run.json", "/run.json",
    "/_mealie_bulk_import/run.json", "/favicon.ico"])
def test_only_known_scans_are_served(client, two, path):
    assert client.get(path)[0].status == 404


def test_other_methods_and_posts_404(client, two):
    assert client.request("PUT", "/save", b"{}")[0].status == 404
    assert client.post("/elsewhere", {})[0].status == 404


def test_page_copy_served(client, two):
    resp, raw = client.get("/page/a.jpg")
    assert resp.status == 200 and raw == JPEG
    assert resp.getheader("Content-Type") == "image/jpeg"


def test_scan_without_page_copy_is_404(client, run):
    add_scan(run, "x.jpg", make_recipe(), page=False)
    assert client.get("/page/x.jpg")[0].status == 404


def test_security_headers_everywhere(client, two):
    for path, kw in [("/data", {}), ("/page/a.jpg", {}), ("/nothing", {}), ("/data", {"token": False})]:
        resp, _ = client.get(path, **kw)
        assert resp.getheader("X-Content-Type-Options") == "nosniff"
        assert resp.getheader("Referrer-Policy") == "no-referrer"
        assert resp.getheader("Cache-Control") == "no-store"
        csp = resp.getheader("Content-Security-Policy")
        assert "default-src 'none'" in csp and "unsafe-inline" not in csp and "http" not in csp
    resp, raw = client.page()
    csp = resp.getheader("Content-Security-Policy")
    nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
    assert f"style-src 'nonce-{nonce}'" in csp
    html = raw.decode()
    assert html.count(f'nonce="{nonce}"') == 3 and "__NONCE__" not in html
    assert "<style>" not in html and "<script>" not in html
    other = client.page()[0].getheader("Content-Security-Policy")
    assert other != csp  # a fresh nonce each time


def test_page_does_not_use_innerhtml_or_outside_files():
    text = resources.files("mealie_bulk_scan_importer").joinpath("review_page.html").read_text(encoding="utf-8")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "alert(", "confirm(", "http://",
                "https://", "<link"):
        assert bad not in text


def test_recipe_text_cannot_break_out_of_page_data(client, run):
    evil = "</script><img src=x onerror=alert(1)><!--   & __NONCE__"
    add_scan(run, "a.jpg", make_recipe(name=evil, uncertain=[evil]))
    resp, raw = client.page()
    html = raw.decode()
    assert "</script><img" not in html and "<!--" not in html
    assert html.lower().count("<script") == 2 and html.lower().count("</script>") == 2
    block = re.search(r'<script type="application/json" id="page-data"[^>]*>(.*?)</script>', html, re.S).group(1)
    data = json.loads(block)
    assert data["scans"][0]["recipes"][0]["recipe"]["name"] == evil
    assert json.loads(client.get("/data")[1])["scans"][0]["recipes"][0]["recipe"]["name"] == evil


# ---------------------------------------------------------------- the data

def test_data_shape_and_flags(client, two):
    data = json.loads(client.get("/data")[1])
    assert data["tag"] == "Grandma Rose" and data["cookbook"] == "Grandma Rose"
    a, b = data["scans"]
    assert [a["name"], b["name"]] == ["a.jpg", "b.jpg"]
    assert a["recipes"][0]["flagged"] is False and b["recipes"][0]["flagged"] is True
    assert a["files"] == [{"name": "a.jpg", "pdf": False, "page": True}]


def test_joined_scans_list_both_pictures(client, run):
    add_scan(run, "a.jpg", make_recipe(name="Joined"), files=["a.jpg", "b.jpg"])
    add_scan(run, "b.jpg")
    run.save_reading("b.jpg", {"page_type": "merged", "merged_into": "a.jpg", "recipes": [], "files": ["b.jpg"]})
    data = json.loads(client.get("/data")[1])
    assert [s["name"] for s in data["scans"]] == ["a.jpg"]
    assert [f["name"] for f in data["scans"][0]["files"]] == ["a.jpg", "b.jpg"]
    assert data["others"] == []


def test_pdf_and_listed_scans(client, run):
    add_scan(run, "doc.pdf", make_recipe(name="From PDF"))
    add_scan(run, "photo.jpg", page_type="not_recipe", page_note="A shopping list", page=False)
    add_scan(run, "blur.jpg", page_type="unreadable", page_note="Too dark")
    add_scan(run, "bad.jpg", page=False)
    run.save_reading("bad.jpg", {"error": "timeout", "files": ["bad.jpg"]})
    add_scan(run, "new.jpg", page=False)
    add_scan(run, "empty.jpg", page=False)
    run.save_reading("empty.jpg", make_reading("empty.jpg"))
    data = json.loads(client.get("/data")[1])
    assert data["scans"][0]["files"] == [{"name": "doc.pdf", "pdf": True, "page": True}]
    reasons = {o["name"]: o["reason"] for o in data["others"]}
    assert reasons["photo.jpg"].endswith("A shopping list") and "Not a recipe" in reasons["photo.jpg"]
    assert "Too dark" in reasons["blur.jpg"]
    assert "timeout" in reasons["bad.jpg"]
    assert "Not read yet" in reasons["new.jpg"]
    assert "No recipe" in reasons["empty.jpg"]
    assert len(reasons) == 5


# ---------------------------------------------------------------- saving

def test_save_edit_status_and_reset(client, two):
    edited = make_recipe(name="Alpha Better", servings=8)
    edited["ingredients"][0]["quantity"] = 1.5
    resp, raw = client.post("/save", {"scan": "a.jpg", "idx": 0, "recipe": edited})
    assert resp.status == 200
    assert json.loads(raw)["entry"]["edited"] is True
    entry = two.review("a.jpg")[0]
    assert entry["recipe"]["name"] == "Alpha Better" and entry["recipe"]["ingredients"][0]["quantity"] == 1.5
    assert entry["status"] == "pending"

    resp, raw = client.post("/save", {"scan": "a.jpg", "idx": 0, "status": "approved"})
    assert json.loads(raw)["entry"]["status"] == "approved"
    assert two.review("a.jpg")[0]["recipe"]["name"] == "Alpha Better"

    resp, raw = client.post("/save", {"scan": "a.jpg", "idx": 0, "reset": True})
    entry = json.loads(raw)["entry"]
    assert entry["status"] == "pending" and entry["edited"] is False and entry["recipe"]["name"] == "Alpha"
    assert not two.review("a.jpg")[0]["edited"]


def test_status_only_does_not_mark_edited(client, two):
    client.post("/save", {"scan": "a.jpg", "idx": 0, "status": "skipped"})
    entry = two.review("a.jpg")[0]
    assert entry["status"] == "skipped" and entry["edited"] is False


@pytest.mark.parametrize("body, text", [
    ({"scan": "nothere.jpg", "idx": 0, "status": "approved"}, "not in this folder"),
    ({"scan": "../a.jpg", "idx": 0, "status": "approved"}, "not in this folder"),
    ({"scan": 5, "idx": 0}, "not in this folder"),
    ({"scan": "a.jpg", "idx": 7, "status": "approved"}, "no recipe number 7"),
    ({"scan": "a.jpg", "idx": "0", "status": "approved"}, "Which recipe"),
    ({"scan": "a.jpg", "idx": True, "status": "approved"}, "Which recipe"),
    ({"scan": "a.jpg", "idx": 0, "status": "done"}, "Unknown status"),
    ({"scan": "a.jpg", "idx": 0, "status": ["x"]}, "Unknown status"),
    ({"scan": "a.jpg", "idx": 0, "recipe": {"name": "  "}}, "needs a name"),
    ({"scan": "a.jpg", "idx": 0, "recipe": "text"}, "expected form"),
])
def test_save_problems_come_back_as_400(client, two, body, text):
    resp, raw = client.post("/save", body)
    assert resp.status == 400
    assert text in json.loads(raw)["error"]


def test_approve_all_leaves_flagged_and_decided_alone(client, run):
    add_scan(run, "a.jpg", make_recipe(name="Clean one"), make_recipe(name="Clean two"))
    add_scan(run, "b.jpg", make_recipe(name="Flagged", uncertain=["salt"]))
    add_scan(run, "c.jpg", make_recipe(name="Incomplete", incomplete=True, incomplete_reason="cut off"))
    add_scan(run, "d.jpg", make_recipe(name="Skipped already"))
    add_scan(run, "e.jpg", make_recipe(name="Approved already"))
    add_scan(run, "f.jpg", page_type="not_recipe")
    run.save_review("d.jpg", 0, status="skipped")
    run.save_review("e.jpg", 0, status="approved")
    run.save_review("a.jpg", 1, recipe=make_recipe(name="Clean two, edited"))

    resp, raw = client.post("/approve-all", {})
    assert resp.status == 200
    assert json.loads(raw)["approved"] == [{"scan": "a.jpg", "idx": 0}, {"scan": "a.jpg", "idx": 1}]
    assert [e["status"] for e in run.review("a.jpg")] == ["approved", "approved"]
    assert run.review("a.jpg")[1]["edited"] is True
    assert run.review("a.jpg")[0]["edited"] is False
    assert run.review("b.jpg")[0]["status"] == "pending"
    assert run.review("c.jpg")[0]["status"] == "pending"
    assert run.review("d.jpg")[0]["status"] == "skipped"
    assert run.review("e.jpg")[0]["status"] == "approved"

    again = json.loads(client.post("/approve-all", {})[1])
    assert again["approved"] == []


def test_approve_all_needs_the_same_checks(client, two):
    assert client.post("/approve-all", {}, origin=False)[0].status == 403
    assert client.post("/approve-all", {}, token=False)[0].status == 403
    assert two.review("a.jpg")[0]["status"] == "pending"


# ---------------------------------------------------------------- start and stop

def test_busy_port_is_a_plain_error(run):
    server, _ = review.make_server(run)
    try:
        with pytest.raises(store.UserError, match="Could not start"):
            review.make_server(run, port=server.server_address[1])
    finally:
        server.server_close()


def test_serve_prints_url_and_stops_on_ctrl_c(run, monkeypatch):
    opened = []
    monkeypatch.setattr(review.webbrowser, "open", opened.append)

    class Fake:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            opened.append("closed")

    monkeypatch.setattr(review, "make_server", lambda run, port=0: (Fake(), "http://127.0.0.1:1/?t=x"))
    lines = []
    review.serve(run, say=lines.append)
    assert "http://127.0.0.1:1/?t=x" in lines[0]
    assert "saved" in lines[-1] and "`upload`" in lines[-1]
    assert opened == ["http://127.0.0.1:1/?t=x", "closed"]
    opened.clear()
    review.serve(run, open_browser=False, say=lines.append)
    assert opened == ["closed"]


def test_uploaded_recipes_are_marked(run):
    add_scan(run, "a.jpg", make_recipe(), make_recipe(name="Second"))
    record = store.UploadRecord(run, "https://mealie.example.com")
    record.put("a.jpg", 0, id="r1", slug="one", name="One", status="done")
    record.put("a.jpg", 1, id="r2", slug="two", name="Two", status="created")  # unfinished: edits still count
    assert [r["uploaded"] for r in review.build_data(run)["scans"][0]["recipes"]] == [True, False]


def test_a_refused_request_still_gets_its_answer(client, two):
    # Closing while the sent data is unread makes the system drop the connection, and the answer with it
    body = {"scan": "a.jpg", "idx": 0, "status": "approved", "padding": "x" * 900_000}
    for _ in range(20):
        resp, raw = client.post("/save", body, origin="http://evil.example")
        assert resp.status == 403 and b"another site" in raw
    assert two.review("a.jpg")[0]["status"] == "pending"
