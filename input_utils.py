import codecs
import os
import select
import sys
import termios
import tty


def _drain_escape_sequence(fd):
    """Swallow the rest of an arrow/function-key sequence (ESC [ A ...).

    Without this, pressing an arrow key looked like a bare ESC and quit the app.
    Returns True if a sequence was consumed, False for a real ESC press.
    """
    consumed = False
    while select.select([fd], [], [], 0.03)[0]:
        os.read(fd, 1)
        consumed = True
    return consumed


def esc_input(prompt="> "):
    """Line input where ESC (or Ctrl+C) cancels and returns None."""
    sys.stdout.write(prompt)
    sys.stdout.flush()

    if not sys.stdin.isatty():
        line = sys.stdin.readline()
        return None if line == "" else line.rstrip("\r\n")

    buf = ""
    fd = sys.stdin.fileno()
    # Read raw bytes straight from the fd: Python's buffered stdin could
    # swallow the tail of an escape sequence where select() can't see it.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
    old = termios.tcgetattr(fd)

    try:
        tty.setraw(fd)

        while True:
            data = os.read(fd, 1)
            if not data:
                return None
            ch = decoder.decode(data)
            if not ch:
                continue  # middle of a multi-byte character

            if ch == "\x1b":
                if _drain_escape_sequence(fd):
                    continue
                sys.stdout.write("\r\n")
                sys.stdout.flush()
                return None

            if ch in ("\x03", "\x04"):  # Ctrl+C / Ctrl+D
                sys.stdout.write("\r\n")
                sys.stdout.flush()
                return None

            if ch in ("\r", "\n"):
                sys.stdout.write("\r\n")
                sys.stdout.flush()
                return buf

            if ch in ("\x7f", "\x08"):
                if buf:
                    buf = buf[:-1]
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue

            if ch == "\x15":  # Ctrl+U clears the line
                sys.stdout.write("\b \b" * len(buf))
                sys.stdout.flush()
                buf = ""
                continue

            if ch.isprintable():
                buf += ch
                sys.stdout.write(ch)
                sys.stdout.flush()

    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
