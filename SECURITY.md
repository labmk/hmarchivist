# Security policy

## Reporting

Report a vulnerability through GitHub's private **Report a vulnerability** form, on the
repository's **Security** tab. Do not open a public issue for it.

## Versions

Only the newest version gets fixes.

## What this app protects

HMArchive holds a household's letters, statements and identity papers.

- Every route checks HMC's sign-in token itself, locally. A path that bypasses the reverse proxy
  gets nothing. Without HMC's keys the app refuses to start rather than run open.
- Each request carries the person's level for this app: no token is 401, no entry is 403, and only
  an administrator edits the board.
- HMC's own token alone reaches the backup, the menu and the calls HMC makes. The `X-HM-Actor`
  header is for the log and is never authority.
- Mailbox passwords, the Telegram bot token and the mail server and network folder passwords are
  sealed with a key HMC generates. They are write-only, and logs have secrets masked.
- A mailbox is opened read-only. An error text is masked before it is kept.
- Only PDF, JPEG and PNG files are taken. A file already there is never overwritten.

## What is accepted

- An administrator edits the board and sets up the ways in; this is what the role is.
- Telegram sees every document sent to the bot, and recompresses photos.
- The mail server and the network folder are meant for the home network. The mail server accepts only
  connections that carry the proxy's header; set the trusted addresses when the proxy's is known.
- A token that reached a log is rotated with its issuer, not deleted from the log.
- There is no restore route for a backup: `/data` is put back before the first start.
