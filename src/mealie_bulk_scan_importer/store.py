"""Files on disk: the shared contract between reading, reviewing and uploading.

Everything for one folder of scans lives in FOLDER/_mealie_bulk_import:

  run.json                  tag and cookbook for this folder (required, set by the first extract)
  pages/<scan name>.jpg     upright JPEG copies, made for Claude, the review page and Mealie
  readings/<scan name>.json what Claude read; never edited by the review page
  reviews/<scan name>.json  the person's edits and approve/skip choices
  uploads.json              what was uploaded from this folder, per Mealie address

<scan name> is the full file name with its extension, so card.jpg and card.png never collide.
The scans themselves are never changed.

A reading is the dict described by prompt.SCHEMA plus:
  files   names of the scans it was read from (more than one when scans were joined)
  usage, model, cost
or {"error": "...", "files": [...]} when the request failed,
or {"page_type": "merged", "merged_into": "<scan name>", "recipes": [], "files": [...]} for a scan
whose content was read together with another scan.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

WORK_DIR = "_mealie_bulk_import"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp"}
SCAN_EXT = IMAGE_EXT | {".pdf"}

PENDING, APPROVED, SKIPPED = "pending", "approved", "skipped"
STATUSES = (PENDING, APPROVED, SKIPPED)


class UserError(Exception):
    """A problem the person can fix. The command line prints the message and exits with 1."""


# ---------------------------------------------------------------- small helpers

def read_json(path: Path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise UserError(f"{path} is not valid JSON: {exc}") from None


_write_lock = threading.Lock()


def write_json(path: Path, data) -> None:
    """Write through a temporary file, so an interrupted run never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with _write_lock:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


def natural_key(name: str) -> list:
    """'Recipes 2' before 'Recipes 10'. Text and numbers never get compared to each other."""
    return [(0, int(t), "") if t.isdecimal() else (1, 0, t)
            for t in re.split(r"(\d+)", name.lower().strip()) if t]


def flagged(recipe: dict) -> bool:
    """True when a person should look at this recipe before it is approved."""
    return bool(recipe.get("incomplete") or recipe.get("uncertain"))


# ---------------------------------------------------------------- one folder of scans

@dataclass
class Run:
    folder: Path
    work: Path
    tag: str
    cookbook: str

    # ---- scans
    def scans(self) -> list[Path]:
        files = [p for p in self.folder.iterdir()
                 if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SCAN_EXT]
        return sorted(files, key=lambda p: (natural_key(p.stem), p.name))

    def find_scan(self, name: str) -> Path:
        """Accept a file name, or a name without its extension when only one scan matches."""
        scans = self.scans()
        exact = [p for p in scans if p.name == name]
        matches = exact or [p for p in scans if p.stem == name]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise UserError(f"{name!r} matches {', '.join(p.name for p in matches)}. Use the full file name.")
        raise UserError(f"No scan called {name!r} in {self.folder}")

    # ---- paths
    def page_path(self, scan_name: str) -> Path:
        return self.work / "pages" / f"{scan_name}.jpg"

    def reading_path(self, scan_name: str) -> Path:
        return self.work / "readings" / f"{scan_name}.json"

    def review_path(self, scan_name: str) -> Path:
        return self.work / "reviews" / f"{scan_name}.json"

    @property
    def uploads_path(self) -> Path:
        return self.work / "uploads.json"

    # ---- readings
    def reading(self, scan_name: str) -> dict | None:
        return read_json(self.reading_path(scan_name))

    def save_reading(self, scan_name: str, reading: dict) -> None:
        write_json(self.reading_path(scan_name), reading)

    # ---- reviews
    def review(self, scan_name: str) -> list[dict]:
        """One entry per recipe in the reading: {"status", "recipe", "edited"}.

        "recipe" is the edited version when there is one, otherwise Claude's reading.
        The list lines up with reading["recipes"] by position.
        """
        reading = self.reading(scan_name) or {}
        saved = read_json(self.review_path(scan_name), {"recipes": {}})["recipes"]
        entries = []
        for idx, original in enumerate(reading.get("recipes", [])):
            mine = saved.get(str(idx), {})
            edited = mine.get("recipe")
            entries.append({"status": mine.get("status", PENDING),
                            "recipe": edited if edited is not None else original,
                            "edited": edited is not None})
        return entries

    def save_review(self, scan_name: str, idx: int, *, status: str | None = None,
                    recipe: dict | None = None, reset: bool = False) -> dict:
        """Save a status and/or an edited recipe, and return the new entry.

        reset=True drops the edits (back to Claude's reading) and makes the recipe pending.
        """
        reading = self.reading(scan_name) or {}
        originals = reading.get("recipes", [])
        if not 0 <= idx < len(originals):
            raise UserError(f"{scan_name} has no recipe number {idx}")
        if status is not None and status not in STATUSES:
            raise UserError(f"Unknown status {status!r}")
        path = self.review_path(scan_name)
        with _review_lock:
            data = read_json(path, {"recipes": {}})
            mine = {} if reset else dict(data["recipes"].get(str(idx), {}))
            if recipe is not None:
                mine["recipe"] = clean_recipe(recipe, originals[idx])
            if status is not None:
                mine["status"] = status
            data["recipes"][str(idx)] = mine
            write_json(path, data)
        return self.review(scan_name)[idx]

    def has_review(self, scan_name: str) -> bool:
        return self.review_path(scan_name).exists()

    def drop_review(self, scan_name: str) -> None:
        self.review_path(scan_name).unlink(missing_ok=True)


