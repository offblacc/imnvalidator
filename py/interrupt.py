# interrupt.py - Ctrl+C (SIGINT) and kill (SIGTERM) handling
# First signal: ask the user to wait, stop all simulations, exit. Ctrl+C after that: quit immediately.

import os
import signal
from contextlib import contextmanager

_first_signal = None
_quit_now = False # Ctrl+C after the first signal
_deferring = False # inside deferred()
_pending = False # first signal came inside deferred()
_reason = ''


def _handler(signum, frame):
    global _first_signal, _quit_now, _pending
    if _first_signal is None:
        _first_signal = signum
        what, again = ("Interrupted", " again") if signum == signal.SIGINT else ("Terminated", "")
        # print() is not safe here, the signal may have interrupted another print()
        os.write(2, (f"\n{what}, please wait for a graceful exit{_reason}."
                     f"\nPress Ctrl+C{again} to quit immediately (might leave simulations running).\n").encode())
        if _deferring:
            _pending = True
            return
    elif signum == signal.SIGTERM:
        return # can be sent twice in a row (e.g. by timeout), so it never forces; kill -9 does
    else:
        _quit_now = True
    raise KeyboardInterrupt


def install():
    """Raise KeyboardInterrupt right away on Ctrl+C or kill. The default asyncio handler
    waits for the running step to finish, and ours block (pexpect, time.sleep).
    """
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler: # else it's ignored on purpose
        signal.signal(signal.SIGINT, _handler)
    if signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
        signal.signal(signal.SIGTERM, _handler)


def quit_now() -> bool:
    """True if the user pressed Ctrl+C again instead of waiting for cleanup."""
    return _quit_now


def exit_code() -> int:
    """What shells use for a signal: 130 for Ctrl+C, 143 for kill."""
    return 128 + _first_signal


@contextmanager
def deferred(reason: str = ''):
    """Hold back the first signal until the block is done, Ctrl+C after that goes through.
    Used around IMUNES starting/stopping, because IMUNES can't clean up an
    experiment that was cut off halfway. When nested, the outermost one counts.
    """
    global _deferring, _pending, _reason
    if _deferring:
        yield
        return

    _deferring, _pending, _reason = True, False, reason
    try:
        yield
    except Exception:
        if _pending: # the user wants out, don't let callers carry on after a failure
            raise KeyboardInterrupt
        raise
    finally:
        _deferring, _reason = False, ''
    if _pending:
        raise KeyboardInterrupt
