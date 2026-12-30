# Changelog

One section per release, newest first; majors 1 and 0 are in the `the archive` repo.

## Documentation (2.35.9)

- Summarize how intake, filing and migration work and move client and testing details to the developer guide.

## Documentation (2.35.8)

- Find upload, search, filing and import configuration instructions by task.

## Invented English document examples (2.35.7)

- The README shows fictional documents and their folders, with a reproducible local fixture.

## Neutral examples (2.35.6)

- Comments explain the filing rules with neutral examples.

## What others can do (2.35.5)

- `CONTRIBUTING.md` says what anyone can do with the project and how a change gets in.

## Neutral documentation (2.35.4)

- The documentation says in neutral words what the app is and does.

## The AI declaration (2.35.3)

- `AI-DECLARATION.md` says what a human does and what AI does: requirements, development, testing.

## Third-party notices (2.35.2)

- `THIRD-PARTY.md` lists every package, program, font, model and data set of others, with its licence; the image carries it.

## The guides are split by task (2.35.1)

- The user guide holds everyday tasks only, one task per heading, with numbered steps.
- A new administrator guide holds Plugins, the board, copies to other apps and migration.
- A new reference holds words, limits, the filing order and the migration rules.
- The README has a picture, its limits and a plain install line. Security and contributing notes are added.
- House addresses and names leave the docs, comments and tests. Behaviour is unchanged.

## Folders and Review for the phone apps (2.35.0)

- The phone apps can read one folder page by page, what Review asks, and a search over folders, names and text.
- They choose a folder from a list: the likely one, the ones a person used last, then all of them.
- Move and delete take several documents; one refusal does not stop the rest. Deleted ones stay in the trash for 30 days.
- After a move the answer says when the sender's next document goes there by itself.
- Review's cards fit a phone's width, and a file without a first page shows no broken picture.

## Folders, Newest and Review (2.34.0)

- The archive can be looked through on the web again: Folders as they lie on the disk, Newest by arrival or by date.
- Review lists what the archive was not sure about, each with the likeliest folder as one button. An answer teaches it.
- A search finds folders, then names and senders, then the words inside documents, with the line they stand in.
- Several documents are selected and moved or deleted together; one can be sent to another archive.
- A document shows its first page and what it was read as. On a wide window it opens beside the list.
- Upload, New folder, Rules and Operations are in Tools. Operations is at `/ops`.

## The app is called HMArchive (2.33.5)

- HMArchivist becomes HMArchive on every page, in HMC and in the phone apps. A shorter name keeps its size in a phone's bar.
- Its address, files and links stay `hmarchivist`; a name typed in HMC stays as typed.

## Migration is one page in HMC's menu (2.33.4)

- Migration opens to its state and its buttons, with Proposed layout, Old folders and Latest copies below them.
- Go to Operations is the row under Migration.

## The text reader reports nothing (2.33.3)

- The library that runs the text models no longer sends usage events to its maker. No document was in them.

## Waiting its turn for a local model (2.33.2)

- When the local AI works for another app, this app waits its turn instead of trying a stronger model.

## Documents whose text came out as a cipher (2.33.1)

- A PDF with a wrong character map (Deutsche Bank statements) is read and searched by its real text.
- A PDF whose digits one reader loses (VR-Bank statements) is read with the other.

## A document can go to another archive (2.33.0)

- Send to on a document's page, when HMC runs a second archive: it is offered there as a copy.

## The archive on the home screen (2.32.0)

- Two widget cards for HMC: what waits to be checked, and the last five documents filed.
- Document names are `private`: hidden on a lock screen, never sent to a TV.

## Rules on the phone, with or without a connection (2.31.0)

- The HM phone app lists documents and rules, and searches, moves, renames, reads again and deletes documents.
- The phone keeps the household's rules and works on them without a connection.
- A document added without a connection is sent when it returns, once, and never twice.
- A change made on a phone to something that moved meanwhile is refused with what is there now.
- Contract 2.25: `views`, `sync` of rules, staged files, `Idempotency-Key` and `If-Match` on every action.

## The app names itself from its base path (2.30.2)

