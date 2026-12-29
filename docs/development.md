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
