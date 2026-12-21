"""Configuração padronizada de logging da aplicação."""

from __future__ import annotations

import logging


def setup_logging(level: str = "INFO") -> logging.Logger:
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()

    if not root_logger.handlers:
        logging.basicConfig(
            level=numeric_level,
            format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            handlers=[logging.StreamHandler()],
        )
    else:
        root_logger.setLevel(numeric_level)

    logger = logging.getLogger("GrimCoachMediaAPI")
    logger.setLevel(numeric_level)
    return logger
