"""Consume model output without hiding worker failures or waiting forever."""
from queue import Empty
from threading import Event, Lock, Thread
from time import monotonic

# Held while a model generates, so that its memory is never freed under it.
MODEL_IN_USE = Lock()


def stream_generation(generate, kwargs, streamer, should_stop, timeout=None,
                      timeout_message='The language model stopped responding.'):
    """The streamer must have a short queue timeout; timeout limits idle time."""
    cancelled = Event()
    errors = []
    # A local stop flag stays set even if a later request resets global state.
    kwargs['stopping_criteria'].append(lambda *a, **k: cancelled.is_set())

    def worker():
        try:
            with MODEL_IN_USE:
                if not cancelled.is_set() and not should_stop():
                    generate(**kwargs)
        except Exception as exc:
            errors.append(exc)
        finally:
            streamer.end()

    thread = Thread(target=worker, daemon=True)
    thread.start()
    last_output = monotonic()
    try:
        while not should_stop():
            if errors:
                raise errors[0]
            try:
                chunk = next(streamer)
            except Empty:
                if timeout is not None and monotonic() - last_output >= timeout:
                    raise TimeoutError(timeout_message)
                continue
            except StopIteration:
                if errors:
                    raise errors[0]
                break
            if chunk:
                last_output = monotonic()
                yield chunk
    finally:
        cancelled.set()
        thread.join(timeout=3.0)
