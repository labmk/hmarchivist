# Running HMArchive

## Install

From HMC's App Store page (`hm-deploy.json`). The pod runs the image twice: the web container and
the `poller` sidecar. Mapping `/archive` onto an existing synced tree is a deploy step the operator
confirms: it touches real data, and the tree's owner is the sync tool's uid.

The app's access to such a tree is a POSIX ACL entry. A folder the sync tool makes or chmods to 750
sets the ACL mask to `r-x`, which takes the app's write away; Finish then refuses before the zip and
names the first such folder. `setfacl -R -m m::rwx` on the tree (outside `.sync`) gives it back.

## Configuration

| Variable | |
|---|---|
| `HMARCHIVIST_DATA` | data directory (`/data`) |
| `HMARCHIVIST_ARCHIVE` | the folder tree (`/archive`); unset, `<data>/archive` |
| `HMARCHIVIST_BASE_PATH` | empty, or `/<name>` when HMC mounts it; the app names itself by it, so a second install under `/hmarchivist2` is its own app |
| `HMARCHIVIST_DISPLAY_NAME` | the name people see for this install, set by HMC; unset, HMArchive |
| `HMARCHIVIST_HMC_JWKS`, `HMARCHIVIST_HMC_AUD` | HMC's public key and this app's audience; required |
| `HMARCHIVIST_HMC_URL`, `HMARCHIVIST_HMC_APP_KEY` | HMC's address and this app's key, for `app/state` and the AI gateway; required in both containers |
| `HMARCHIVIST_SEAL_KEY` | seals mailbox passwords and the bot token; HMC generates it; without it neither can be saved |
| `HMARCHIVIST_WORKER` | `0` turns the reading queue, the tree scan and an in-process bot off |
| `HMARCHIVIST_TELEGRAM_TOKEN` | optional: the bot's token when Plugins holds none |
| `HMARCHIVIST_TELEGRAM_BOT` | `off` blocks the bot in both containers and keeps its token |
| `HMARCHIVIST_TELEGRAM_POLLER` | `external` in the pod: the web container never polls |
| `HMARCHIVIST_SMTP_PORT` | the mail server's port in the poller (`2525`; `0` starts none) |
| `HMARCHIVIST_SMTP_TRUSTED` | optional CIDRs of the peers allowed to send the PROXY header (the proxy's address); empty is any peer |
| `HMARCHIVIST_BACKUP_DIR`, `HMARCHIVIST_BACKUP_KEEP` | snapshot folder (`<data>/backups`) and how many routine ones stay |

Settings in HMC, under Apps, hmarchivist: the unsorted folder and scan interval (App specifics),
the model purposes (Models). The bot token, the chats and the mailboxes are set up in the app's
Plugins node, not in Settings.

- The bot must be one nothing else polls.
- A changed `HMARCHIVIST_SEAL_KEY` makes stored mailboxes say "the sealing key changed" and the
  stored bot token unreadable (the bot falls back to the deploy secret); they are entered again.
- A chat that wrote to the bot waits in Plugins, Telegram, Chats until the admin approves it.

## SMB share

The share (Plugins, SMB share) is the host's Samba (`smb.service`, configured with the server's other services): one
share `archivist` on `192.0.2.10:445` (an example address), LAN only, into `smb/inbox` of the app's data volume.

- The account file is `smb/smbpasswd` in the data volume, written by the poller; the host user
  `archivist` has the app's uid as the rootless podman maps it, so files written through the
  share are the app's. firewalld's public zone must allow `samba`.
- To check: `smbclient //192.0.2.10/archivist -U archivist` from the LAN, then a file put there
  is gone within half a minute and the page's Last pickup counts it.
- A login refused although the page says on: the account file is missing or old; restarting the
  poller writes it again.

## Mail server

The mail server a printer sends scans to (Plugins, Mail server) is part of the poller container,
listening on port 2525. The path from the printer:

1. The printer connects to the mail host on **465** with SSL/TLS.
2. Traefik's `smtps` entrypoint (`:465`) holds a TCP router on `HostSNI(*)` with TLS from the
   wildcard certificate (the default TLS store's certificate is the wildcard too, for a client
   that sends no SNI), an `ipAllowList` of the LAN, and a service that forwards to the host's
   port 2525 with `proxyProtocol` version 2. That configuration lives with the server's other services, not in this repo.
3. The host port 2525 reaches the pod's port 2525: the pod's port is HMC's Deployment settings
   override (`ports`: container 8000 to host 8202, container 2525 to host 2525), kept when the app
   is updated.
4. The poller answers; a connection without the PROXY header is dropped.

- The SMTP server name the page shows is `scan.` and the household's domain unless Settings name
  another; it says where the proxy answers and changes nothing about the listener.
- The host's firewall lets the LAN reach 465 (firewalld `smtps` service, set on the server); without it the
  printer reports that it cannot connect and nothing reaches the proxy.
- A port 2525 already taken on the host or in the pod is logged by the poller ("could not
  listen") and does not stop the bot or the mailboxes.
- To check from the LAN: a scan from the printer, then Plugins, Mail server, State shows its time
  and what was filed. `HMARCHIVIST_SMTP_TRUSTED` is worth setting to the proxy's address once it is
  known; without it any peer that sends a PROXY header is served.
- The password is sealed with `HMARCHIVIST_SEAL_KEY`; a new deploy key makes it unreadable, and
  Settings sets a new one.

## Routing to other apps

1. **Models**: set `embed.text` for HMArchive. Operations shows how many documents have routing
   vectors; wait for all of them.
2. **Routing** in HMC: a ruleset per target, source `hmarchivist`, with prompts in the household's
   languages and example documents (`hm://hmarchivist/item/<id>`).
3. HMC measures and sets the threshold; then the rule goes Live.

A change of the embedding model, the prompts or the examples puts the rule back to Trying.

## Backup and restore

HMC asks for a snapshot (`POST api/admin/hmc/backup`), then backs up `/data`. The snapshot is
written aside, fsynced and renamed into `/data/backups`; routine ones are pruned, a pre-migration
one is kept apart. The inbox originals are in `/data`; `/archive` is backed up as files with the
synced tree. There is no restore route: put `/data` back before the first start.

By hand, from inside the pod:

    HMARCHIVIST_DATA=/data python -m hmarchivist.snapshots snapshot

## Monitoring

- `/healthz` for the web container; `python -m hmarchivist.poller --alive` for the sidecar.
- HMC's Plugins shows each way in: the tree, the bot (good with a token and a fresh heartbeat,
  bad when the last poll failed or the poller is down), every mailbox and the mail server with its
  last message.
- The badge counts documents that could not be read.
- A token that reached a log is rotated with BotFather, not deleted from the log.

## Upgrade

HMC updates the image by tag. A pending schema migration takes a snapshot first; the poller waits
for the schema and never migrates.
