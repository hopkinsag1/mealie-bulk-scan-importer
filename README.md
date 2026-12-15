# mealie-bulk-scan-importer

This tool imports a folder of scanned recipe cards into Mealie. Claude reads each scan. You check every recipe on a page on your own computer. Only the recipes you approve go to your Mealie.

Mealie's own image import works well for one recipe at a time. This tool is for a whole box of cards. It can:

- take a whole folder at once
- find several recipes on one page
- join a recipe that is split over two scans
- split each ingredient into amount, unit and food
- put one tag and one cookbook on the whole collection

The work has three steps. Each one is safe to run again.

- `extract` reads every scan with Claude and saves what it read.
- `review` opens a page in your browser. You check each recipe next to its scan, then approve or skip it.
- `upload` sends the approved recipes to Mealie, with the tag and a cookbook.

## Before you start

You need:

- `uv`, a Python tool runner, from https://docs.astral.sh/uv/
- A Claude API key from https://platform.claude.com. A claude.ai subscription is not the same thing. The API is billed separately, so you need API access with credit on it.
- A Mealie API token. In Mealie, open your profile, then API Tokens.
- A backup of Mealie. In Mealie, open Settings, then Backups.

Where your data goes:

- Scans are sent to Anthropic so Claude can read them. They go to nobody else.
- Review happens on your own computer. The review page only answers on this computer.
- Only the recipes you approve are sent to your Mealie.

## Set-up

1. Install the tool:

   ```
   uv tool install git+https://github.com/hopkinsag1/mealie-bulk-scan-importer
   ```

2. Create `~/.config/mealie-bulk-scan-importer.env` with these three lines:

   ```
   ANTHROPIC_API_KEY=your Claude API key
   MEALIE_URL=https://your Mealie address
   MEALIE_TOKEN=your Mealie API token
   ```

3. Make the file private (macOS and Linux): `chmod 600 ~/.config/mealie-bulk-scan-importer.env`

Settings already in your environment take priority over the file.

## Using it

This example uses a folder called `~/recipe-scans` and the tag "Grandma Rose".

1. Read the first five scans to try it out:
   `mealie-bulk-scan-importer extract ~/recipe-scans --tag "Grandma Rose" --limit 5`
2. Check those recipes: `mealie-bulk-scan-importer review ~/recipe-scans`. Your browser opens the review page. Approve, skip or correct each recipe, then press Ctrl+C in the terminal.
3. Read the rest with `mealie-bulk-scan-importer extract ~/recipe-scans`, then review the new recipes as in step 2.
4. See what upload would do, without writing anything: `mealie-bulk-scan-importer upload ~/recipe-scans --dry-run`
5. Send the approved recipes: `mealie-bulk-scan-importer upload ~/recipe-scans`

The tag is required the first time you read a folder. The tool saves it, so later runs do not need it. Every recipe from the folder gets that tag.

The tool also makes a cookbook with the same name, showing only that tag. To name it differently, add `--cookbook "Name"` to the first `extract`. If a cookbook with that name already exists and shows only this tag, upload uses it. If it shows something else, upload stops and asks you to pick another name. It never changes a cookbook, tag or recipe that was there before.

Several folders can share one tag. Their recipes then go into the same cookbook.

Ingredients are matched to the foods and units Mealie already has. Missing ones are added. The dry run lists them first. If your Mealie is new, add its standard units first (open `/group/data/units` on your Mealie address and press Seed), so it can write "6 cups" and not "6 cup".

## Fixing things

- **Two recipes have the same title.** Both are uploaded when they come from your scans. Mealie adds a number to the second, such as "Lemon Squares (1)".
- **A reading is wrong.** Fix the recipe on the review page. To have Claude read a scan again, use `extract ~/recipe-scans --redo "03 apple cake front.jpg"`. If you already reviewed that scan, add `--force`. Without it, your review is kept.
- **A card has a front and a back.** Name both scans, in order, so Claude reads them as one page: `extract ~/recipe-scans --together "card front.jpg" "card back.jpg"`. Without `--together`, the tool still tries to join two scans that look like one split recipe. Add `--no-join` to stop that.
- **Upload stopped or failed.** Run `upload` again. It skips recipes it has already finished.
- **Upload skipped a recipe as a duplicate.** Mealie already has a recipe with nearly the same name. To upload it anyway, add `--allow-duplicates`. This applies to every recipe in that run, so do a `--dry-run` first.
- **A recipe is incomplete.** Claude flags a recipe that looks cut off, or that it is unsure about. Flagged recipes are left out of "Approve all without flags". You can still approve one by hand.
- **A recipe is already in Mealie.** Extract will not read that scan again. Change the recipe in Mealie instead.

## Cost

With the default model, Claude Opus 5.5, the sample cards cost about 4 cents a page. A real collection of 119 scans averaged about 6 cents each, and busy pages cost more. These are rough figures. Your bill depends on your scans, so check your usage in the Claude console.

- `--max-cost` sets a limit in dollars (default 10). Once spending reaches it, extract starts no new scans. Scans already being read can finish, so the total can go a little past the limit. Extract prints what it has spent.
- `--model` picks another model, for example `--model claude-sonnet-5-5`. Cheaper models may misread handwriting more often, so check their recipes more carefully. A model the tool does not know the price of also needs `--price-in` and `--price-out` (dollars per million tokens).

## Where files go

Each folder gets a work folder called `_mealie_bulk_import` inside it. It holds `run.json` (the tag and cookbook), `pages/` (upright copies of the scans), `readings/` (what Claude read), `reviews/` (your edits and choices) and `uploads.json` (what this folder has sent to each Mealie).

Your scans are never changed. The tool also keeps a small file of recipe IDs it made, at `~/.local/state/mealie-bulk-scan-importer/uploaded-ids.json` (or under `XDG_STATE_HOME` if you have set it).

Do not delete the work folder until you are finished with the folder. It holds your reviews and the upload record. If it is lost, reading the scans again costs money again, and upload has to fall back on matching recipe names to avoid adding them twice.

## Try it with the samples

The repository has eight made-up sample scans. Copy them before you run anything, so the tool does not write into the repository:

```
git clone https://github.com/hopkinsag1/mealie-bulk-scan-importer
cp -R mealie-bulk-scan-importer/samples/scans ~/sample-scans
mealie-bulk-scan-importer extract ~/sample-scans --tag "Sample" --limit 2
```

Reading the samples uses your Claude API credit too.

## Tested with

Mealie v3.33.0, on macOS. Linux and Windows are covered only by the automatic tests.

## Development

From the repository folder: `uv run pytest` and `uv run ruff check .`

## License

Apache 2.0. See [LICENSE](LICENSE).

This project is not affiliated with Mealie or Anthropic.
