# Administering HMArchive

For the household's administrator. Everyday use is in [user.md](user.md); words, limits and rules
are in [reference.md](reference.md). Running the server side is in [operations.md](operations.md).

**Plugins** is the page where you set up the ways in. In HMC open **Apps**, **HMArchive**,
**Plugins**. **Operations**, in **Tools** of the app, is the board where you set where documents go.
Telegram, the mailboxes, the mail server and the network folder belong to the household, not to a
person: you set them up once.

Whom a way in's documents concern is the people ticked among the household, a child who does not
sign in included. None ticked is everyone.

## Check the ways in

**State**, on Plugins, shows each way in. **Look at the folder tree now** picks up files moved or
added by hand or by sync.

## Set up Telegram

1. Get a bot token from BotFather. Use a bot nothing else polls.
2. In Plugins, **Telegram**, put it in **Bot token**. Empty keeps the stored one. It is never shown
   again.
3. Ask people to write to the bot. Each new chat appears in **Chats** and waits.
4. Press **Approve** on a chat and say whom its documents concern.

What an approved chat sends is filed under the admin who approved it. A waiting chat also shows in
HMC's Attention, whose link opens this list.

- **Whom it concerns** changes the people later.
- **Revoke** forgets the chat. It waits again if it writes again.
- The switch turns the bot off but keeps the token.

Telegram sees every document sent to the bot. Tell people to keep identity documents out of it.

## Add a mailbox

The household's mailboxes are read for new PDF, JPEG and PNG attachments every few minutes. A
mailbox is never changed.

1. In Plugins, **Mail**, press **Add**.
2. Fill in the provider (or a server of your own with Other), user name and password. Use an app
   password where the provider asks for one. See "Mail providers" below.
3. Optionally fill in a folder, the allowed senders and whom its documents concern.
4. Save. The mailbox shows when it was read lately, or the error.

Point the archive at a dedicated address that people forward documents to, or at a folder a mail
rule fills, not at a whole personal mailbox.

- **Check now** reads it at the next turn.
- **Edit** takes the same fields. An empty one keeps what is stored, the password too. `-` as
  senders empties the list.
- **Remove** deletes the credential, not what it filed.

### Mail providers

| Provider | What you do first |
|---|---|
| Posteo, mailbox.org | Nothing: the account password works. |
| GMX, web.de | Switch IMAP on in the provider's settings. |
| iCloud | An app-specific password from the Apple account page. |
| Yahoo | An app password from the account security page. |
| Gmail | An app password, which needs 2-Step Verification. |
| Outlook.com, Hotmail | Not supported: forward documents to another address. |

## Turn on the mail server

The mail server lets a printer, a scanner or a person send a document by mail straight to the
archive. It accepts nobody until it is on and has a password.

1. In Plugins, **Mail server**, read the page: whether it is on, the **SMTP server** to type into the
   device, the account, and what the last message did.
2. In its settings, turn it on and set the password. Empty keeps the stored one. Hold the eye to
   see what you typed.
3. Say whom its documents concern. You can change the server name.
4. Press **Save**.

The account is `archivist@` your household's domain. It is the user name, the sender and the
recipient at once. **Show password** shows the stored password, for filling in a device.

## Set up a printer's scan to mail

1. Turn the mail server on (see above) and open its page.
2. In the printer's web page, under scan to e-mail, add an outgoing mail server with these values.

| Field | Value |
|---|---|
| Server | the SMTP server from the Mail server page |
| Port | 465 |
| Secure connection | SSL/TLS on ("Always use secure connection") |
| Validate the server certificate | on: the server shows a valid certificate |
| User name and password | the account from the page and the password (Show password) |
| Sender (From) | the account |
| Recipient (To) | the account; one only |

The printer must be on the home network. A scan sent to it is filed like any other document, under
the admin who last saved the settings, and the page shows the result.

- Only PDF, JPEG or PNG attachments are filed. Any other attachment is not.
- A message with nothing to file is accepted and counted, so the printer does not keep retrying it.

## Turn on the network folder

The SMB share is a network folder a scanner ("scan to network folder") or a person saves files into.
The archive picks up each file once it is complete, files it like any other document and removes it
from the folder.

1. In Plugins, **SMB share**, read the page: whether it is on, the **network folder**
   (`\\scan.<domain>\archivist`), the user name (`archivist`), what is in the folder now and the
   last pickup.
2. In its settings, turn it on, set the password and say whom its documents concern.
3. Press **Save**. **Show password** works as for the mail server.

A file of a type the archive cannot file (only PDF, JPEG and PNG) stays in the folder and is counted
on the page. The folder is reachable from the home network only.

## Set up a printer's scan to a network folder

In the printer's web page, under scan to network folder, enter these values.

| Field | Value |
|---|---|
| Network folder path | the network folder from the SMB share page |
| User name | `archivist` |
| Password | Show password |
| Domain or workgroup | empty, or `WORKGROUP` |

## Change where a kind of document goes

Operations is the board for the one who runs the archive. Its columns are Old data (while a
migration runs), Kind, Folder, Sub-folder path and Copied to. A **kind** is the sort of document, such as
a bank statement.

1. Drag a row's dot to a folder, or tap it and then the target.
2. Drag a folder to reorder, nest or merge it.
3. Press **Save**. One Save keeps the board's changes.

Green links are yours. Dashed amber ones were learned from moves. Right-click or long-press a row
for its details. **Filter** on the Rules line keeps the rows whose text holds every word you type,
with what they link to. The rows order themselves so the fewest links cross.

