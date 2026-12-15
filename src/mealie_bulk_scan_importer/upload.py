"""Send the approved recipes to Mealie, safely and in a way that can be repeated.

Order of a run: sign in, check everything that could stop it, then the tag, the cookbook and the recipes.
Each recipe is recorded before and after Mealie creates it, and as "done" when every detail is in, so an
interrupted upload is finished next time and never duplicated.
"""

from __future__ import annotations

import difflib
import re
import uuid
from dataclasses import dataclass

from .mealie import Catalog, Mealie, MealieError
from .store import APPROVED, SKIPPED, Run, UploadRecord, UserError


@dataclass
class Result:
    added: int = 0
    resumed: int = 0
    pending: int = 0
    skipped: int = 0
    duplicates: int = 0
    failed: int = 0
    already: int = 0  # approved, and uploaded by an earlier run


@dataclass
class Item:
    scan: str
    idx: int
    recipe: dict
    files: list[str]


class _CheckFailed(Exception):
    """Mealie answered, but what it holds is not what was sent."""


# ---------------------------------------------------------------- what to send

def _collect(run: Run, only: list[str] | None) -> tuple[list[Item], int, int]:
    if only:
        scans = list({p.name: p for p in (run.find_scan(n) for n in only)}.values())
    else:
        scans = run.scans()
    items: list[Item] = []
    pending = skipped = 0
    for scan in scans:
        reading = run.reading(scan.name)
        if not reading or "error" in reading or reading.get("page_type") != "recipe":
            continue
        files = reading.get("files") or [scan.name]
        for idx, entry in enumerate(run.review(scan.name)):
            if entry["status"] == APPROVED:
                items.append(Item(scan.name, idx, entry["recipe"], files))
            elif entry["status"] == SKIPPED:
                skipped += 1
            else:
                pending += 1
    return items, pending, skipped


# ---------------------------------------------------------------- cookbook filters

_QUOTED = r"""(?:"([^"]*)"|'([^']*)')"""
_FILTER = re.compile(
    r"(tags\.(id|name))\s*(IN|CONTAINS\s+ALL|=)\s*(.+)", re.IGNORECASE | re.DOTALL)


def filter_selects(query: str, tag_id: str | None, tag_name: str) -> bool:
    """True when a cookbook filter picks out exactly this one tag (by id or by name)."""
    text = (query or "").strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    found = _FILTER.fullmatch(text)
    if not found:
        return False
    field, operator, rest = found.group(2).lower(), re.sub(r"\s+", " ", found.group(3).upper()), found.group(4).strip()
    pattern = _QUOTED if operator == "=" else rf"[\[(]\s*{_QUOTED}\s*[\])]"
    value = re.fullmatch(pattern, rest)
    if not value:
        return False
    given = value.group(1) if value.group(1) is not None else value.group(2)
    if field == "id":
        return tag_id is not None and given == tag_id
    return given.strip().lower() == tag_name.strip().lower()


# ---------------------------------------------------------------- recipe body for Mealie

def minutes(n) -> str | None:
    if not n:
        return None
    n = int(n)
    hours, mins = divmod(n, 60)
    parts = ([f"{hours} hour{'s' if hours != 1 else ''}"] if hours else []) + \
            ([f"{mins} minute{'s' if mins != 1 else ''}"] if mins else [])
    return " ".join(parts)


def recipe_patch(r: dict, files: list[str], tag: dict, foods: Catalog, units: Catalog) -> dict:
    ingredients, last = [], None
    for i in r["ingredients"]:
        section = i.get("section")
        ingredients.append({
            "quantity": i["quantity"] or 0,
            "unit": units.get(i["unit"]),
            "food": foods.get(i["food"]),
            "note": i["note"],
            "title": section if section and section != last else None,
            "originalText": i["original_text"],
            "referenceId": str(uuid.uuid4()),
        })
        last = section
    steps, last = [], None
    for s in r["instructions"]:
        section = s.get("section")
        steps.append({"text": s["text"], "title": section if section and section != last else ""})
        last = section
    notes = [{"title": "", "text": n} for n in r["notes"]]
    if r["source"]:
        notes.append({"title": "Source", "text": r["source"]})
    notes.append({"title": "Scan", "text": ", ".join(files)})
    return {
        "description": r["description"],
        "recipeServings": r["servings"] or 0,
        "recipeYield": r["yield_text"] or None,
        "prepTime": minutes(r["prep_minutes"]),
        "performTime": minutes(r["cook_minutes"]),
        "totalTime": minutes(r["total_minutes"]),
        "recipeIngredient": ingredients,
        "recipeInstructions": steps,
        "notes": notes,
        "tags": [tag],
        "extras": {"scan_file": files[0]},
    }


