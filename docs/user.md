# Using HMArchive

HMArchive files your household's papers for you. You send a document in; it reads it, names it and
puts it in a folder. This page is for everyday use. Setting up the ways in is in
[admin.md](admin.md); words and limits are in [reference.md](reference.md).

HMArchive runs under HMC, the control panel your household's server uses. Sign in through HMC.

## Send a document in

Pick the way that suits the paper in your hand. The same file sent twice is one document.

1. **On the web**: press **Upload a document**, first in **Tools**. Choose a PDF, a JPEG or a PNG.
   On a phone it offers the camera's scan.
2. **In the HM phone app**: choose **Add a document**. With no connection it waits on the phone and
   is sent when the connection returns.
3. **In HMC**: use its upload point, or the Home Screen scan **Scan to the archive** on the phone.
   The scan sends the pages as one PDF.

The new document is listed in **Newest**. The limits on size and type are in
[reference.md](reference.md).

Telegram, mail, a printer's scan and a network folder are also ways in. Your administrator sets
them up once; see [admin.md](admin.md).

## Send a document by Telegram

You need the address of your household's bot from your administrator.

1. Send the bot a PDF, a picture or a photo.
2. The first time, the bot says the chat waits until the administrator approves it.
3. After that, the bot files what you send and answers once, when you have stopped sending.

Several photos sent together become one PDF.

Documents sent to the bot pass through Telegram's servers. Keep identity documents (passport, ID
card, residence permit) out of it. Photos are recompressed there: send a document as a file when
the detail matters.

## Look through the archive

The archive has these lists. Open one from the menu.

- **Folders**: the archive as it lies on the disk. The folders come first, then the documents of
  the open folder. The unsorted folder is under **Not in a folder**.
- **Newest**: what came in, the latest first, with the folder each document went to.
- **Review**: what the archive was not sure about. See "Answer Review".
- **Select**: marks several documents to move, send to another archive or delete.

To make a folder where you are, press **New folder** in **Tools**.

The **options** button orders a list and shows one person or one kind. A dot on it says that
something is set.

A document's page shows its first page, what it was read as and what happened to it. On a wide
window it opens beside the list. Escape closes it.

## Find a document

1. Type in the search box.
2. Read the result: folders and documents with a matching name or sender come first, then
   documents with the word in their text.

It looks through names, folders, summaries and the text of each document. An IBAN or account number
is found whether you type it in one piece or in blocks of four.

HMC's own search box finds documents too, and so does **File content** on HMC's Routing Activity.

## Answer Review

**Review** lists what the archive was not sure about. The number on the section says how many wait.

1. Open **Review**.
2. For a document without a folder, press the button with the likeliest folder. Or move it
   yourself (see "Move a document").
3. For a new folder whose description waits, accept the description or edit it. The model wrote it.
   While the folder is young, documents carrying its words go there.

Review also lists a document the archive could not read.

An answer teaches the archive: the sender's next document goes the same way.

## Move a document

1. Open the document, or mark several with **Select**.
2. Choose another folder.

The sender's next document goes to that folder too. Moving a file on any synced device counts the
same as moving it in the app.

In the phone app you also search, move, rename and delete documents. That needs a connection. The
household's rules stay on the phone: you can read and change them without one.

## Rename a document

Rename changes the name only. It teaches the archive nothing.

## Send a copy to another archive

**Send to** appears when HMC runs a second archive. The document is offered there as a copy, and
yours stays where it is.

## Read the old folders

Files found in the old folders are listed by name until they are read. Reading one gives it a kind
and a sender, so that search and HMC's routing rules know it.

1. In HMC's menu, under **App specifics**, open **Read folders**. It says how many folders hold
   unread files, how many files wait and how many are queued.
2. Open the tree below. Every folder shows how many files it holds and how many are still to read.
   Every file shows what it was read as.
3. Tick folders or single files. A ticked folder reads its own files; ticking it also ticks what
   is under it. Untick those to read the folder alone.
4. Press **Read**.

**Read all** queues every file nobody has read. **Stop all** takes every queued file back. A file
read before is read again and its reading replaced.

A file is read where it lies: it is not moved or renamed, and its place teaches the archive
nothing. A file that vanishes and comes back, under another name or in another folder, keeps what
was read.

## Name the people a document is about

The person a document is about is named in its file name: a child, a parent or anyone, also someone
your household does not list in HMC. A name found for the first time is used at once and proposed to
HMC, where an administrator says what it is.

The **Persons** fold under the board lists every name found, whom it is bound to and how many
documents carry it. Only an administrator changes a name. Household people are always there; HMC
may rename one without renaming a file.

To change a name, an administrator does one of these:

1. **Name**: edit it and press **Save**. The document names, and the folders named after the person,
   follow.
2. **Same as**: pick a household person. The two become one and the documents take that name. A later
   document with the found name is filed under that person without asking.
3. **Not a person**: the name is dropped from its documents and never used again. **Undo** brings
   it back.
4. **Add to household**: opens HMC's Persons page, where the person is made.

## See what waits on your home screen

The HMC widget shows how many documents or folders wait for you, and the last five documents that
were filed. Document names are hidden on a lock screen and never shown on a TV.

## Open your account

**Account** links to your HMC account and says where the ways in are set up. Telegram and mailboxes
are not set up per person.
