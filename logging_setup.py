"""
Shared logging configuration. Every phase of the pipeline writes to the same
log file (pipeline.log, append mode - never truncated, so a multi-day run
across several resumes keeps its full history) as well as the console.
"""
import logging
import os

LOG_PATH = os.path.join(os.path.dirname(__file__), "pipeline.log")


def get_logger(name):
    logger = logging.getLogger(name)
    if logger.handlers:  # already configured (e.g. called from multiple modules)
        return logger

    logger.setLevel(logging.INFO)
    logger.propagate = False  # BUG FIX: without this, messages also bubble up to
    # the root logger; if any dependency ever calls logging.basicConfig() (adding
    # a handler to root), every log line would print twice. Harmless today, but
    # a well-known logging footgun worth closing off given this pipeline runs
    # unattended for long periods.

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("%(message)s"))  # cleaner for terminal
    logger.addHandler(console_handler)

    return logger
