"""Run coroutines on the GTK main loop."""

import asyncio
import sys
import traceback

from gi.events import GLibEventLoopPolicy

_running = set()
# Must be in place before the application runs, so import this module early.
_policy = GLibEventLoopPolicy()
asyncio.set_event_loop_policy(_policy)


def spawn(coroutine, expected=()):
    """Start a coroutine and keep it alive. Cancel the returned task to stop it.

    Errors of an `expected` kind are for whoever waits for the task.
    """
    task = _policy.get_event_loop().create_task(coroutine)
    _running.add(task)
    task.add_done_callback(lambda task: _finished(task, expected))
    return task


def _finished(task, expected):
    _running.discard(task)
    if not task.cancelled() and task.exception() and not isinstance(task.exception(), expected):
        # Only the location. A message could contain private text.
        error = task.exception()
        place = traceback.extract_tb(error.__traceback__)[-1]
        print(f"Unexpected {type(error).__name__} at {place.filename}:{place.lineno}", file=sys.stderr)
