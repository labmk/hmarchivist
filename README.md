# HMArchive

A household's document archive. Every letter, statement, invoice or school note that arrives is
read, named and filed into one folder tree, and found again by search.

It is for a household that runs HMC. Filing is automatic. A person can correct it, and a move made by
hand becomes a rule for the next document from that sender.

![Newest list of the archive: five invented documents, each with the folder it was filed into](docs/images/main.png)

## What you get

- **Ways in**: HMC's upload point and the phone's scan, the app's Upload button, a Telegram bot,
  the household's mailboxes, a printer's scan sent by mail to the app's own mail server, and a
  network folder (SMB) a scanner or a person saves into. An admin sets these up once in HMC.
- **Read and named**: each document gets a name with its date, sender, title and person.
- **Filed where its kind lives**: bank statements under the bank, payslips under the person, school
  letters under the child, in a layout you rename and reshape by dragging.
- **Filed under whom it is about**: a child or a parent, also someone HMC's household does not hold
  yet. HMC's administrator decides who is a person.
- **It learns from you**: move a document and the sender's next one goes there too.
- **Find it again**: full-text search over names, folders and the text of every document, also
  from HMC's search box.
- **Your existing folders**: an old tree moves into the layout beside it and is zipped away at the end.
- **Copies to other apps**: statements to the finance app, bookings to the travel app, through
  HMC's routing.
- **Nothing on disk is lost**: the same file twice is one document, nothing is overwritten, and a
  mailbox is only read, never changed.
- English, German and Russian.

## Install

HMArchive runs under [HMC](https://github.com/labmk/HMC), a control panel for a small home server
that installs, updates and backs up apps like this one. In HMC open the **App Store**, choose
**HMArchive** and press **Install**. Then choose models for its purposes in HMC's **Models**
section.

## Limits

- It runs only under HMC. It has no sign-in of its own.
- It takes PDF, JPEG and PNG files, up to 50 MB each.
- Telegram sees what is sent to the bot. Keep identity documents out of it.
- Outlook.com and Hotmail mailboxes are not supported.

## Documentation

- [How to use it](docs/user.md)
- [Setting it up as an administrator](docs/admin.md)
- [Words, limits and rules](docs/reference.md)
- [How it is built](docs/architecture.md)
- [Running it](docs/operations.md)
- [Development](docs/development.md)
- [Changes](CHANGELOG.md)

## Licence

MIT. See [LICENSE](LICENSE). Others' work: [third-party notices](THIRD-PARTY.md).

Made with AI, directed by a human: [AI declaration](AI-DECLARATION.md).
