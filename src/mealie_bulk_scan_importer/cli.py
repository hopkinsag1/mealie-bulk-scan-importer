"""Bulk-import scanned recipes into Mealie.

Three steps, each safe to run again:

  extract FOLDER --tag "Name"   Claude reads every scan.
  review  FOLDER                Check, correct, approve or skip each recipe in your browser.
  upload  FOLDER                Send the approved recipes to Mealie, with the tag and a cookbook.

Settings come from the environment or ~/.config/mealie-bulk-scan-importer.env:
ANTHROPIC_API_KEY, MEALIE_URL and MEALIE_TOKEN. Your scans are never changed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from .store import UserError, open_run


def env_file() -> Path:
    return Path.home() / ".config" / "mealie-bulk-scan-importer.env"


def load_env(path: Path) -> None:
    """Fill in settings the environment doesn't have yet, from KEY=VALUE lines. Empty values are ignored."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip().removeprefix("export ")
        if line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if value and not os.environ.get(key):
            os.environ[key] = value


def cmd_extract(args) -> None:
    from .extract import extract

    run = open_run(args.folder, tag=args.tag, cookbook=args.cookbook, out=args.out, create=True)
    extract(run, model=args.model, price_in=args.price_in, price_out=args.price_out, limit=args.limit,
            workers=args.workers, max_cost=args.max_cost, redo=args.redo, together=args.together,
            join=not args.no_join, force=args.force)


def cmd_review(args) -> None:
    from .review import serve

    serve(open_run(args.folder, out=args.out), port=args.port, open_browser=not args.no_browser)


def cmd_upload(args) -> int:
    from .mealie import Mealie
    from .upload import upload

    run = open_run(args.folder, out=args.out)
    missing = [name for name in ("MEALIE_URL", "MEALIE_TOKEN") if not os.environ.get(name)]
    if missing:
        raise UserError(f"{' and '.join(missing)} not set. Put it in {env_file()} or the environment.")
    result = upload(run, Mealie(os.environ["MEALIE_URL"], os.environ["MEALIE_TOKEN"]), dry_run=args.dry_run,
                    only=args.only, allow_duplicates=args.allow_duplicates)
    return 1 if result.failed else 0


def build_parser() -> argparse.ArgumentParser:
    from .extract import DEFAULT_MODEL

    parser = argparse.ArgumentParser(prog="mealie-bulk-scan-importer", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, func, text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        p.add_argument("folder", help="the folder that holds your scans")
        p.add_argument("--out", metavar="DIR", help="work folder (default: FOLDER/_mealie_bulk_import)")
        p.set_defaults(func=func)
        return p

    p = command("extract", cmd_extract, "Read the scans with Claude.")
    p.add_argument("--tag", metavar="NAME", help="tag for every recipe; required the first time for a folder")
    p.add_argument("--cookbook", metavar="NAME", help="name of the Mealie cookbook (default: same as the tag)")
    p.add_argument("--limit", type=int, metavar="N", help="read at most N scans this run")
    p.add_argument("--max-cost", type=float, default=10.0, metavar="USD",
                   help="stop starting new scans after about this much (default: %(default)g)")
    p.add_argument("--model", default=DEFAULT_MODEL, help="Claude model (default: %(default)s)")
    p.add_argument("--price-in", type=float, metavar="USD", help="price per million input tokens, for other models")
    p.add_argument("--price-out", type=float, metavar="USD", help="price per million output tokens, for other models")
    p.add_argument("--workers", type=int, default=4, metavar="N", help="scans read at the same time (default: 4)")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--redo", nargs="+", metavar="SCAN", help="read these scans again")
    which.add_argument("--together", nargs="+", metavar="SCAN", help="read these scans as one page, in this order")
    p.add_argument("--no-join", action="store_true", help="don't join recipes that look split over two scans")
    p.add_argument("--force", action="store_true", help="with --redo or --together: replace a reading you reviewed")

    p = command("review", cmd_review, "Check and approve what was read, in your browser.")
    p.add_argument("--port", type=int, default=0, help="port for the local page (default: any free port)")
    p.add_argument("--no-browser", action="store_true", help="only print the address")

    p = command("upload", cmd_upload, "Send the approved recipes to Mealie.")
    p.add_argument("--dry-run", action="store_true", help="show what would happen and write nothing")
    p.add_argument("--only", nargs="+", metavar="SCAN", help="upload only from these scans")
    p.add_argument("--allow-duplicates", action="store_true",
                   help="upload even when Mealie already has a recipe with nearly the same name")
    return parser


def main(argv: list[str] | None = None) -> None:
    # Recipe names can hold characters an old Windows console can't show.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    load_env(env_file())
    from .mealie import MealieError

    try:
        sys.exit(args.func(args) or 0)
    except (UserError, MealieError) as exc:
        sys.exit(f"Error: {exc}")
    except KeyboardInterrupt:
        sys.exit("Stopped. Run the same command again to continue.")
