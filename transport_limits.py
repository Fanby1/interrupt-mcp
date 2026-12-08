"""One bounded message limit for both legs of the local App Server bridge."""
import os


def message_limit():
    # thread/resume includes saved turns; long research threads exceed 16 MiB.
    value = int(os.environ.get("INTERRUPT_MAX_MESSAGE_BYTES", 128 * 1024 * 1024))
    if value <= 0:
        raise ValueError("INTERRUPT_MAX_MESSAGE_BYTES must be a positive integer")
    return value
