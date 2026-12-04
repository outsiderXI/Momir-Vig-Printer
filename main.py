"""
Momir Vig Printer entry point.

    python3 main.py               # web app + console UI (if run on a terminal)
    python3 main.py --headless    # web app only (no keyboard/monitor)
    python3 main.py --dev         # laptop mode: fake Wi-Fi, dummy printer, port 8080

The web app, Wi-Fi manager, print queue and card sync all start in the
background immediately, so phones can connect while the (long) first card
download is still running.
"""

import argparse
import logging
import os
import sys
import threading


def parse_args():
    parser = argparse.ArgumentParser(description="Momir Vig thermal card printer")
    parser.add_argument("--headless", action="store_true", help="don't start the console UI")
    parser.add_argument("--dev", action="store_true", help="fake Wi-Fi + dummy printer on port 8080")
    parser.add_argument("--port", type=int, help="web port (default 80)")
    return parser.parse_args()


def setup_logging(console_mode):
    import config

    handlers = [logging.FileHandler(config.LOG_FILE, encoding="utf-8")]
    # When the console UI owns the terminal, keep log lines out of it; they
    # still go to data/momir.log. Headless runs log to journald via stderr.
    if not console_mode:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main():
    args = parse_args()
    if args.dev:
        os.environ.setdefault("MOMIR_WIFI_BACKEND", "fake")
        os.environ.setdefault("MOMIR_PRINTER", "dummy")
        os.environ.setdefault("MOMIR_WEB_PORT", "8080")
        os.environ.setdefault("MOMIR_WIFI_BOOT_GRACE", "10")
    if args.port:
        os.environ["MOMIR_WEB_PORT"] = str(args.port)

    console_mode = not args.headless and sys.stdin.isatty()
    setup_logging(console_mode)

    # Imported after the environment is final, since config reads it.
    import config
    from services import Services
    from webapp import create_app, serve

    svc = Services().start()
    app = create_app(svc)

    if console_mode:
        threading.Thread(target=serve, args=(app,), kwargs={"port": config.WEB_PORT}, daemon=True).start()
        import console_ui

        console_ui.run(svc)
    else:
        serve(app, port=config.WEB_PORT)


if __name__ == "__main__":
    main()
