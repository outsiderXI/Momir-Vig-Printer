"""
Thermal printer access.

All printing goes through a single background queue so that several phones
(plus the console) can send jobs at once without fighting over the USB
device. ``print_image`` keeps its old blocking behaviour for the console.
"""

import itertools
import logging
import threading
import time
from collections import deque
from pathlib import Path

from config import (
    IMAGE_DIR,
    PRINTER_BACKEND,
    PRINTER_PRODUCT_ID,
    PRINTER_PROFILE,
    PRINTER_VENDOR_ID,
)

log = logging.getLogger(__name__)

POST_PRINT_FEED_LINES = 2
COPY_PAUSE_SECONDS = 0.3


# --------------------------------------------------------------------------
# Low-level device
# --------------------------------------------------------------------------
class _LogPrinter:
    """Stand-in printer for development (MOMIR_PRINTER=dummy)."""

    def image(self, path, **_):
        log.info("[dummy printer] image %s", path)
        time.sleep(0.5)

    def text(self, txt):
        log.info("[dummy printer] text %r", txt)

    def qr(self, data, **_):
        log.info("[dummy printer] qr %r", data)

    def set(self, **_):
        pass

    set_with_default = set

    def feed(self, n=1):
        pass

    def cut(self):
        pass

    def close(self):
        pass


def _open_printer():
    if PRINTER_BACKEND == "dummy":
        return _LogPrinter()
    from escpos.printer import Usb

    return Usb(PRINTER_VENDOR_ID, PRINTER_PRODUCT_ID, profile=PRINTER_PROFILE)


def _resolve_image_path(card_id_or_path):
    """Accept a filesystem path or a card id cached in IMAGE_DIR."""
    path = Path(str(card_id_or_path))
    if path.exists():
        return path
    for ext in (".png", ".jpg"):
        candidate = IMAGE_DIR / f"{card_id_or_path}{ext}"
        if candidate.exists():
            return candidate
    return None


def _set_style(printer, **style):
    setter = getattr(printer, "set_with_default", None) or printer.set
    try:
        setter(**style)
    except TypeError:
        printer.set(**style)


def _finish(printer):
    for action in (lambda: printer.feed(POST_PRINT_FEED_LINES), printer.cut):
        try:
            action()
        except Exception:
            pass


def _print_slip(printer, slip):
    """Print a list of ('title'|'text'|'small'|'qr'|'feed', value) entries."""
    for kind, value in slip:
        if kind == "title":
            _set_style(printer, align="center", bold=True, double_height=True, double_width=True)
            printer.text(f"{value}\n")
        elif kind == "text":
            _set_style(printer, align="center")
            printer.text(f"{value}\n")
        elif kind == "small":
            _set_style(printer, align="center", font="b")
            printer.text(f"{value}\n")
        elif kind == "qr":
            _set_style(printer, align="center")
            try:
                printer.qr(value, size=7, center=True)
            except TypeError:
                printer.qr(value, size=7)
        elif kind == "feed":
            printer.text("\n" * int(value))
    _set_style(printer, align="left")


# --------------------------------------------------------------------------
# Queue
# --------------------------------------------------------------------------
class PrintJob:
    _ids = itertools.count(1)

    def __init__(self, label, images=None, slip=None, copies=1):
        self.id = next(self._ids)
        self.label = label
        self.images = images or []
        self.slip = slip
        self.copies = max(1, int(copies))
        self.status = "queued"
        self.error = None
        self.progress = 0
        self.created = time.time()
        self.done_event = threading.Event()

    def to_dict(self):
        return {
            "id": self.id,
            "label": self.label,
            "copies": self.copies,
            "status": self.status,
            "progress": self.progress,
            "error": self.error,
            "created": self.created,
        }


class PrintQueue:
    def __init__(self, retries=3, retry_delay=1.0):
        self.retries = retries
        self.retry_delay = retry_delay
        self._pending = deque()
        self._history = deque(maxlen=25)
        self._cond = threading.Condition()
        self._thread = None
        self.last_error = None
        self.last_success = None

    # ---- public API ------------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="print-queue", daemon=True)
            self._thread.start()

    def submit(self, job):
        self.start()
        with self._cond:
            self._pending.append(job)
            self._history.appendleft(job)
            self._cond.notify()
        return job

    def submit_image(self, path, label, copies=1):
        return self.submit(PrintJob(label, images=[path], copies=copies))

    def submit_slip(self, label, slip):
        return self.submit(PrintJob(label, slip=slip))

    def jobs(self):
        with self._cond:
            return [j.to_dict() for j in self._history]

    def pending_count(self):
        with self._cond:
            return len(self._pending)

    def status(self):
        return {
            "online": self.last_error is None,
            "last_error": self.last_error,
            "last_success": self.last_success,
            "pending": self.pending_count(),
        }

    # ---- worker ----------------------------------------------------------
    def _run(self):
        while True:
            with self._cond:
                while not self._pending:
                    self._cond.wait()
                job = self._pending.popleft()
            job.status = "printing"
            try:
                self._execute(job)
                job.status = "done"
                self.last_error = None
                self.last_success = time.time()
            except Exception as e:
                job.status = "failed"
                job.error = str(e) or e.__class__.__name__
                self.last_error = job.error
                log.error("Print job %s (%s) failed: %s", job.id, job.label, job.error)
            finally:
                job.done_event.set()

    def _execute(self, job):
        paths = []
        for img in job.images:
            path = _resolve_image_path(img)
            if not path:
                raise FileNotFoundError(f"Image not found: {img}")
            paths.append(path)

        for copy in range(job.copies):
            self._with_printer(lambda p: self._print_once(p, job, paths))
            job.progress = copy + 1
            if copy + 1 < job.copies:
                time.sleep(COPY_PAUSE_SECONDS)

    @staticmethod
    def _print_once(printer, job, paths):
        if job.slip:
            _print_slip(printer, job.slip)
        for path in paths:
            printer.image(str(path))
        _finish(printer)

    def _with_printer(self, action):
        last_error = None
        for attempt in range(1, self.retries + 1):
            printer = None
            try:
                printer = _open_printer()
                action(printer)
                return
            except Exception as e:
                last_error = e
                log.warning("Printer attempt %s/%s failed: %s", attempt, self.retries, e)
                if attempt < self.retries:
                    time.sleep(self.retry_delay)
            finally:
                if printer is not None:
                    try:
                        printer.close()
                    except Exception:
                        pass
        raise RuntimeError(f"Printer unavailable after {self.retries} attempts: {last_error}")


PRINT_QUEUE = PrintQueue()


def print_image(card_id_or_path, copies=1, label=None, wait=True, timeout=120):
    """Queue an image; by default block until printed. Returns True on success."""
    path = _resolve_image_path(card_id_or_path)
    if not path:
        log.error("Image not found: %s", card_id_or_path)
        return False
    job = PRINT_QUEUE.submit_image(path, label or path.stem, copies=copies)
    if not wait:
        return True
    job.done_event.wait(timeout)
    return job.status == "done"