- A second install under `/hmarchivist2` is its own app to HMC: name, grants, uris, links and browser storage.
- `HMARCHIVIST_DISPLAY_NAME` is the name people see for this install.
- Contract 2.24, vendored hmkit 7.38.1.

## Document vectors through HMC's gateway (2.30.1)

- `embed.text` calls HMC's gateway; the app holds no OpenAI key (contract 2.21).

## AI through HMC's gateway (2.30.0)

- Reading, folder descriptions and the layout proposal call HMC's AI gateway; HMC picks the model and meters it.
- An answer that fails the layout's checks climbs to a stronger model in HMC.
- The Anthropic and Google key settings and the provider request code are gone; the OpenAI key stays for vectors.
- Contract 2.20, vendored hmkit 7.29.0.

## Operations board: folder links to apps, red frames, filter (2.29.0)

- A filed kind's app link starts at its folder; removing it unroutes the folder's kinds.
- A kind with no folder has a red frame.
- Rows order for the fewest crossings; Filter on the Rules line (hmkit 7.27.0).

## Numbers found however typed; search answers up to 500 (2.28.3)

- Search finds an IBAN typed in one piece or in blocks of four.
- `search` answers up to 500 rows, for HMC Activity's File content filter.

## Work bars open HMC's Activity (2.28.2)

- Tapping a reading bar opens Routing's Activity view in HMC.

## Read folders works in a live archive again (2.28.1)

- The Read folders batch has its own table; a live archive has no settings table.

## Reading bars link to Routing; Same as sticks (2.28.0)

- Read folders' queue has its own bar under the toolbar.
- Each reading bar opens HMC's Routing page.
- A name joined by Same as is never proposed again.
- hm-bar from hmkit 7.24.0.

## Read folders shows the whole archive (2.27.0)

- Read folders' tree holds every folder and file, read or not.
- A single file can be ticked; a file read before is read again.
- The button is Read, with Read all and Stop all beside it.
- Read all includes unread files at the archive's top level.
- Stop all takes back every queued file, re-reads included.

## A scan from the share can be deleted (2.26.2)

- A document that came in through the SMB share is the app's own and can be deleted in the app.

## A passport is never a statement (2.26.1)

- The reading names `statement` as an account's bookings and `id` as any identity paper.
- A passport or residence permit is `id`, so the statements rule no longer copies it to hmfin.

## The bot wears the app's icon (2.26.0)

- The Telegram bot's profile photo is HMArchivist's icon.
- Set when a token is first seen: at enroll, and for a bot connected before.
- Once per token and photo; a refusal is logged and tried at the next start.

## Read folders: the tree alone (2.25.0)

- The folder list is gone; Choose folders' tree is the one way to choose.
- A ticked folder reads its own files; its sub folders are ticks of their own.
- Read folders shows folders and files waiting, and what is queued.
- The icon's holder line is red.
- Contract 2.17, vendored hmkit 7.23.0.

## Read folders: a tree to tick (2.24.0)

- Choose folders offers every folder with something to read, at any depth.
- Each folder shows how many files under it wait to be read.
- A ticked folder is read with everything under it.
- Contract 2.16, vendored hmkit 7.22.0.

## Reading with Claude or Gemini (2.23.0)

- Reading, scans and layout proposals take an Anthropic or Google model.
- Each cloud model calls with its own household key from HMC.
- Document vectors stay on Ollama or OpenAI.
- Contract 2.15, vendored hmkit 7.21.0.

## A waiting Telegram chat shows in HMC's Attention (2.22.0)

- Contract 2.14: `attention` lists each chat waiting for approval.
- HMC's Attention links it to Plugins, Telegram, Chats.
- Vendored hmkit 7.20.0.

## Plugin pages fill in place (2.21.0)

- Contract 2.13: mail server and SMB share settings drawn open, button Save.
- The Telegram bot token setting (moved to Plugins) is gone.
- The bot token is Plugins' sealed one, else the deploy secret.

## An SMB share for scans (2.20.0)

