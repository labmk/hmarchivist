# HMArchive reference

Words, limits and rules. Tasks are in [user.md](user.md) and [admin.md](admin.md).

## Words

| Word | Meaning |
|---|---|
| Household | The people HMC knows. A document can also concern someone HMC does not list yet. |
| Kind | The sort of a document, such as a bank statement. A kind has a folder and may have an app it is copied to. |
| Layout | The folder tree the archive files into, in areas and sub folders. You rename and reshape it by dragging. |
| Area | A top folder of the layout. |
| Rule | A sender's folder, learned when you move a document. Dashed amber links on the board are learned ones. |
| Review | The list of what the archive was not sure about. |
| Unsorted folder | Where a document goes when nothing else fits. It stands apart, under **Not in a folder**. |
| Old folders | Everything in the archive outside the new layout's folder. |
| Plugins | The admin page in HMC for import sources. |
| Operations | The board, in **Tools**, for kinds, folders and copies to other apps. |
| Migration | Moving an old folder tree into a new layout. |
| Other folder | A folder called Other (any case, at any depth) in an old tree. It is copied as it is into the new layout's Other folder, keeping the folders below it, without being read and without a person. |

## What the archive takes

| Item | Rule |
|---|---|
| File types | PDF, JPEG, PNG. |
| Size on upload | Up to 50 MB. |
| Mail | New PDF, JPEG and PNG attachments; any other attachment is not filed. |
| Network folder | Only PDF, JPEG and PNG are filed; any other file stays and is counted. |
| Same file twice | One document. Nothing is overwritten. |
| Languages | English, German, Russian. |

## Where a document goes

The archive reads the document, names it `Date Sender Title (Person)` and files it:

1. into the folder a rule names for its sender;
2. else into its kind's place in the layout (a statement under `Bank/<sender>/<year>`);
3. else beside the documents most like it;
4. else into the unsorted folder, under the year.

A new folder you make gets a short description written by the model. Accept or edit it in Review.
While the folder is young, documents carrying its words go there.

## Where a setting lives

| Setting | Where |
|---|---|
| Telegram, mailboxes, mail server, network folder | HMC, **Apps**, **HMArchive**, **Plugins** |
| Kinds, folders, copies to other apps | The board (**Operations**, in **Tools**) |
| Migration, File again, scan interval, unsorted folder | HMC, **Apps**, **HMArchive** |
| Model purposes (`text.ask`, `embed.text`) | HMC, **Models** |
| The model's language | The app's settings |
| Birth dates | HMC's People, **Manage profile** |

## The migration time left

The estimate appears after 30 minutes of running and 20 documents read. It adds the files still to be
read, at the pace of the ones already read, and the files only copied, at the pace of the copies.

## What a restart does

- **Changes only**: the old folders are looked at again. A copy whose original is unchanged stays.
- A new file, a moved one or one whose content changed is read. The copy of a changed one is
  undone first.
- A file whose original was removed keeps its copy and is counted as an original removed.
- **Complete re-read**: every copy is undone and every old file is read again, so new people and
  bindings apply.

The old files are never touched.

## Mail server settings

| Value | Meaning |
|---|---|
| SMTP server | `scan.` and the household's domain, unless Settings name another. |
| Account | `archivist@` the household's domain: user name, sender and recipient. |
| Port | 465, with SSL/TLS. |
| Password | Sealed. Empty keeps the stored one. A new deploy key makes it unreadable. |

## The proposal's limits

| Rule | Detail |
|---|---|
| Rows | One per old folder of the top three levels, plus `(top)` for loose files. |
| Deeper folders | Go where their level-3 folder goes. |
| What the model sees | Folder names, file counts, file types, a few file names. Never document text. |
