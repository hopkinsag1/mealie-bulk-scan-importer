"""Talking to Mealie: a small HTTP client and lookups of foods and units."""

from __future__ import annotations

import http.client
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .store import UserError


class MealieError(Exception):
    """A failed call to Mealie.

    status is the HTTP status when there was a reply, otherwise None.
    connection is True when no usable reply came at all (refused, dropped, timed out).
    """

    def __init__(self, message: str, status: int | None = None, connection: bool = False):
        super().__init__(message)
        self.status = status
        self.connection = connection


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Stop at a redirect. Following one could send the token elsewhere, and turns a POST into a GET."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = urllib.parse.urlsplit(newurl)
        raise MealieError(f"Mealie's address redirects to {new.scheme}://{new.netloc}. Nothing was sent there. If that "
                          "is your Mealie, use it as MEALIE_URL. If it is a login page, use an address that "
                          "reaches Mealie directly.", status=code)


class Mealie:
    timeout = 120

    def __init__(self, url: str, token: str):
        url = (url or "").strip()
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise UserError(f"The Mealie address must start with http:// or https:// (got {url!r}).")
        token = (token or "").strip()
        if not token or not token.isascii() or re.search(r"[\x00-\x1f\x7f]", token):
            raise UserError("The Mealie API token is empty or has characters that cannot be in a token. "
                            "Copy it again from your Mealie profile page.")
        self.url, self.token = url.rstrip("/"), token
        try:
            import certifi
            self.ssl = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            self.ssl = ssl.create_default_context()
        self._opener = urllib.request.build_opener(_NoRedirects, urllib.request.HTTPSHandler(context=self.ssl))

    def _clean(self, text: str) -> str:
        return text.replace(self.token, "***")

    def call(self, method: str, path: str, body=None, form: dict | None = None):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif form is not None:
            boundary = uuid.uuid4().hex
            parts = []
            for name, value in form.items():
                if isinstance(value, tuple):
                    filename, blob = value
                    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                                  f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'
                                  ).encode() + blob + b"\r\n")
                else:
                    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
                                  f"\r\n\r\n{value}\r\n").encode())
            data = b"".join(parts) + f"--{boundary}--\r\n".encode()
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        where = path.split("?")[0]
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw, status = resp.read(), resp.status
        except MealieError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(method, where, exc) from None
        except TimeoutError:
            raise MealieError(f"Mealie did not answer in time ({method} {where}).", connection=True) from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise MealieError(f"Mealie did not answer in time ({method} {where}).",
                                  connection=True) from None
            if isinstance(exc.reason, ssl.SSLError):
                raise MealieError(f"Could not make a secure connection to {self.url}: "
                                  f"{self._clean(str(exc.reason))}", connection=True) from None
            raise MealieError(f"Could not reach Mealie at {self.url}: {self._clean(str(exc.reason))}",
                              connection=True) from None
        except (OSError, http.client.HTTPException) as exc:
            raise MealieError(f"The connection to Mealie broke ({method} {where}): "
                              f"{self._clean(str(exc) or type(exc).__name__)}", connection=True) from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise MealieError(
                f"Mealie sent a reply that is not JSON ({method} {where}). This is often a login or error page "
                f"from a proxy in front of Mealie. Check that {self.url} is the address of Mealie itself.",
                status=status) from None

    def _http_error(self, method: str, where: str, exc: urllib.error.HTTPError) -> MealieError:
        code = exc.code
        if code == 401:
            return MealieError("Mealie rejected the API token (401). Check that the token is right, "
                               "and that it has not been deleted in Mealie.", status=code)
        if code == 403:
            return MealieError(f"Mealie refused this request (403, {method} {where}). "
                               "The token's user may not be allowed to do this.", status=code)
        text = exc.read().decode("utf-8", errors="replace")
        detail = ""
        if not text.lstrip().startswith("<"):
            try:
                found = json.loads(text).get("detail", text)
            except (ValueError, AttributeError):
                found = text
            detail = self._clean(found if isinstance(found, str) else json.dumps(found))[:300]
        message = f"Mealie {method} {where} failed with status {code}"
        return MealieError(message + (f": {detail}" if detail else "."), status=code)

    def all(self, path: str) -> list[dict]:
        reply = self.call("GET", f"{path}?page=1&perPage=-1")
        if not isinstance(reply, dict) or not isinstance(reply.get("items"), list):
            raise MealieError(f"Mealie's list at {path} is not in the expected form.")
        return reply["items"]


def keys(name: str) -> set[str]:
    """Spellings that should count as the same food or unit: case, dots, simple plurals."""
    base = re.sub(r"\s+", " ", name.lower().replace(".", "").strip())
    found = {base}
    if base.endswith("ies"):
        found.add(base[:-3] + "y")
    if base.endswith("es"):
        found.add(base[:-2])
    if base.endswith("s"):
        found.add(base[:-1])
    return found


class Catalog:
    """Mealie's foods or units, looked up by any known spelling; missing ones are created."""

    def __init__(self, mealie: Mealie, path: str, dry_run: bool):
        self.mealie, self.path, self.dry_run = mealie, path, dry_run
        self.index: dict[str, dict] = {}
        self.created: list[str] = []
        for item in mealie.all(path):
            self.add(item)

    def add(self, item: dict) -> None:
        names = [item.get("name"), item.get("pluralName"), item.get("abbreviation"),
                 item.get("pluralAbbreviation")]
        names += [a.get("name") for a in item.get("aliases") or []]
        for n in names:
            if n:
                for k in keys(n):
                    self.index.setdefault(k, item)

    def get(self, name: str | None) -> dict | None:
        if not name or not name.strip():
            return None
        for k in keys(name):
            if k in self.index:
                return self.index[k]
        self.created.append(name.strip())
        if self.dry_run:
            item = {"id": None, "name": name.strip()}
        else:
            item = self.mealie.call("POST", self.path, {"name": name.strip()})
        self.add(item)
        return item
