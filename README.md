# HMArchive

**File household documents automatically and search their contents.**

Upload an invoice, scan a school letter on your phone or import statements from a mailbox.
HMArchive organises documents by sender, date and person. When you move a document, HMArchive
can use that correction to file future documents from the same sender.

![Newest list of the archive: invented documents, each with the folder it was filed into](docs/images/main.png)

## Organise your archive

- Search file names, folders and document text from HMArchive or HMC.
- Configure imports from Telegram, email, a scanner or a shared network folder (SMB).
- Rearrange folders and migrate an existing collection. HMArchive keeps a ZIP of the original layout.
- Route copies of bank statements to HMFin or booking confirmations to HMTrip through HMC.
- Upload a file again without creating a duplicate. Mailbox imports leave the original messages unchanged.

## Install

In the [HMC](https://github.com/labmk/HMC) **App Store**, select **HMArchive** and press **Install**.
Choose models under **Models**, then [configure document imports](docs/admin.md).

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
