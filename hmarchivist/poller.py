"""`python -m hmarchivist.poller`: the Telegram poller in its own container (hmkit blocks/telegram.md).

The poller is a long poll against a third party, and a wedged one must not take the web UI down. The
pod runs the same image twice: the web container with HMARCHIVIST_TELEGRAM_POLLER=external (so it
never polls) and this one as an hm-deploy `sidecars` entry. What the separation costs:

- A token HMC changes reaches both containers on their own: each pulls its own copy of HMC's
  settings and people (hmarchivist/runtime.py, same HMARCHIVIST_HMC_URL and HMARCHIVIST_HMC_APP_KEY,
  hmarchivist#39), and the loops re-read the token from it every `telegram.TOKEN_EVERY` seconds.
- It never migrates: the web container owns the schema, and this process waits until every
  migration is there, so two containers starting together cannot both run one.
- Mailboxes (docs/architecture.md, "Telegram and mail") are polled here too, in a loop of their own: a slow mail server must not
  delay a chat, and a wedged one is bounded by its 60 s timeouts.
- The mail server a printer sends scans to (hmarchivist/smtpd.py) listens here too, on
  HMARCHIVIST_SMTP_PORT (2525; 0 is off), on a thread of its own: a connection that stalls holds up neither
  the bot nor the mailboxes, and a port already taken is logged, not fatal to them.
- The SMB share's loop (hmarchivist/smbshare.py) picks up what lands in the share, on a thread of its own.
- Liveness is a heartbeat file in the data volume, touched only while the poll loop is cycling. A
  stamp older than `telegram.STALE_AFTER` is a wedged loop, and the probe
  (`python -m hmarchivist.poller --alive`) fails it for the kubelet to restart. While the bot is off
  or has no token the loop still cycles, so liveness stays green.
"""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from pathlib import Path


def data_dir() -> Path:
    return Path(os.environ.get("HMARCHIVIST_DATA", "/data"))


class Service:
    """Everything this process polls or answers: the Telegram bot, the mailboxes and the mail server a
    printer sends to. The web container runs it in-process only when HMARCHIVIST_TELEGRAM_POLLER is not
    `external`."""

    def __init__(self, path: Path, data: Path, wake=None):
        from . import mail, smbshare, smtpd, telegram
        self.telegram = telegram.Intake(path, data, wake)
        self.mail = mail.Loop(path, data, wake)
        self.smtp = smtpd.Server(path, data, wake)
        self.smb = smbshare.Loop(path, data, wake)

    def start(self) -> None:
        self.telegram.start()
        self.mail.start()
        self.smtp.start()
        self.smb.start()

    def stop(self) -> None:
        self.smb.stop()
        self.smtp.stop()
        self.mail.stop()
        self.telegram.stop()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from . import logscrub, runtime, telegram
    if "--alive" in argv:
        return 0 if telegram.alive(data_dir()) else 1
    # The same scrubber as the web container: a bot token sits in every request URL.
    logscrub.install(logging.INFO)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    # Without HMC's URL and app key this raises: like the web container, the poller runs only under HMC.
    runtime.start()
    service = Service(data_dir() / "hmarchivist.db", data_dir())
    service.start()
    stop.wait()
    service.stop()
    runtime.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
