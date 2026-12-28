# HMArchive architecture

## Context

- **HMC** installs and runs it, issues the sign-in token, holds its settings, model purposes and
  household people, backs it up, shows its badge and menu, and copies documents to other apps by
  its routing rulesets with this app as the source.
- **People** reach it through HMC's mount, the phone apps, the Telegram bot and their mailboxes.
- **HMC's AI gateway** runs the generative purposes, `text.extract`, `vision.extract` and `text.ask`: the
  app sends a purpose, a job and the input; HMC picks the model, holds the provider keys, climbs to a
  stronger model when an answer is unusable or fails the app's own checks, and meters the call. It also
  turns a document or a prompt into an `embed.text` vector (Ollama or OpenAI), one model, no climbing.
  The app holds no provider key and no provider code; `ocr` runs in the image (PP-OCR, ONNX).
- **Resilio** (or any sync) shares the folder tree with the household's devices; people move files
  there while the app files.

## Building blocks

| Module | Does |
|---|---|
| `main.py` | HTTP surface, JSON API, upload, `ingest`, `events`, `classify`, `file`, menu routes, the contract document |
| `web.py`, `board.py` | Server-rendered pages (Folders `/`, Newest, Review, a search, a document) and the Operations board (`/ops`); work with JavaScript off |
| `bars.py`, `static/bars.*` | The shared header and sections, copied from hmkit unedited (design/maui.md) |
| `tree.py` | The only module that touches the folder tree: scan, index, temp file plus rename |
| `store.py` | Items, placements, rules, the record kept in line with the tree |
| `worker.py` | The reading queue: one item at a time, oldest first |
| `reader.py`, `ocr.py`, `models.py` | Text layer, OCR, model calls through purposes (the gateway client is `hmai.py`) |
| `filing.py`, `notes.py` | Where a document goes and its name; new folders' descriptions |
| `persons.py` | The people documents are about: names found, binding to the household, rename, merge, ignore |
| `layout.py`, `proposal.py`, `migrate.py`, `refile.py` | The layout, a proposed layout, moving an old tree into it, filing again |
| `views.py`, `sync.py` | Documents and rules as a generic client draws them, and the routes a phone reads and writes |
| `widgets.py` | The cards for HMC's widget feed: what waits, what was filed last |
| `carried.py`, `stage.py`, `idempotency.py` | The rules a phone keeps, its staged files, its repeated requests |
| `clip.py` | Cut, copy, paste, delete to the app's trash |
| `routing.py` | Document vectors and `classify` scoring |
| `telegram.py`, `mail.py`, `smtpd.py`, `smbshare.py`, `poller.py` | The bot (wearing `static/bot.jpg`, the icon as a JPG, set once per token), the mailboxes, the mail server a printer sends to and the SMB share's pickup, in the poller process |
| `plugins.py` | The app's own plugin values (`plugin` table): the sealed bot token, the bot's off switch, the mail server's settings |
| `menu.py` | HMC's menu nodes: Migration (one facts node: its steps as `commands`; proposed layout, old folders and copies as its children), Read folders, File again |
| `sso.py`, `hmstate.py`, `runtime.py`, `settings.py` | Token verification; settings and people pulled from HMC |
| `seal.py`, `logscrub.py` | Sealed mailbox passwords; secrets redacted in logs |
| `snapshots.py`, `db.py` | Backup snapshot; SQLite in WAL with numbered migrations |

## Data and storage

- `/data`: `hmarchivist.db`, `inbox/<sha256>` while a document waits, `backups/`, `exports/` (the
  zip of an old tree), `poller.alive`.
- `/archive`: the folder tree. A file lives once, in the tree; the database holds its row
  (relative path, sha256, size, mtime).
- The app never deletes a file it did not put there and never touches dot files or the sync
  tool's own files. It writes by temp file plus rename in the target folder; nothing is overwritten.
- Settings and secrets are held in memory only, from HMC; no secret is in a backup.
- Each area folder holds `.hmarchivist-area` with its id, so a folder renamed on any device is
  found under its new name and rows, rules and templates are rewritten by prefix.

## Intake

Every way in ends in the same `item` row, state `waiting`, file in `/data/inbox`. The same bytes
twice are one item.

