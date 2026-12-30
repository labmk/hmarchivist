# Developing HMArchive

## Setup

```
pip install -r requirements.txt -r requirements-dev.txt
timeout 600 python3 -m pytest -q
```

`tests/serve.py` runs the app against the vendored `mock-hmc` for a look in a browser.

## Tests

- Models, Telegram, IMAP and HMC are stand-ins (`tests/fake*.py`, `tests/hmc.py`); every folder and
  document is invented (`tests/fake.py`).
- The suite builds its apps at `/`; the mounted path is CI's live gate.
- A filing measurement on real documents runs in a dev deployment outside the repo; only the
  numbers and the fixes come back.

## Languages

One JSON per language in `hmarchivist/i18n/`; `en.json` is the key list. German says du, Russian
says вы. The board's script reads its words from `<script id="hm-words">`, rendered per page.
A refusal a person reads is raised with a catalogue key (`errors.Invalid(key=...)`).
`tests/test_i18n.py` refuses a missing key, an invented key or a dropped placeholder. The Telegram
bot, the JSON API, the log and the menu labels stay English.

The About help (`web.help_html`, the `help.` keys), `docs/user.md`, `docs/admin.md` and `docs/reference.md` describe the same app; change
them together.

## CI

`.github/workflows/ci.yml` runs on a pull request and on a push to main: version-check, the suite
in `python:3.13-slim`, deploy-check, then contract-check and mount-check, standalone, mounted and as a second install,
against the vendored `mock-hmc`. On main it publishes
the project's registry as `hmarchivist:v<VERSION without dots>`, never overwriting a tag.

## Release

Move `VERSION` on every change (`vendor/hmkit/tools/version-check`), add one line to
`CHANGELOG.md`. The image tag is the version without dots.

## README screenshot

In the app's test environment, install Playwright and its Chromium. With HMKit checked out beside
this repository, run `python3 ../hmkit/tools/readme_shot.py docs/fixtures/readme.py` to replace
`docs/images/main.png` using the local English fixture.

## Native folder and document endpoints

The phone apps draw Folders, Review and the folder page of Move themselves (`shelves.py`), from the same functions as
the web's pages. All of it is a network read: folders are the disk's, and documents are not carried.

- `GET api/hm/folders?path=&order=&person=&kind=&after=&limit=`: the folders in one folder, then its own documents
  page by page. Counts are of documents, right after a move too. The unsorted folder stands apart in `lost`, with how many of its documents Review asks about.
- `GET api/hm/folders/all?document=`: every folder, the five this person moved into last, and the likely one.
- `GET api/hm/review`: at most 30 documents, newest first, each with `likely`, and the texts of new folders.
- `GET api/hm/find?q=`: folders, then names and senders, then words in the text with the line around them.
- `POST api/hm/items/folder`, `about`, `move` and `trash`. They stand under `items/`, where `Idempotency-Key` holds.
- `move` and `trash` do each document by itself and list refusals. `rule` in a move's answer names the senders whose
  active rule leads to that folder: only then is the next document filed there without being asked about.
- `trash` is the app's trash (`clip.py`), as the web's Select. `DELETE api/hm/items/item/<id>` still removes for good.
- `items/<id>/first-page?size=` is the picture; `picture` is null for a file that cannot have one.

## Archive intake tests

Use a fictional folder tree and files to check move detection, duplicate intake and
migration. A move scans by content hash, so verify that a path change keeps the
reading. A resumed copy and a rescan of a returned file must keep the original
document's identity and avoid teaching a new filing rule.

The worker chooses among extraction from the PDF's text layer, local OCR and
gateway vision extraction. If a reader returns broken glyph text, PDFium can
supply a usable fallback. Check that the stable prefix of the extraction prompt
keeps the common kinds and household context separate from document-specific
content.

The bot stores fetched updates and its next offset together. Mailbox polling uses
read-only selection and `BODY.PEEK`. A changed UIDVALIDITY triggers a recent-mail
scan. Verify these boundaries with stand-ins, including a restart and a failed
delivery followed by retry.

## Layout migration checks

The proposal includes only folder names and file metadata for the first three
levels, plus a row for files at the root. Reject unknown paths and invalid folder
names. Keep migration menu node IDs stable across state changes. A mapping for
the root or either of the first two levels applies to files directly there. A
level-three mapping also covers its descendants.

A delta restart detects changes by path and bytes. A changed original replaces
its previous copy, a missing original keeps its copy, and a failed unchanged
item is retried. The finish step checks write access before creating the archive,
opens the resulting ZIP to check its entries and removes the old tree only after
that succeeds.
