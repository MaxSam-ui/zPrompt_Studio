"""Send large, rarely changing values to the page only when they change."""
import functools

import gradio as gr


def only_changes(*positions):
    """Decorate a streaming handler: at these output positions, a text equal to the
    last one sent in the same run becomes a no-op update."""
    def decorate(handler):
        @functools.wraps(handler)
        def wrapper(*args, **kwargs):
            sent = {}
            stream = handler(*args, **kwargs)
            try:
                for row in stream:
                    row = list(row)
                    for position in positions:
                        value = row[position]
                        if not isinstance(value, str):
                            continue
                        if sent.get(position) == value:
                            row[position] = gr.skip()
                        else:
                            sent[position] = value
                    yield tuple(row)
            finally:
                stream.close()
        return wrapper
    return decorate