| via | From |
|---|---|
| `existing` | a file found in the tree by a scan; indexed (name, path, a PDF's text layer), not read by a model |
| `ingest` | HMC's upload point, as the person; declares `ingest.scan` |
| `ui` | the app's Upload |
| `bot` | the Telegram bot |
| `mail` | an IMAP mailbox, or the mail server a printer sends to |

`ui`, `bot` and `mail` items are reported in `events` so HMC records a receipt and routes them.
An item from an approved chat or a mailbox carries whom it concerns (`item.concerns`) and is added
by the admin who approved the chat or added the mailbox.

## Reading and filing

1. **Text**: a PDF's text layer, else OCR of the first pages or the picture, both sent to
   `text.extract`; only what OCR reads too few words in goes to `vision.extract` as pictures.
   `reader.pdf_text` forgets a font's ToUnicode map keyed by glyph number (the text comes out as a
   cipher) and takes pdfium's text when it holds twice the digits pypdf's does. The
   prompt opens with what every document shares (instructions, kinds, people, top folders) and
   ends with this document's own part, so the model server reuses the opening.
2. **Reading**: kind, title, counterparty, date, person, summary, language. `statement` is only an
   account's bookings or balance; an identity paper is `id` whoever issued it, so a kind rule
   that copies statements to a finance app never carries a passport.
3. **Placement**, first match wins: a counterparty rule; the kind's layout template
   (`{sender}`, `{person}`, `{year}`); a young described folder whose rare words the document
   carries; the folder most of the nearest filed documents share (full-text match); else
   `_Inbox/<year>`. The model's own folder answer places nothing: measured, it was wrong as often
   as right and as sure either way.
4. **Name**: `YYYY-MM-DD Counterparty Title (Person).ext`, unsafe characters removed, length capped
   (`filing.MAX_NAME`), a taken name gets ` 2`.
5. Moved into the tree, state `filed`. An unreadable file is `failed` with the reason and stays in
   the inbox; a failed item is the only badge item.

## People

