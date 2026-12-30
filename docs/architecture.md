# HMArchive architecture

## Context

HMArchive keeps household documents as files on disk and makes the same archive
available through HMC, the browser, phone clients and a synced folder tree. HMC runs
the app, signs people in, supplies settings and model access, and routes document
copies between apps. The app can also take documents from Telegram, mailboxes,
printers and a network folder.

## Building blocks

| Module | Responsibility |
|---|---|
| `main.py`, `web.py`, `board.py`, `menu.py` | HTTP and contract routes, rendered pages and the Operations board |
| `tree.py`, `store.py`, `clip.py` | Atomic file operations, document index, placements, trash and filing rules |
| `worker.py`, `reader.py`, `ocr.py`, `models.py` | Queue, text extraction, OCR and the HMC model gateway |
| `filing.py`, `notes.py`, `persons.py` | Folder and name selection, folder notes and household names |
| `layout.py`, `proposal.py`, `migrate.py`, `refile.py` | Layout, proposal, migration and re-filing |
| `routing.py`, `views.py`, `sync.py`, `widgets.py` | Classification, views, client revisions and cards |
| `telegram.py`, `mail.py`, `smtpd.py`, `smbshare.py`, `poller.py` | External intake workers |
| `sso.py`, `hmstate.py`, `plugins.py`, `seal.py` | Token checks, HMC settings and instance-owned plugin secrets |
| `snapshots.py`, `db.py` | Online SQLite backup and migrations |

## Data and storage

`/archive` is the folder tree. The database in `/data` holds an index keyed by relative
path and content hash. Incoming files wait in `/data/inbox`. `tree.py` writes temporary
files in their target folders and renames them into place without overwriting existing
files. Scans skip hidden and sync-tool files. The app distinguishes files it placed from
files it only indexed.

An area marker keeps a folder's identity across renames. HMArchive updates affected
paths, rules and templates with the same prefix. Plugin credentials are sealed.
See [backup and recovery](operations.md#backup-and-restore).

## Intake

Each file source uses the same item and duplicate check. A scan of the existing tree
indexes files in place. Uploads and files from external intake wait in the inbox for
reading. Upload events let HMC record receipts and route copies. Mail and Telegram
intake can carry the household members the document concerns.

## Reading and filing

The worker reads one waiting item at a time. It uses PDF text or local OCR, then sends
text to HMC. It asks for vision extraction for pages whose OCR yields too little text.
HMC owns model choice, credentials and metering. The reading supplies the kind, title,
sender, date, person and summary. A bank statement kind requires account balances or
transactions. An identity document has a separate kind.

Placement tries the sender rule, the kind's template, a described folder whose rare
words match, the folder shared by similar files, then the unsorted inbox. The model
does not choose the final path. The file name joins date, sender, title and person,
with a suffix to avoid collisions. A failed read leaves the original in the inbox
and exposes the reason.

## People

HMArchive normalizes extracted names and checks its local people and aliases. A new
name can be proposed to HMC without stopping filing. Administrators can bind or merge
proposals through HMC. A binding survives a household rename. Rename, merge and ignore
update the affected items and paths, and an individual file failure leaves its item
in place and visible for repair.

## Learning

A move from the app or a synced device can teach a rule. The app needs two consistent
examples to learn one. A rename or a move to the unsorted folder does not count.
The scan matches returning files by hash so the original reading can be reused.

A file placed into a known layout can be read in place and used as a placement example.
**Read folders** reads files where they already are and leaves them out of learning.
See [filing rules](user.md#how-filing-rules-work) and [intake tests](development.md#archive-intake-tests).

## Layout and migration

A layout maps each kind to an area and a relative path template. The migration
builds the new layout beside the existing tree and copies items into it. A model
can propose mappings from folder and file metadata. An administrator reviews the
proposal before any mapping is applied.

Restarting by changes retains existing valid copies. Finishing checks permissions,
creates and verifies a ZIP of the old tree, then removes the archived originals.
**File again** uses stored readings and skips placements chosen by a person.
See [migration administration](admin.md#move-an-old-tree-into-a-new-layout) and
[migration checks](development.md#layout-migration-checks).

## Routing

HMArchive provides vectors, scores, original file bytes and typed item events. HMC
owns the actual copy and decides when a rule is live. When embedding is enabled,
the source delays an added event briefly to give the item a vector before scoring.
A model change invalidates prior vectors. Kind links on the Operations board
declare a potential destination. The displayed state comes from HMC's response.
See [routing setup](operations.md#routing-to-other-apps).

## Telegram and mail

A sidecar polls Telegram and mail independently of web requests. Telegram updates
and the next offset are committed together before processing jobs. A private Telegram
chat needs approval before it can file. The mailbox loop reads new UIDs without
marking messages as read. Plugin settings are per instance.
See [mail and bot configuration](admin.md#configure-document-imports).

## SMB share

Samba exposes the inbox on the LAN. The sidecar maintains the login file from the
instance settings and takes a supported file after it stops changing. It leaves
unsupported and incomplete uploads in place. See [SMB operations](operations.md#smb-share).

## Mail server

The poller also accepts authenticated scanner mail. The proxy terminates TLS and
opens the downstream connection with a PROXY header. The listener requires that
header and applies any configured trusted-network rule to the TCP peer. Accepted attachments enter
the normal intake and duplicate checks. See [mail server deployment](operations.md#mail-server)
for the proxy, peer restriction and firewall configuration.

## The carried copy

Phones keep rules and their revisions offline. Documents and folder views still
read the server. An invalid old cursor after restore requests a new copy. A phone
stages bytes before creating a document. Idempotency avoids a repeated mutation
after a retry, and revision checks detect stale updates.

## The phone's folders

Native Folders, Review and Move share folder and search logic with the browser.
[Native endpoint notes](development.md#native-folder-and-document-endpoints) describe
paging, thumbnails and document actions.

## Interfaces

The instance's base path determines its identity in HMC grants, asset URLs,
document URIs and browser storage. Each request verifies its app grant. Only HMC's
governor reaches contract routes for routing, people, menu and backup.
`X-HM-Actor` is recorded for attribution and does not grant access.

## Quality rules

- File placement can run unattended. The Review page helps people refine filing.
- Tests and screenshots use invented names, paths and documents.
- Stored kinds and states are stable while page labels use translations.
- Backups use SQLite's online backup API to include committed writes in the WAL.
