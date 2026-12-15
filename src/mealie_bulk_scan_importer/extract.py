"""Read scans with Claude and save one reading per scan (see store.py for the file formats)."""

from __future__ import annotations

import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from . import images, store
from .images import ImageError
from .prompt import SCHEMA, SYSTEM_PROMPT
from .store import Run, UserError


class Model(NamedTuple):
    price_in: float  # dollars per million input tokens
    price_out: float  # dollars per million output tokens
    fallback: bool  # supports server-side fallback


MODELS: dict[str, Model] = {
    "claude-opus-5-5": Model(4.00, 20.00, True),
    "claude-sonnet-5-5": Model(2.00, 10.00, True),
    "claude-haiku-5-5": Model(0.10, 0.50, False),
    "claude-fable-5-2": Model(8.00, 40.00, True),
}
DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
ROTATIONS = (0, 90, 180, 270)


# ---------------------------------------------------------------- prices

def _prices(model: str, price_in: float | None, price_out: float | None) -> tuple[float, float, bool]:
    known = MODELS.get(model)
    if known is None and (price_in is None or price_out is None):
        raise UserError(f"{model!r} is not a model this tool knows the price of. The cost limit needs prices, "
                        "so give both --price-in and --price-out (dollars per million tokens).")
    for label, value in (("price-in", price_in), ("price-out", price_out)):
        if value is not None and value < 0:
            raise UserError(f"--{label} can't be negative.")
    pin = price_in if price_in is not None else known.price_in
    pout = price_out if price_out is not None else known.price_out
    return pin, pout, bool(known and known.fallback)


def _cost(usage: dict, requested: str, prices: tuple[float, float], served: str | None) -> float:
    """Dollars for one request. A different model may answer than the one asked for."""
    if served and served != requested:
        if served in MODELS:
            prices = (MODELS[served].price_in, MODELS[served].price_out)
        else:  # unknown: assume the most expensive
            prices = (max(m.price_in for m in MODELS.values()), max(m.price_out for m in MODELS.values()))
    return usage["input_tokens"] / 1e6 * prices[0] + usage["output_tokens"] / 1e6 * prices[1]


# ---------------------------------------------------------------- one request

@dataclass
class _Outcome:
    group: list[Path]
    reading: dict
    cost: float = 0.0
    fresh: list[Path] = field(default_factory=list)  # scans whose page copy was made just now, not yet upright

    @property
    def failed(self) -> bool:
        return "error" in self.reading


def _page_copy(run: Run, scan: Path) -> tuple[Path | None, bool]:
    """The page copy, and whether it was just made. A copy kept from an earlier good reading is already upright."""
    dest = run.page_path(scan.name)
    earlier = run.reading(scan.name)
    if (dest.exists() and dest.stat().st_mtime >= scan.stat().st_mtime
            and earlier is not None and "error" not in earlier):
        return dest, False
    try:
        images.make_page_copy(scan, dest)
    except ImageError:
        if scan.suffix.lower() == ".pdf":
            return None, False  # the PDF itself can still be sent
        raise
    return dest, True


def _b64(data: bytes) -> str:
    return base64.standard_b64encode(data).decode()


def _prompt_text(count: int, sure: bool) -> str:
    if count == 1:
        return "Read this page."
    if sure:
        return (f"These {count} scans belong together (for example the front and back of one card). "
                "Read them as one page.")
    return (f"These {count} scans sit next to each other in the folder and each seemed to hold part of a "
            "recipe. If they are two parts of one recipe, return it as one complete recipe. If they are "
            "unrelated, return what each holds separately and keep the incomplete flags.")


def _error(group: list[Path], message: str, **extra) -> dict:
    return {"error": message, "files": [s.name for s in group], **extra}


