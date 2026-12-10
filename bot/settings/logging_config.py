"""One-stop logging setup for the bot.

Configures the root logger with a dated, component-aware format and tames a few
noisy third-party loggers. Import and call `setup_logging()` as the very first
thing in the entry point so that import-time logs (e.g. dotenv_config) use the
right format too.
"""

import logging

_FORMAT = "%(asctime)s %(levelname)-7s %(name)-9s %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup_logging(level: int = logging.INFO) -> None:
    global _configured
    if _configured:
        return

    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)

    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(_FORMAT, datefmt=_DATEFMT))
    root.addHandler(handler)
    root.setLevel(level)

    # aiogram's event dispatcher spams one INFO per update ("Update id=… is handled").
    # Keep warnings and above.
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("aiogram.dispatcher").setLevel(logging.WARNING)
    # aiohttp access logs are not useful here either.
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    _configured = True