- Plugins, SMB share: a network folder `\\scan.<domain>\archivist` on the home network; each
  PDF, JPEG or PNG saved there is filed once complete and removed from the folder.
- One page: state, the folder, the user `archivist`, whom it concerns, what is waiting and the last
  pickup, with Settings and Show password as for the mail server.
- The host's Samba serves it; the app writes its account file, so the switch and the password are
  the app's.
- Documents from the share are marked as coming from the SMB share.

## One page and one account for the mail server (2.19.0)

- The Mail server is one page under Plugins: its state, the SMTP server, the account and the last
  message, with Settings and Show password; no State and Settings sub-menus.
- The account is `archivist@` the household's domain: user name, sender and recipient at once.
- The admin sets the password and can show it again; it is sealed, no longer a one-time hash.
- The SMTP server name defaults to `scan.` and the household's domain.
- Login, port and allowed-sender settings are gone; any sender may mail after the login.

## A mail server for the scanner (2.18.0)

- Plugins, Mail server: a printer sends its scans by mail to the archive, which files each PDF or
  picture like any other mail, for the people the admin ticked.
- State shows whether it is on, the host, port and login for the device and the last message;
  Settings turn it on and set host, port, login, an optional allowed sender and whom it concerns.
- New password makes the password and shows it once; only its scrypt hash is kept, and the old
  password stops working.
- The poller answers SMTP on port 2525 behind the reverse proxy: TLS ends there and a connection
  without the PROXY protocol header is dropped. `HMARCHIVIST_SMTP_PORT` and
  `HMARCHIVIST_SMTP_TRUSTED` set the port and the peers allowed to send the header.

## Plugins in the app's menu (2.17.0)

- HMC's page of the app has a Plugins node: the folder tree, Telegram and Mail are set up once for
  the household by its admin, each saying whom its documents concern.
- Telegram: the bot token is stored sealed in the app (empty keeps it) with an off switch that keeps
  it; a chat that wrote waits, and the admin approves it, changes whom it concerns or revokes it.
- Mail: add, check now, edit (an empty field keeps what is stored) and remove, with any provider
  and Other; a mailbox goes on when the admin who added it leaves.
- Account keeps HMC's account only: no Telegram link, no mailbox forms.
- An existing Telegram link becomes an approved chat; a token HMC held as a setting is read once
  into Plugins.
- Declares contract 2.12; hmkit's tools and spec are pinned at the release that defines it.

## Reading progress under the toolbar (2.16.0)

- A bar under the toolbar shows "Reading documents" with how many of the current batch are read.
- The bar appears while documents wait or are being read and leaves when the batch is done.
- `GET api/hm/work` answers the bar, to any signed-in person.

## Proposed layout plan retired (2.15.2)

- The proposed-layout plan is finished; its doc left the repo.

## Finish checks write access first and shows its progress (2.15.1)

- Finish refuses before the zip when a folder it would remove is not writable.
- Banner and HMC's Migration show zipping file n of m, checking, removing.
- The board banner updates by itself while Finish runs.

## Household birth dates in the proposed layout (2.15.0)

- Declares contract 2.11 `profile: ["birth_date"]`; household entries carry birth dates.
- A birth date decides adult or child (under 18); sign-in only when unset.
- The model sees each person's age beside their name.
- Migration card: Birth dates says how many are missing before Propose layout.
- Vendored hmkit 7.16.0.

## The proposed layout knows the household (2.14.1)

- The model is told the household's adults and children (HMC's sign-in flag).
- A row whose folder starts a first name says whose it is.
- A parent's folders no longer go under the children's area.

## Proposed layout in the Migration card (2.14.0)

- Proposed layout sits in the Migration card under a line, one row per folder.
- The target is an editable field; Accept saves what it says. Change is gone.
- Skip and Undo on the row's right; Open and All filters.
- The model writes areas and reasons in the household language, or the chosen one.
- New setting: The model's language.
- Proposal log removed; its steps go to the app's log.
- The board banner's Migration title opens HMC's Migration; Go to Operations leads back.
- Declares contract 2.10.

## Proposal progress (2.13.0)