_review_lock = threading.Lock()


def open_run(folder: str | Path, *, tag: str | None = None, cookbook: str | None = None,
             out: str | Path | None = None, create: bool = False) -> Run:
    """Open a folder of scans. Only `extract` passes create=True.

    The tag is required the first time and fixed afterwards, so reading, review and upload
    can't disagree about it. The cookbook is named after the tag unless a name is given.
    """
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise UserError(f"{folder} is not a folder")
    work = Path(out).expanduser().resolve() if out else folder / WORK_DIR
    path = work / "run.json"
    saved = read_json(path)
    tag = tag.strip() if tag is not None else None
    cookbook = cookbook.strip() if cookbook is not None else None
    if tag == "" or cookbook == "":
        raise UserError("The tag and cookbook names can't be empty.")
    if saved is None:
        if not create:
            raise UserError(f"Nothing has been read from {folder} yet. Run extract first.")
        if not tag:
            raise UserError("This folder is new, so it needs a tag: add --tag \"Name\". Every recipe gets "
                            "the tag, and a Mealie cookbook is made from it.")
        saved = {"version": 1, "tag": tag, "cookbook": cookbook or tag}
        write_json(path, saved)
    for label, given in (("tag", tag), ("cookbook", cookbook)):
        if given is not None and given != saved[label]:
            raise UserError(f"This folder already uses the {label} {saved[label]!r}, not {given!r}. "
                            f"To change it, edit {path} before uploading.")
    return Run(folder=folder, work=work, tag=saved["tag"], cookbook=saved["cookbook"])


# ---------------------------------------------------------------- recipe shape

def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if 0 <= value < 1_000_000 else None  # also drops NaN and infinity