def _squash(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


# ---------------------------------------------------------------- the upload

def upload(run: Run, mealie: Mealie, *, dry_run: bool = False, only: list[str] | None = None,
           allow_duplicates: bool = False, record: UploadRecord | None = None, say=print) -> Result:
    items, pending, skipped = _collect(run, only)
    result = Result(pending=pending, skipped=skipped)
    if not items:
        say("No recipes are approved yet, so there is nothing to upload." +
            (f" {pending} still wait for your review." if pending else "") +
            " Run the review command to check them and approve the good ones. Nothing was sent to Mealie.")
        return result
    try:
        _Upload(run, mealie, record or UploadRecord(run, mealie.url), dry_run, allow_duplicates, say,
                result).go(items)
    except MealieError as exc:
        raise UserError(str(exc)) from None
    return result


class _Upload:
    def __init__(self, run, mealie, record, dry_run, allow_duplicates, say, result):
        self.run, self.mealie, self.record = run, mealie, record
        self.dry_run, self.allow_duplicates, self.say, self.result = dry_run, allow_duplicates, say, result
        self.cookbook_address: str | None = None

    def go(self, items: list[Item]) -> None:
        run, mealie, say = self.run, self.mealie, self.say
        known = self.record.known_ids()  # reads uploads.json now, so a damaged file stops us early
        me = mealie.call("GET", "/api/users/self")
        self.group = me.get("groupSlug") or "home"
        note = "  (dry run: nothing is written)" if self.dry_run else ""
        say(f"Signed in to {mealie.url} as {me.get('username')}{note}")

        # Everything that can stop the run is checked before anything is created.
        tag = next((t for t in mealie.all("/api/organizers/tags")
                    if t["name"].strip().lower() == run.tag.lower()), None)
        cookbook = self._find_cookbook(me, tag)
        self.foods = Catalog(mealie, "/api/foods", self.dry_run)
        self.units = Catalog(mealie, "/api/units", self.dry_run)
        listing = mealie.all("/api/recipes")
        self.by_id = {x["id"]: x for x in listing}
        self.by_slug = {x["slug"]: x for x in listing}
        self.existing = {_squash(x["name"]): x for x in listing if x["id"] not in known and x.get("name")}

        self.tag = self._make_tag(tag)
        self._make_cookbook(cookbook)
        for item in items:
            self._recipe(item)
        self._summary()

    # ---- tag and cookbook
    def _find_cookbook(self, me: dict, tag: dict | None) -> dict | None:
        run = self.run
        mine = me.get("householdId")
        same = [c for c in self.mealie.all("/api/households/cookbooks")
                if c["name"].strip().lower() == run.cookbook.lower()
                and not (mine and c.get("householdId") and c["householdId"] != mine)]
        tag_id = tag["id"] if tag else None
        ok = [c for c in same if filter_selects(c.get("queryFilterString", ""), tag_id, run.tag)]
        if same and not ok:
            raise UserError(
                f"A cookbook called {run.cookbook!r} already exists in Mealie, and it does not show only the "
                f"{run.tag!r} tag. This tool never changes an existing cookbook. Choose another cookbook name: "
                f"change \"cookbook\" in {run.work / 'run.json'} and run upload again.")
        return ok[0] if ok else None

    def _make_tag(self, tag: dict | None) -> dict:
        run, say = self.run, self.say
        if tag is not None:
            say(f"Tag {tag['name']!r}: already in Mealie, will be used.")
        elif self.dry_run:
            say(f"Tag {run.tag!r}: would be created.")
            return {"id": None, "name": run.tag, "slug": None}
        else:
            tag = self.mealie.call("POST", "/api/organizers/tags", {"name": run.tag})
            say(f"Tag {run.tag!r}: created.")
        return {k: tag.get(k) for k in ("id", "name", "slug")}

    def _make_cookbook(self, cookbook: dict | None) -> None:
        run, say = self.run, self.say
        if cookbook is not None:
            say(f"Cookbook {cookbook['name']!r}: already in Mealie, will be used as it is.")
        elif self.dry_run:
            say(f"Cookbook {run.cookbook!r}: would be created, showing the {run.tag!r} tag.")
            return
        else:
            cookbook = self.mealie.call("POST", "/api/households/cookbooks", {
                "name": run.cookbook,
                "description": f"Recipes tagged {run.tag}, added by mealie-bulk-scan-importer.",
                "public": False,
                "queryFilterString": f'tags.id IN ["{self.tag["id"]}"]',
            })
            say(f"Cookbook {run.cookbook!r}: created, showing the {run.tag!r} tag.")
        if cookbook.get("slug"):
            self.cookbook_address = f"{self.mealie.url}/g/{self.group}/cookbooks/{cookbook['slug']}"

    # ---- recipes
    def _twin(self, name: str) -> str | None:
        """The hand-made recipe this one duplicates, allowing for a small spelling difference."""
        for key, other in self.existing.items():
            if difflib.SequenceMatcher(None, _squash(name), key).ratio() >= 0.9:
                return other["name"]
        return None

    def _recipe(self, item: Item) -> None:
        say, result = self.say, self.result
        name = item.recipe["name"]
        label = f"{item.scan}: {name}"
        saved = self.record.get(item.scan, item.idx)
        if saved and saved["status"] == "done":
            result.already += 1
            return
        unsure = saved is not None and saved["status"] == "creating"
        if unsure:  # Mealie was asked to make it, but the answer never came
            saved = None
        live = None
        if saved:
            live = self.by_id.get(saved["id"]) or self.by_slug.get(saved["slug"] if not saved["id"] else None)
            if live is None:
                say(f"{label}: it was deleted in Mealie before it was finished. Creating it again.")
        elif not self.allow_duplicates:
            twin = self._twin(name)
            if twin and unsure:
                say(f"CHECK  {label}: the connection broke while this was being created, and Mealie has a recipe "
                    f"called {twin!r}. If that one is empty, delete it in Mealie and run upload again. If it is a "
                    "different recipe, use --allow-duplicates.")
                result.failed += 1
                return
            if twin:
                say(f"skip  {label} (looks like {twin!r}, already in Mealie. "
                    "To upload it anyway, use --allow-duplicates)")
                result.duplicates += 1
                return
        try:
            patch = recipe_patch(item.recipe, item.files, self.tag, self.foods, self.units)
            if self.dry_run:
                say(f"would {'finish' if live else 'add'}  {name}  ({len(patch['recipeIngredient'])} ingredients, "
                    f"{len(patch['recipeInstructions'])} steps)  from {item.scan}")
                self._count(saved)
                return
            self._send(item, saved, live, patch)
        except (MealieError, _CheckFailed, OSError) as exc:
            if isinstance(exc, MealieError) and (exc.status in (401, 403) or exc.connection):
                self._summary()
                raise UserError(f"{exc}\nStopped at {label}. Run upload again to continue where it stopped; "
                                "nothing is uploaded twice.") from None
            say(f"FAILED  {label}: {exc}\n        Run upload again to retry it.")
            result.failed += 1

    def _count(self, saved: dict | None) -> None:
        if saved:
            self.result.resumed += 1
        else:
            self.result.added += 1

    def _send(self, item: Item, saved: dict | None, live: dict | None, patch: dict) -> None:
        mealie, name = self.mealie, item.recipe["name"]
        if live is not None:
            rid, slug = live["id"], live["slug"]
        else:
            self.record.put(item.scan, item.idx, id=None, slug=None, name=name, status="creating")
            slug = mealie.call("POST", "/api/recipes", {"name": name})
            self.record.put(item.scan, item.idx, id=None, slug=slug, name=name, status="created")
            rid = mealie.call("GET", f"/api/recipes/{slug}")["id"]
            self.record.put(item.scan, item.idx, id=rid, slug=slug, name=name, status="created")
        mealie.call("PATCH", f"/api/recipes/{slug}", patch)
        page = self.run.page_path(item.files[0])
        if page.is_file():
            form = {"extension": "jpg", "image": (page.name, page.read_bytes())}
            mealie.call("PUT", f"/api/recipes/{slug}/image", form=form)
        else:
            self.say(f"      note: no page copy for {item.files[0]}, so {name} has no picture.")
        got = mealie.call("GET", f"/api/recipes/{slug}")
        problems = []
        if len(got.get("recipeIngredient") or []) != len(patch["recipeIngredient"]):
            problems.append("the ingredients")
        if len(got.get("recipeInstructions") or []) != len(patch["recipeInstructions"]):
            problems.append("the steps")
        if not any(t.get("id") == self.tag["id"] for t in got.get("tags") or []):
            problems.append("the tag")
        if problems:
            raise _CheckFailed(f"Mealie did not keep {', '.join(problems)} as sent")
        self.record.put(item.scan, item.idx, id=rid, slug=got.get("slug") or slug, name=name, status="done")
        self._count(saved)
        if live is None and got.get("name") != name:
            self.say(f"      note: Mealie already has a recipe with this title, so it named this one {got['name']!r}.")
        self.say(f"{'finished' if saved else 'added'}  {name}  {mealie.url}/g/{self.group}/r/{got.get('slug') or slug}")

    # ---- report
    def _summary(self) -> None:
        r, say, dry = self.result, self.say, self.dry_run
        say("")
        parts = [f"{r.added} {'would be added' if dry else 'added'}"]
        for count, text in ((r.resumed, "finished from an earlier run" if not dry else "would be finished"),
                            (r.already, "already uploaded earlier"),
                            (r.duplicates, "skipped as already in Mealie"),
                            (r.failed, "failed"),
                            (r.pending, "still waiting for review"),
                            (r.skipped, "skipped in review")):
            if count:
                parts.append(f"{count} {text}")
        say("Recipes: " + ", ".join(parts) + ".")
        for label, cat in (("foods", self.foods), ("units", self.units)):
            if cat.created:
                verb = "would be created" if dry else "created"
                say(f"{len(set(cat.created))} new {label} {verb}: {', '.join(sorted(set(cat.created)))}")
        if r.failed:
            say("Run upload again to retry the ones that failed.")
        if self.cookbook_address:
            say(f"Cookbook: {self.cookbook_address}")