On a phone the board keeps its columns and links and slides sideways. Hold a link for its menu
(**Remove**). The board works without JavaScript.

## Copy a kind of document to another app

1. On the board, draw a link from a kind to an app in **Copied to**. One app per kind. A new link
   replaces the old one. Removing the link stops it.
2. In HMC, under **Routing**, press **Start copying**.

A link only makes HMC propose a kind rule. Nothing is copied until you press **Start copying**.

The link shows what HMC does with it: dashed amber while HMC only lists what it would copy, green
once copying, grey when stopped.

- The apps the archive suggests are listed dashed with their kinds in italics: hmfin for finance
  documents, hmtrip for bookings and identity documents, hmbi for school and schedules. A
  suggestion is a hint, never a route until you link it.
- A kind that has a folder reaches its app from that folder: one link per folder and app. Removing
  it stops copying every kind filed there to that app.
- A kind with no folder keeps its own link and has a red frame: nothing it brings is filed.

## Move an old tree into a new layout

A migration copies an old folder tree into a new layout beside it and zips the old tree away at the
end. The old files are never touched until Finish. The steps are buttons in HMC, under **Apps**,
**HMArchive**, **Migration**. The state decides which button shows.

1. Check the old documents first. Put anything irrelevant into a folder called **Other**.
2. Press **Propose layout**, review the proposal and press **Make the new layout**. See "Propose a
   layout" below.
3. Press **Start**. The board's banner shows the progress.
4. When all is read, press **Finish**.

**Migration** shows its state, what is copied, the zip and the new layout's folder with its area
folders, the time left and how many originals were removed. Its buttons are Propose layout, Make
the new layout, Start, Pause, Stop, Restart migration, Reset, Destroy, Finish and Delete the zip.

While documents are being read, a bar under the toolbar shows how many of the current batch are
done. Files chosen in Read folders have a bar of their own. Tap a bar to follow the copies on HMC's
Routing page.

### The migration banner

While a migration is not finished, the board shows a banner to administrators.

- Before it starts it carries **Start** and the advice to check the old documents first.
- While it runs it shows how many files are copied and how long is left.
- Paused or stopped, it offers **Resume**.
- During **Finish** it shows the file being zipped, the check of the zip and the old folder being
  removed, updating by itself. HMC's Migration shows the same on reload.

The banner's **Migration** title opens the page in HMC, and **Go to Operations** at its top leads
back. A folder the app may not change stops Finish before anything is zipped, and the message names
it. How the time left is worked out is in [reference.md](reference.md).

### Propose a layout

**Propose layout** asks a model what the new folders should be. It is optional: without it, **Make
the new layout** starts from the standard areas. The proposal is better when birth dates are set.

1. In HMC's People, under **Manage profile**, set the birth dates. **Birth dates** in the Migration
   card says how many are still missing. Without one, a person who never signs in counts as a child.
2. Press **Propose layout** in HMC's Migration. It says "asking the model", with the step and how
   long it has run. The board's banner shows a bar of the model's calls.
3. Read **Proposed layout** in the Migration card.
4. Press **Make the new layout**.

A failure says why, there and in the banner. Press **Propose layout** to ask again.

What the model sees and says:

- It sees only the old folder names, how many files each holds, their file types and a few file
  names. It never sees what a document says.
- It knows who in the household is an adult or a child, with their age, and which person a folder
  named by the start of a first name belongs to.
- The model may be a cloud one, set for `text.ask` in HMC's Models.
- It gives its reasons in the household's language, or in the one chosen as **The model's language**
  in the app's settings. A folder name kept from the old tree stays as written.

### Decide the proposed layout

**Proposed layout** has one row per old folder of the top three levels, and the files lying at the
very top as `(top)`. A folder deeper than three levels goes where its level-3 folder goes.

Each row shows its file count, the folder it would go to as a field you can edit, and the model's
few words on why.

- **Accept** saves what the field says (`Area/Sub folder`).
- **Skip** leaves the folder to be placed file by file.
- **Undo** appears on a decided row.
- **Open** shows the rows still to decide, **All** every row.
- **Accept all** takes every open row. **Discard** throws the proposal away.

**Make the new layout** then makes the proposed areas, as soon as one row is accepted. Files in an
accepted folder are copied there as they are, without being read, and keep the folders below it. Read
folders can read them later. A skipped folder's files are read and placed one by one.

### Restart a migration

**Restart migration** is in the banner and in HMC's Migration once a migration exists and is not
running. Pause it first. It asks which restart:

1. **Changes only**: the old folders are looked at again. What stays and what is read is in
   [reference.md](reference.md).
2. **Complete re-read**: every copy is undone and every old file is read again, so new people and
   bindings apply.

The old files are never touched. A copy you moved or renamed by hand is undone with the others it
belongs to.

### Change where an old folder goes

The old folders are everything in the archive that lies outside the new layout's folder. HMC's
Migration lists them under **Old folders**, each with its files, how many still wait, where it goes
and its kind.

1. On the board, find the Old data column.
2. Link the old folder to an area or a sub folder, or give it a kind.

A folder with no link is placed one document at a time by what the document is. The new layout
itself starts from fixed areas. You reshape it by renaming or dragging folders and on Rules.

## Settings HMC holds

The layout, the migration, filing again, the scan interval and the unsorted folder are in HMC,
under **Apps**, **HMArchive**. The ways in are under **Plugins**, above.

- **File again** has **Check**, **Move all** and **Discard** the proposals above the list of
  proposed moves, and **Move** on each one.
- The account menu at the top right has Account, About, Reload and Sign out.