def clean_recipe(data: dict, original: dict) -> dict:
    """Force a recipe from the review page into the same shape Claude returns.

    Empty ingredient, step and note rows are dropped. What Claude flagged (uncertain, incomplete)
    is kept from the original, so a flag can't be lost by an edit.
    """
    if not isinstance(data, dict):
        raise UserError("The recipe is not in the expected form.")
    name = _text(data.get("name"))
    if not name:
        raise UserError("The recipe needs a name.")

    def rows(key: str) -> list:
        value = data.get(key)
        return value if isinstance(value, list) else []

    ingredients = []
    for i in (r for r in rows("ingredients") if isinstance(r, dict)):
        row = {"original_text": _text(i.get("original_text")), "quantity": _number(i.get("quantity")),
               "unit": _text(i.get("unit")) or None, "food": _text(i.get("food")) or None,
               "note": _text(i.get("note")), "section": _text(i.get("section")) or None}
        if row["food"] or row["note"] or row["unit"] or row["quantity"] is not None:
            ingredients.append(row)
    steps = [{"text": _text(s.get("text")), "section": _text(s.get("section")) or None}
             for s in rows("instructions") if isinstance(s, dict) and _text(s.get("text"))]
    return {
        "name": name,
        "description": _text(data.get("description")),
        "source": _text(data.get("source")),
        "servings": _number(data.get("servings")),
        "yield_text": _text(data.get("yield_text")),
        "prep_minutes": _number(data.get("prep_minutes")),
        "cook_minutes": _number(data.get("cook_minutes")),
        "total_minutes": _number(data.get("total_minutes")),
        "ingredients": ingredients,
        "instructions": steps,
        "notes": [_text(n) for n in rows("notes") if _text(n)],
        "uncertain": original["uncertain"],
        "incomplete": original["incomplete"],
        "incomplete_reason": original["incomplete_reason"],
        "missing_part": original["missing_part"],
    }


# ---------------------------------------------------------------- upload records

def normal_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


class UploadRecord:
    """What this tool has put into one Mealie.

    Per folder, uploads.json maps "<scan name>#<recipe number>" to
      {"id", "slug", "name", "status"}
    status is "creating" just before Mealie is asked to make it (id and slug are still null), "created"
    once Mealie has it, and "done" when every detail is in. So an interrupted upload is finished next
    time instead of being skipped.

    Across folders, a second file in the person's home remembers which folder each recipe ID came
    from, so a second folder doesn't mistake this tool's recipes for ones made by hand.
    """

    def __init__(self, run: Run, mealie_url: str, shared_path: Path | None = None):
        self.path = run.uploads_path
        self.folder = str(run.folder)
        self.url = normal_url(mealie_url)
        self.shared_path = shared_path or shared_record_path()

    def get(self, scan_name: str, idx: int) -> dict | None:
        return read_json(self.path, {}).get(self.url, {}).get(f"{scan_name}#{idx}")

    def for_scan(self, scan_name: str) -> list[dict]:
        mine = read_json(self.path, {}).get(self.url, {})
        return [v for k, v in mine.items() if k.rpartition("#")[0] == scan_name]

    def put(self, scan_name: str, idx: int, *, id: str | None, slug: str | None, name: str, status: str) -> None:
        data = read_json(self.path, {})
        data.setdefault(self.url, {})[f"{scan_name}#{idx}"] = {
            "id": id, "slug": slug, "name": name, "status": status}
        write_json(self.path, data)
        shared = read_json(self.shared_path, {})
        folders = shared.setdefault(self.url, {})
        if id and id not in folders:
            folders[id] = self.folder
            write_json(self.shared_path, shared)

    def known_ids(self) -> set[str]:
        """IDs of the recipes this folder has on record, and of those made from other folders.

        A recipe that came from this folder but is missing from its record (the work folder was deleted)
        is left out, so the duplicate check finds it and it isn't uploaded twice.
        """
        folders = read_json(self.shared_path, {}).get(self.url, {})
        ids = {id for id, folder in folders.items() if folder != self.folder}
        return ids | {v["id"] for v in read_json(self.path, {}).get(self.url, {}).values() if v["id"]}


def uploaded_anywhere(run: Run, scan_name: str) -> bool:
    """True when any recipe from this scan is in any Mealie."""
    return any(key.rpartition("#")[0] == scan_name and entry["slug"]
               for per_url in read_json(run.uploads_path, {}).values() for key, entry in per_url.items())


def uploaded_recipes(run: Run) -> set[tuple[str, int]]:
    """(scan name, recipe number) of every recipe that is completely in some Mealie."""
    done = [key.rpartition("#") for per_url in read_json(run.uploads_path, {}).values()
            for key, entry in per_url.items() if entry["status"] == "done"]
    return {(scan, int(idx)) for scan, _, idx in done}


def shared_record_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "mealie-bulk-scan-importer" / "uploaded-ids.json"