def _read(client, run: Run, group: list[Path], *, model: str, prices: tuple[float, float], fallback: bool,
          sure: bool) -> _Outcome:
    """One request for one page, or for several scans read as one page. Raises UserError for a bad key."""
    import anthropic

    content, fresh = [], []
    try:
        for scan in group:
            copy, made = _page_copy(run, scan)
            if made:
                fresh.append(scan)
            if scan.suffix.lower() == ".pdf":
                block = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                        "data": _b64(scan.read_bytes())}}
            else:
                block = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": _b64(copy.read_bytes())}}
            content.append(block)
    except (ImageError, OSError) as exc:
        _drop_copies(run, fresh)
        return _Outcome(group, _error(group, f"could not prepare the scan: {exc}"))
    content.append({"type": "text", "text": _prompt_text(len(group), sure)})

    kwargs = {
        "model": model,
        "max_tokens": 16000,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": content}],
    }
    if fallback:  # not every model supports this
        kwargs["betas"] = [FALLBACK_BETA]
        kwargs["fallbacks"] = "default"

    def failed(message: str, **extra) -> _Outcome:
        _drop_copies(run, fresh)
        return _Outcome(group, _error(group, message, **extra))

    try:
        response = client.beta.messages.create(**kwargs)
    except anthropic.AuthenticationError:
        raise UserError("Claude rejected the API key. Check ANTHROPIC_API_KEY and run again.") from None
    except anthropic.RateLimitError as exc:
        return failed(f"rate limited: {exc}")
    except anthropic.PermissionDeniedError as exc:
        raise UserError(f"Claude refused access: {exc.message}") from None
    except anthropic.NotFoundError as exc:
        raise UserError(f"Claude could not find the model {model!r}: {exc.message}") from None
    except anthropic.APIStatusError as exc:
        if "credit balance" in str(exc.message).lower():
            raise UserError(f"The Claude account has no credit left: {exc.message}") from None
        return failed(f"API error {exc.status_code}: {exc.message}")
    except anthropic.APIConnectionError as exc:
        return failed(f"connection error: {exc}")
    except TypeError as exc:
        if "authentication" in str(exc).lower() or "api_key" in str(exc).lower():
            raise UserError("No Claude API key found. Set ANTHROPIC_API_KEY and run again.") from None
        return failed(f"unexpected error: {exc}")
    except Exception as exc:
        return failed(f"unexpected error: {type(exc).__name__}: {exc}")

    usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
    served = getattr(response, "model", None) or model
    cost = _cost(usage, model, prices, served)
    extra = {"usage": usage, "model": served, "cost": cost}

    def failed_paid(message: str) -> _Outcome:
        outcome = failed(message, **extra)
        outcome.cost = cost
        return outcome

    if response.stop_reason == "refusal":
        return failed_paid("Claude declined to read this scan (refusal). Try another model with --model.")
    if response.stop_reason == "max_tokens":
        return failed_paid("The reply ran out of room (max_tokens) before the recipe was finished. "
                           "Try another model with --model.")
    if response.stop_reason != "end_turn":
        return failed_paid(f"stopped early: {response.stop_reason}")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        return failed_paid("no text in the response")
    try:
        reading = json.loads(text)
    except json.JSONDecodeError as exc:
        return failed_paid(f"response was not valid JSON: {exc}")
    if not isinstance(reading, dict) or not isinstance(reading.get("recipes"), list) \
            or not isinstance(reading.get("page_type"), str):
        return failed_paid("response was not in the expected form")
    reading.update(extra, files=[s.name for s in group])
    return _Outcome(group, reading, cost, fresh)


def _drop_copies(run: Run, scans: list[Path]) -> None:
    for scan in scans:
        run.page_path(scan.name).unlink(missing_ok=True)


# ---------------------------------------------------------------- saving

def _turn_copies(run: Run, outcome: _Outcome, say) -> None:
    """Turn the new page copies upright. Copies kept from an earlier reading are already upright."""
    turns = outcome.reading.get("rotations")
    if not isinstance(turns, list) or len(turns) != len(outcome.group):
        turns = [0] * len(outcome.group)  # a wrong count can't be trusted for any scan
    for scan, degrees in zip(outcome.group, turns, strict=True):
        if scan not in outcome.fresh or degrees not in ROTATIONS:
            continue
        try:
            images.rotate_page_copy(run.page_path(scan.name), degrees)
        except ImageError as exc:
            say(f"  could not turn {scan.name}: {exc}")
    outcome.reading["rotations"] = [0] * len(outcome.group)  # the copies are upright from here on


def _group_of(run: Run, name: str) -> set[str]:
    """Every scan that shares a reading with this one (itself when it was read alone)."""
    reading = run.reading(name)
    if not reading or "error" in reading:
        return {name}
    if reading.get("page_type") == "merged":
        first = reading.get("merged_into", name)
        head = run.reading(first)
        members = set(head.get("files", [])) if head and "error" not in head else set()
        return members | {name, first}
    return set(reading.get("files", [])) | {name}


