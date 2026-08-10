"""RotatingFileHandler attach path in configure_logging()."""
from __future__ import annotations

import logging
from pathlib import Path


def test_logging_creates_file_when_path_set(monkeypatch, tmp_path: Path) -> None:
    log_file = tmp_path / "mrg.log"
    monkeypatch.setenv("LOG_FILE_PATH", str(log_file))
    monkeypatch.setenv("LOG_JSON", "false")

    from importlib import reload

    from mrg.config import get_settings

    get_settings.cache_clear()
    from mrg.utils import logging as logging_module

    reload(logging_module)

    logging_module.configure_logging()
    log = logging_module.get_logger("test")
    log.info("hello world")

    assert log_file.exists()


def test_logging_no_file_when_path_empty(monkeypatch) -> None:
    monkeypatch.setenv("LOG_FILE_PATH", "")
    monkeypatch.setenv("LOG_JSON", "false")

    from importlib import reload

    from mrg.config import get_settings

    get_settings.cache_clear()
    from mrg.utils import logging as logging_module

    reload(logging_module)

    root = logging.getLogger()
    handlers_before = list(root.handlers)
    logging_module.configure_logging()
    handlers_after = list(root.handlers)
    from logging.handlers import RotatingFileHandler

    new_handlers = [h for h in handlers_after if h not in handlers_before]
    rotating = [h for h in new_handlers if isinstance(h, RotatingFileHandler)]
    assert len(rotating) == 0


def test_logging_no_file_when_log_json_true(monkeypatch, tmp_path: Path) -> None:
    """In production mode (LOG_JSON=true), stdout is canonical; no file."""
    log_file = tmp_path / "mrg.log"
    monkeypatch.setenv("LOG_FILE_PATH", str(log_file))
    monkeypatch.setenv("LOG_JSON", "true")

    from importlib import reload

    from mrg.config import get_settings

    get_settings.cache_clear()
    from mrg.utils import logging as logging_module

    reload(logging_module)

    logging_module.configure_logging()
    log = logging_module.get_logger("test")
    log.info("hello world")

    assert not log_file.exists()