- The model names whoever a document is about, by name as written, the household's local names
  offered first. `persons.resolve` folds the name (accents, order, titles and one-letter parts
  ignored, any script's letters kept) and finds its `person` row: a known name takes that row's
  local name, a name of an `ignored` row gives no person, a new one becomes a `proposed` row. The
  document is filed under the name at once; nothing waits for HMC.
- `item.person` is the local name as text, so file names and the layout's `{person}` read it. The
  row holds `name`, the folded `key`, the bound household `handle` and the `state`
  (`proposed`, `bound`, `ignored`). Every household person has a bound row, made when HMC's state is
  read; a proposed name that folds to a household display binds to it.
- A rename rewrites, one item at a time, the text, the ` (Old)` in the file name (through
  `store.rename`) and the folder a `{person}` template made (`layout.rename`, or `layout.merge` when
  the target exists), then the learned rules and examples. A step that fails leaves its item as it
  was and is reported. A merge is a rename into the survivor's name followed by deleting the row.
  An ignore drops the name from the items and their files.
- `GET api/hm/work` (a signed-in person) answers the work strip under the toolbar: one bar from the oldest
  waiting or reading item to the newest, and one for the Read folders queue against its batch (the
  `read_batch` row: a queue started while empty starts a new batch, one added to joins it, Stop
  all clears it). Each bar's `href` is `/_hmc/routing/activity`, since what is read feeds routing. Empty when
  nothing is read.
- `GET api/hm/people` and `PUT api/hm/people/<id>` (contract 2.8, the governor's token only) are the
  same operations; the board's Persons fold calls the same functions. An app cannot make a household
  person: **Add to household** is HMC's page. A binding is never dropped when HMC renames a person.
  **Same as** merges a found name into the household person and keeps its folded key in
  `person_alias`, so a later document naming it resolves to that person instead of being proposed again.

## Learning

- Every placement by a person is an example (sender, person, kind, folder). Two consistent
  examples make a learned rule; one never does. A move in the app or on a synced device counts;
  a rename or a move into the unsorted folder teaches nothing.
- The scan (on start and every `scan_minutes`) matches files by sha256: a moved file updates its
  row, a vanished one is `gone`, a new one is indexed. A new file whose bytes match a `gone` row
  brings that row back with its reading (`back` in the scan's result) and teaches nothing. At start,
  a filed item with no reading whose bytes have a `gone` row with one takes that reading, and its
  vector is made again.
- Reading in place: `read_here = 1` is a file a person put into the layout, read where it lies and
  taught as an example; `read_here = 2` is a file asked for from the menu's Read folders (a
  ticked folder's own files or one ticked file, read before or not, or every unread file), read where it lies,
  unchanged name, no example and no learned rule, since the old tree is not a placement to learn
  from. Both drop the item's vector once read, so the next one carries its kind, sender and summary.
- A new folder waits for a description the model proposes and a person accepts; renaming a folder
  asks again.

## Layout and migration

- The layout is a set of areas and, per kind, an area and a sub path template. A fresh archive gets
  it from the first document; an archive with files only on an admin's "Make the layout".
- A migration makes the layout beside the old tree. Each old file is read with its old folder as
  the hint and copied in, after new documents. An old folder may be mapped onto areas or sub
  folders on the board. Unreadable files go to `_Inbox/From old folders/<old folder>`.
- The old folders are every filed item outside the new layout's folder (`migrate.tops`); nothing
  else defines them. HMC's Migration lists each top folder, and a sub folder with a mapping of its
  own, with its files, those waiting, the area folders it goes to and its kind. The list has no
  action: the mapping is edited on the board. The Migration node holds the steps (Make the new
  layout, Start, Pause, Stop, Reset, Destroy, Finish, Delete the zip) as `commands` (contract 2.7),
  by state; the node ids never change with the state.
- A proposed layout (`proposal.py`), before a layout exists: the worker sends `text.ask` the old
  tree's names only (each folder of levels 1 to 3 with its file count, top extensions and five file
  names; deeper folders summed into their level-3 row; the top's own files as `(top)`), one prompt, or
  the top folders first and then one prompt per top folder with the areas fixed. `proposal.check`
  drops a row with an unknown path, `..` or a bad name, adds an area used in a target but not listed
  (free areas only), and refuses an answer with no areas, no map or no row left. The model gives a few
  words per row (`proposal.why`). The prompt asks for the model's own words in `settings.model_language()`
  (the `model_language` override, else the household's `hm/language`, else English). It names the
  household's adults and children by display name with their age (`proposal.people`: a household
  `birth_date`, contract 2.11, under 18 is a child; without one, `sign_in` false is a child, contract
  2.1; `proposal.unborn` counts the missing dates for the Migration card's Birth dates), and a row whose path segment starts a person's first name, or is started by it,
  carries `person: <name>` (`proposal.whose`; a family name or a word two people match names nobody),
  so a parent's folder is not filed under the children. The job keeps
  its phase and call n of m (`proposal_job`), read by Migration's facts and the board's banner, which
  app.js re-reads every 5 s while the model is asked; each step goes to the app's log only. Rows
  (`proposal`) are a child of the Migration facts node (contract 2.10), filtered open or all, each
  with the target as an inline Accept field (accepted, or changed when edited), Skip, and Undo on a
  decided row. The migration group starts with a link back to Operations, and the banner's title
  links to `/_hmc/registry/hmarchivist#menu-migration`. Make the new layout with an accepted row makes the proposal's areas (a
  standard area's name keeps its id and templates) and writes each accepted row into `migration_map`
  (`by` 'proposal'): a level-1 or level-2 row as `<path>/.` (its own files), a level-3 row as `<path>`
  (everything below), the top's files as `/.`. `migrate.direct` copies those files unread, "kept as it
  was", with the folders below the row kept.
- An old file with a folder called `Other` (any case) among its own folders is copied as it is into
  `<layout>/Other/` with the folders below that one: no reading, no person, `filed_by` person. The
  person put it there because it is not worth reading.
- Each copy keeps how long its turn took (`migration.took_ms`). The estimate is the pending files to be
  read times the mean of the read ones plus the pending files only copied times the mean of the copied
  ones, shown once 30 minutes and 20 read files are measured; the banner on the board and HMC's
  Migration facts both show it, with the originals removed.
- Restart (not while running): `reread` is `reset` and a new start, so every file is pending; `delta`
  scans the old tree again and compares each migration row with its original (`unchanged`, `changed` by
  path or bytes, `removed`). A new or changed file becomes pending, a changed one's copy goes to the
  trash first, an unchanged one and one whose original is gone keep their copy, a failed unchanged one
  is tried again. The old files are never touched.
- Finish first checks that the app can write every folder it would remove and the layout's folder it
  lifts; one it cannot write fails the finish with nothing zipped or removed. It then zips every old
  top entry into `/data/exports`, re-opens the zip and tests every CRC, and only then removes the old
  folders. `move_job` keeps its phase (zipping, checking, removing) and step n of m for the banner
  and HMC's Migration node. The zip stays until it is deleted from HMC's menu.
- File again re-runs placement on stored readings with no model call, only for items the app
  placed inside the layout, never against a person's move.

## Routing

The app never copies a document to another app and never calls one. It gives HMC:

- a vector per filed document (`embed.text`: title, sender, kind, summary, then the start of the
  text), table `vector` with the model id; a changed model re-embeds everything;
- `POST api/hm/classify`: one score per ruleset; the basis is the app's own (zero-shot, few-shot
  or combined) unless HMC sends one;
- `GET api/hm/file?uri=`: the original bytes with `X-HM-Sha256`, since HMC stores none;
- an `added` event held back while `embed.text` is on and the document has no vector yet (bounded),
  because HMC scores an item when its event arrives.

`GET api/hm/kinds` (governor's token only) lists every kind of `settings.KINDS` with `suggest`
(`settings.SUGGEST`, shown and never routed) and `route` (the app in table `route`, empty by
default). `?kind=<kind>&after=<id>&limit=<n>` pages the filed items of that kind in id order
(`from`, `sha256`; `next` the last id while more remain; 400 for an unknown kind or bad bounds).
A route is set only on the board, by linking a kind to an app (`POST /ops/link`, `k:<kind>` to
`a:<app>`; one app per kind, a new link replaces the old one) and is stored in `route`, not in an HMC
setting. Each `(kind, app)` row is a kind rule HMC proposes; the copies, and the decision to start
them, are HMC's. An `added` event carries the item's `kind` when it has one; the hold-back
above still applies. The Apps column lists the suggested apps and every routed one; a suggestion is a dashed hint on the node.
HMC posts each kind rule's state to `POST /api/hm/kinds` (contract 2.5) after every read and on a
person's Start or Stop; `route.state` keeps it, reset when a route's app changes, and the link's tone
follows it: Live green, Stopped grey, Trying or unreported dashed amber.

## Telegram and mail

- The poller sidecar runs the bot and the mailboxes in separate loops. The poll loop saves a batch
  of updates as `tg_job` rows plus the next offset in one transaction; a worker runs the jobs, so a
  restart neither loses nor repeats a message. Liveness is `poller.alive`, touched only while the
  loop cycles.
- One bot per app: a second poller of the same bot breaks the first.
- A plugin belongs to the instance (contract 2.12): the household's admin sets it up once in HMC's
  Plugins node, which this app draws and checks (`menu.py`). Values are the app's own rows
  (`plugin`), a secret sealed with `HMARCHIVIST_SEAL_KEY` and write-only.
- The bot token is the sealed `telegram.token`, else the deploy secret. The off switch is `HMARCHIVIST_TELEGRAM_BOT=off` or the stored `telegram.off`; both block
  every call through `telegram.bot_token()` and `Bot.call`, and keep the token.
- A private chat that writes and is not approved is a `tg_chat` row in state `waiting` (at most 20,
  the oldest goes) and is told it waits for the admin; a group is never queued or answered. The
  admin approves it in Plugins with whom it concerns; it then files as the approving admin
  (`added_by`). Answers are one HTML digest per chat once it is quiet, every value escaped.
- Mailboxes are opened read-only (`select(readonly=True)`, `BODY.PEEK`), take new UIDs only, and a
  new mailbox or changed UIDVALIDITY takes only recent mail. Passwords are Fernet-sealed with a key
  derived from `HMARCHIVIST_SEAL_KEY`; an error text is masked before it is kept.
- A mailbox is the household's (`mailbox.owner` is the admin who added it, at most 20), so any
  preset and Other are allowed. Its poll does not stop when its adder leaves HMC's people.
  Outlook is refused: it has no password route.

## SMB share

The host's Samba serves one share, `archivist`, into the data volume's `smb/inbox`; its smbpasswd
backend is `smb/smbpasswd`, a file `smbshare.py` writes. The host keeps no password of its own.

- **The app holds the switch and the password.** The admin sets them in Plugins, SMB share; the
  password is sealed (`smb.password`) for Show password, and the account line carries its NT hash
  (MD4 of UTF-16LE, computed in the module because the image's OpenSSL has no MD4), disabled (`D`)
  while off or without a password. Samba reads the file at each login. The loop rewrites it at
  start, so a lost file or a new deploy key needs no save.
- **Pickup.** Every `TICK` the loop lists the share (hidden files, `~$` lock files and partial
  downloads aside); a PDF, JPEG or PNG unchanged for `STABLE` seconds is filed through `store.add`
  as `smb` by the admin who last saved, for the people the settings name, and deleted. Another
  type stays and is counted on the page. Off, nothing is touched.
- `via` gained `smb` by widening the CHECK in the schema text (migration 25, `db._widen_via`), the
  procedure SQLite documents for a change no stored row can break.

## Mail server

A scanner can send a PDF by mail but cannot sign in anywhere, so the poller process also answers
SMTP (`smtpd.py`, aiosmtpd) on `HMARCHIVIST_SMTP_PORT` (2525; `0` starts none), on a thread and
event loop of its own beside the bot and the mailbox loop. A port already taken is logged and the
rest carries on.

- **TLS ends at the reverse proxy.** The device connects with SSL/TLS to the proxy's `smtps`
  entrypoint, which holds the wildcard certificate the device validates, and passes plain SMTP to
  the pod behind a PROXY protocol header. The app therefore runs AUTH without TLS of its own
  (`auth_require_tls` off), which is only safe because of the next point.
- **No header, no connection.** A connection that does not open with a PROXY header is dropped
  before any greeting (`proxy_protocol_timeout`), so a login cannot be tried, or cross the network
  in clear, on a path that bypasses the proxy. `HMARCHIVIST_SMTP_TRUSTED` (CIDRs, empty is any
  peer) names the peers allowed to send the header; it is the TCP peer that is checked, never the
  address the header claims. A list with no valid network trusts nobody.
- **One account, a sealed password.** The account is `archivist@` HMC's host without its first label
  (`runtime.domain`), or the bare `archivist`; either is the login, and the address is the only
  recipient. The admin sets the password in Settings; it is sealed (`mailserver.password`) so Show
  password can answer it once to the admin filling in a device. Login and password are compared
  in constant time. A wrong login waits before its answer without holding other connections. Off,
  or without a password, every login is 535 and every MAIL 554.
- **A message.** Any sender after the login, the account as the one recipient (550 otherwise, a
  second is 452), a size limit of `mail.MAX_MESSAGE`. Its PDF, JPEG and PNG parts are filed through
  `store.add` as `mail` by the admin who last saved the settings, for the people the settings name
  (everyone when none). The answer is 250 once stored and 451 when storing failed, so the device
  retries; a message with nothing to file is 250 too and counted. The last message is kept as
  `mailserver.last`.
- **No secret in a log.** aiosmtpd logs every client line at INFO, and `AUTH PLAIN` carries the
  password, so its logger is held at WARNING.
- Each login check and each message opens its own SQLite connection.

## The carried copy

A phone keeps the household's rules and works on them without a connection (`carried.py`). Documents stay
a network read: the archive is large, and its originals live in the folder tree.

- `GET api/hm/sync` walks one revision log (`sync_log`). Triggers move it when a value a rule shows changes,
  whichever process writes. A rule's use count is not shown, since every filing changes it.
- Documents have revisions too, for `If-Match`; they are not walked and do not move the cursor.
- Handed-out cursors are kept (`sync_cursor`), and new revisions start above the clock, so after a restore a
  cursor from the lost time answers 410 and the phone reads afresh.
- Every action takes `Idempotency-Key` and `If-Match` (contract §16). A key's answer is kept 30 days.
- A document is added in two steps: the bytes under `api/hm/stage/<uuid>`, then the action naming them. An
  unused stage is kept seven days. The same bytes again are the document already held.
- A folder a person names makes a learned rule theirs, as adding the rule by hand does.

## The phone's folders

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

## Interfaces

- Contract level: `CONTRACT` in `hmarchivist/main.py`. Declares `settings`, `menu`, `views`, `sync`, `ingest`
  with `scan`, `search`, `events`, `badge`, `widgets`, `attention`, `classify`, `file`, `kinds`, `people`, `admin.backup`. The household's
  people come with HMC's settings copy.
- The install's name is its base path (`hmarchivist/mount.py`): `app`, the `apps` entry, `hm://` uris, HMC links and
  browser storage keys use it, so one image serves several installs. Loggers and files on disk keep the product's.
- `attention` (2.14, governor only): each chat waiting for approval (`menu.waiting`), with node
  `plugins/telegram/chats`; HMC shows it in Attention until it is approved or revoked.
- Access: the `apps` claim of HMC's token on every request; none is 403, no token 401, `admin`
  edits the board. HMC's own token (`sub: "hmc"`) alone reaches `events`,
  `classify`, `file`, `kinds`, `people`, the backup and `api/menu`; `X-HM-Actor` is logged, never authority.
- Menu: every node id is always present; a state changes a node's body, not which ids exist.

## Quality rules

- Filing needs nobody; there is no review queue.
- No real folder name, person or counterparty in the repo, a fixture or a screenshot; tests build
  an invented tree.
- Words the server stores or compares (kinds, states, via) stay English; pages show them through
  the catalogue.
- A snapshot uses SQLite's online backup API: a plain copy of a WAL database loses commits.