def _save_reading(run: Run, outcome: _Outcome, orphaned: set[str]) -> None:
    """Save a good reading for the group. Scans that shared an older reading with them go back to unread."""
    names = [s.name for s in outcome.group]
    old: set[str] = set()
    for name in names:
        old |= _group_of(run, name)
    run.save_reading(names[0], outcome.reading)
    for extra in names[1:]:
        run.save_reading(extra, {"page_type": "merged", "merged_into": names[0], "recipes": [], "files": [extra]})
    for name in old - set(names):
        run.reading_path(name).unlink(missing_ok=True)
        orphaned.add(name)
    for name in old | set(names):
        run.drop_review(name)  # only reachable with force: the checks ran before any request


def _keep_or_store_error(run: Run, outcome: _Outcome) -> None:
    """A failed single read is stored, unless it would overwrite a good earlier reading."""
    if len(outcome.group) != 1:
        return
    name = outcome.group[0].name
    earlier = run.reading(name)
    if earlier is None or "error" in earlier:
        run.save_reading(name, outcome.reading)


# ---------------------------------------------------------------- choosing what to read

def _needs_reading(run: Run, scan: Path) -> bool:
    reading = run.reading(scan.name)
    return reading is None or "error" in reading


def _check_protected(run: Run, scans: list[Path], force: bool) -> None:
    """Refuse to replace readings that hold uploaded recipes or a person's review."""
    names: set[str] = set()
    for scan in scans:
        names |= _group_of(run, scan.name)
    uploaded = sorted(n for n in names if store.uploaded_anywhere(run, n))
    if uploaded:
        raise UserError(f"{', '.join(uploaded)} already uploaded to Mealie, and the recipe numbers are tied to "
                        "Mealie, so they can't be read again here. Fix those recipes in Mealie instead.")
    reviewed = sorted(n for n in names if run.has_review(n))
    if reviewed and not force:
        raise UserError(f"{', '.join(reviewed)} already {'has' if len(reviewed) == 1 else 'have'} a review, "
                        "and reading again would drop it. Add --force to read again and drop the review "
                        "once the new reading succeeds.")


def split_pairs(run: Run) -> list[list[Path]]:
    """Neighbouring scans where one recipe stops and the next starts mid-recipe."""
    def missing(scan: Path) -> set[str]:
        reading = run.reading(scan.name)
        if (not reading or "error" in reading or len(reading.get("files", [])) > 1 or reading.get("join_tried")
                or run.has_review(scan.name) or store.uploaded_anywhere(run, scan.name)):
            return set()
        return {r["missing_part"] for r in reading.get("recipes", []) if r.get("incomplete")}

    scans = run.scans()
    pairs, used = [], set()
    for a, b in zip(scans, scans[1:], strict=False):
        if a in used:
            continue
        ma, mb = missing(a), missing(b)
        if ma & {"end", "unknown"} and mb & {"beginning", "unknown"}:
            pairs.append([a, b])
        elif ma & {"beginning"} and mb & {"end"}:  # the back of the card was scanned first
            pairs.append([b, a])
        else:
            continue
        used.update((a, b))
    return pairs


def _join_worked(joined: dict, singles: list[dict]) -> bool:
    recipes = joined.get("recipes", [])
    before = sum(len(s.get("recipes", [])) for s in singles)
    return (joined.get("page_type") == "recipe" and bool(recipes)
            and not any(r.get("incomplete") for r in recipes) and len(recipes) < before)


def _describe(reading: dict) -> str:
    if "error" in reading:
        return "ERROR " + reading["error"]
    if reading["page_type"] == "recipe":
        return "; ".join(r["name"] + (" (incomplete)" if r.get("incomplete") else "") for r in reading["recipes"])
    return f"({reading['page_type']}) {reading.get('page_note', '')[:80]}"


# ---------------------------------------------------------------- the whole run

def _positive(label: str, value) -> None:
    if value is not None and not value > 0:
        raise UserError(f"{label} must be more than zero.")