- Migration says the proposal's step and time; the board banner shows a live bar of calls.
- **Proposal log** in HMC's Migration lists each step, call times, areas and dropped folders.
- Each proposed row carries the model's few words on why.
- A wrongly placed row is dropped alone; an unlisted area the model used is added.

## Proposed layout (2.12.0)

- **Propose layout** in HMC's Migration asks `text.ask` for a layout from the old folder names, never contents.
- **Proposed layout** lists each old folder of three levels with its target: Accept, Change, Skip, Accept all.
- Make the new layout uses the proposal's areas once a row is accepted.
- An accepted folder's files are copied without reading, keeping their sub folders.
- The board's banner names Propose layout while no layout exists.

## Menu in HMC again, smaller Resume (2.11.2)

- The app's menu answers at once: the restart plan reads the filed items once, not per copy.
- HMC drew no Migration menu: the 12 s answer passed its 5 s limit.
- The board's banner shows Start or Resume beside Restart migration, normal size.
- Vendored hmkit 7.12.1 `primitives.css`: drill-in pages open under the bar.

## Plan archived (2.11.1)

- The finished people and migration plan moved to `the archive`.

## Restart migration (2.11.0)

- **Restart migration** on the banner and in HMC's Migration, when a migration exists and is not running, asks which restart and shows its counts.
- **Changes only** keeps the copies whose original is unchanged, reads new and changed files, and keeps the copy of an original that was removed.
- **Complete re-read** undoes every copy and reads every old file again, so new people and bindings apply.
- HMC's Migration facts count the originals removed.

## Migration banner, estimate and Other (2.10.0)

- A banner above the board for an administrator while a migration is not finished: Start or Resume, the count copied and the time left.
- The estimate appears after 30 minutes of running and 20 documents read; HMC's Migration shows it too.
- A folder called Other in the old tree is copied as it is, without reading and without a person.

## People found in documents (2.09.0)

- The model names anyone a document is about, a child included; the name is used at once and proposed to HMC as a person.
- Declares `people` (contract 2.8): HMC reads the names found and renames, binds or ignores each; a rename follows into file names and folders.
- A Persons fold on the board edits a name, joins one to a household person or drops it.
- hmkit 7.12.0 vendored.

## Menu buttons on the page they act on; old folders shown (2.08.0)

- HMC's Migration is one page: its state, the new layout's folder and area folders, and the steps as buttons (contract 2.7).
- Migration lists the old folders with where each goes; the mapping stays on the board.
- Read folders has Read all and Stop all.
- File again is one list with Check, Move all and Discard the proposals above it.
- hmkit 7.11.0 vendored.

## The board slides sideways on a phone (2.07.1)

- In portrait the Rules board keeps its columns and slides sideways, no longer one stacked column.

## A kind's link shows its state in HMC; the board on a phone (2.07.0)

- A Kind to App link is dashed amber while HMC only tries it, green once copying, grey stopped.
- HMC reports each kind rule's state to the app (contract 2.5).
- On a phone the board keeps its columns and links; hold a link for its menu.
- hmkit 7.09.0 vendored, board.js and board.css included.

## Kind rules (2.06.0)

- Declares `kinds` (contract 2.4): every kind with its suggested app and its route, and the filed items of one kind in pages.
- An `added` event carries the item's kind; HMC proposes a kind rule for each route and copies nothing until Start copying.
- A kind is routed by drawing a link from the Kind column to an app under Copied to; routes live in the app's own database and start empty.
- Suggested apps are listed dashed with their kinds; a suggestion is never a route until linked.

## Read folders (2.05.0)

- A menu node reads the old folders in place, a file found again keeps its reading, and stranded readings are restored at start.

## Plan wording passes docs-check (2.04.4)

- The mail OAuth plan no longer trips the dated-quote check.

## Documentation in the shared structure (2.04.3)

- README, user, architecture, operations, development and agent files written from the code.
- Build plan, mail research, rework notes and changelog of majors 1 and 0 moved to `the archive`.
- Mail OAuth keeps its plan in `docs/plans/7-mail-oauth.md`.

## Finished plans retired (2.04.2)