def extract(run: Run, *, model: str = DEFAULT_MODEL, price_in: float | None = None, price_out: float | None = None,
            limit: int | None = None, workers: int = 4, max_cost: float = 10.0, redo: list[str] | None = None,
            together: list[str] | None = None, join: bool = True, force: bool = False, client=None,
            say=print) -> float:
    """Read every scan that has no good reading yet, or only the ones named. Returns the dollars spent."""
    _positive("--limit", limit)
    _positive("--workers", workers)
    _positive("--max-cost", max_cost)
    pin, pout, fallback = _prices(model, price_in, price_out)

    scans = run.scans()
    if together and redo:
        raise UserError("Use --redo or --together, not both.")
    group = [run.find_scan(n) for n in together] if together else []
    if together and len({s.name for s in group}) < 2:
        raise UserError("--together needs at least two different scans.")
    redo_scans = [run.find_scan(n) for n in redo or []]
    _check_protected(run, group or redo_scans, force)

    redo_names = {s.name for s in redo_scans}
    if group:
        jobs = [group]
    else:
        jobs = [[s] for s in scans if (s.name in redo_names if redo_names else _needs_reading(run, s))]
        if limit:
            jobs = jobs[:limit]

    say(f"{len(scans)} scans in {run.folder}; reading {len(jobs)} now.")

    state = {"spent": 0.0, "fatal": None, "announced": False}
    lock = threading.Lock()
    stop = threading.Event()
    orphaned: set[str] = set()
    made = [client]

    def get_client():
        if made[0] is None:
            import anthropic

            try:
                made[0] = anthropic.Anthropic()
            except anthropic.AnthropicError as exc:
                raise UserError(f"Could not start the Claude client: {exc}") from None
        return made[0]

    def work(batch_group: list[Path], sure: bool) -> _Outcome | None:
        if stop.is_set():
            return None
        try:
            outcome = _read(made[0], run, batch_group, model=model, prices=(pin, pout), fallback=fallback,
                            sure=sure)
        except UserError as exc:  # a rejected or missing key: every other scan would fail the same way
            with lock:
                state["fatal"] = state["fatal"] or str(exc)
            stop.set()
            return None
        with lock:
            state["spent"] += outcome.cost
            if state["spent"] >= max_cost:
                stop.set()
        return outcome

    def run_batch(batch: list[list[Path]], label: str, sure: bool, handle) -> None:
        if not batch:
            return
        get_client()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(work, g, sure) for g in batch]
            for n, future in enumerate(as_completed(futures), 1):
                outcome = future.result()
                if outcome is None:
                    continue
                handle(outcome)
                say(f"[{label} {n}/{len(batch)}] {' + '.join(s.name for s in outcome.group)}: "
                    f"{_describe(outcome.reading)}   ${state['spent']:.2f} so far")
                if stop.is_set() and not state["fatal"] and not state["announced"]:
                    state["announced"] = True
                    say(f"Reached the ${max_cost:.2f} limit; stopping. Run again to continue.")
        if state["fatal"]:
            raise UserError(state["fatal"])

    def handle_read(outcome: _Outcome) -> None:
        if outcome.failed:
            _keep_or_store_error(run, outcome)
            return
        _turn_copies(run, outcome, say)
        _save_reading(run, outcome, orphaned)

    run_batch(jobs, "read", bool(together), handle_read)

    if orphaned and not stop.is_set():  # scans whose shared reading was dissolved are read again now
        again = [[s] for s in scans if s.name in orphaned and _needs_reading(run, s)]
        if limit:
            again = again[:max(limit - len(jobs), 0)]
        run_batch(again, "reread", False, handle_read)

    if join and not together and not stop.is_set():
        pairs = split_pairs(run)
        if pairs:
            say("1 recipe looks split across two scans; reading the pair together." if len(pairs) == 1 else
                f"{len(pairs)} recipes look split across two scans; reading each pair together.")

            def handle_join(outcome: _Outcome) -> None:
                names = [s.name for s in outcome.group]
                if outcome.failed:
                    return  # keep the two single readings; the pair is tried again next run
                singles = [run.reading(n) for n in names]
                _turn_copies(run, outcome, say)
                if _join_worked(outcome.reading, singles):
                    _save_reading(run, outcome, orphaned)
                    return
                for name, single in zip(names, singles, strict=True):
                    run.save_reading(name, {**single, "join_tried": True})  # don't try this pair again
                outcome.reading = _error(outcome.group, "still two separate or incomplete recipes; kept as read")

            run_batch(pairs, "join", False, handle_join)

    say(f"Done. About ${state['spent']:.2f} spent this run. Next: mealie-bulk-scan-importer review {run.folder}")
    return state["spent"]