- Finished plans moved to the `the archive` repo; routing lines no longer cite them.

## Board menus in German and Russian (2.04.1)

- The board's menus, dialogs and notices follow the page language.
- The server sends app.js its words once per page; app.js keeps no English.
- The Telegram bot, the HMC menu and the JSON API stay English.

## Languages (2.04.0)

Operator, 2026-12-09.

- Pages follow Accept-Language: English, German or Russian, English otherwise.
- Every page sends Vary: Accept-Language; the signed-out page follows it too.
- Refusals shown on a page carry a catalogue key; the API still answers in English.
- The Telegram bot, the HMC menu and the board's right-click menus stay English.

## Drag kinds and labels, see-through rows, a layout that fits the house (2.03.0)

Operator, 2026-12-07.

- Kind rows have a grip and drag to reorder; only folders merge.
- Labels drag again: listened on the document, capture was lost.
- Rows and folder blocks are translucent, so wires stay visible.
- The waiting/total count beside old folders is gone.
- Default layout learned from the real tree: Apartment, Auto, Contracts, Investments.
- New kinds housing, utility, vehicle feed Apartment and Auto.
- Account menu gains App settings for admins (HMC's page for the app).
- primitives.css from hmkit 7.04.0.

## The account menu, Status placed (2.02.0)

HMC docs/app-menu-plan.md step 7 (hmkit blocks/ui.md "Behind the account button"):
every app's header ends in one menu of four, and hmarchivist had an Account tab and no way to read its
version, reload a stale installed copy or sign out.

- Declares contract 2.2; vendors hmkit 7.03.0 at 7dd3699 (`hm-bar.js`, the gate tools, the contract).
- The Account tab is gone; one tab is no tab row, and the mark already opens Operations.
- The far right of the header is the account menu: Account, About, Reload, Sign out, in that order.
- It is a `<details>`, so it opens with JavaScript off; Reload shows only when the script runs.
- Account opens with a link to HMC's account (name, passkeys, passphrase); `/account` is the same page.
- About is new (`/about`): version read no-store from `healthz`, installed or in a browser, how to use it.
- Sign out is HMC's own form (`POST /_hmc/logout`).
- The Status node is `place: status` (2.2): HMC draws it in Status and deployment.
- No wrench: the app has no tools in its header.

## Intake in HMC's Secrets and plugins, Settings becomes Account (2.01.0)

HMC docs/app-menu-plan.md step 3: every app page in HMC is six sections, and
hmarchivist still had a Settings page of its own.

- Declares contract 2.1; vendors hmkit 7.02.0 at 2c4b121.
- Intake is a `place: plugins` menu node: state, Look now, linked chats, every mailbox.
- An admin checks or removes another person's mailbox there, no longer in the app.
- The bot token is `place: plugins`; filing settings stay in App specifics.
- New layout and Migration are always in the menu; ids no longer change with state.
- Settings is Account: the person's own Telegram link and mailboxes; `/settings` redirects.
- A Telegram link and a mailbox ask whom they concern; their items are tagged.
- Existing connections and their mail and bot items are tagged with their owner.
- Children from HMC's household can be named as a document's person.
- Operations shows an admin a link to HMC's App specifics.
- `.act input` no longer styles checkboxes (hmkit style.md trap).

## Labels in sentence case (2.00.1)

hmkit 7.01.0: small-caps labels went after a UI-slop audit.

- `primitives.css` re-vendored: field labels, table headers and `.eg` lose uppercase.
- `board.css` re-vendored: the mapping board's column headings likewise.

## Contract 2.0 (2.00.0)

hmkit 7.00.0 (HMC#527, hmkit docs/contract-2.0-plan.md step 2): HMC speaks one contract major, and
2.0 removes the one-time `app/import` that carried the 1.x `settings` table to HMC.

- Declares contract 2.0; vendors hmkit 7.00.0 at 145e7ec.
- The `settings` table hand-over to HMC is gone; the table is no longer read.
- The cleanup of the removed `hmadmin` session key file is gone.
- Runs only against an HMC on 2.0: a 1.x HMC refuses it at enrol.
