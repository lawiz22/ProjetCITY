"""Backwards-compatible alias for :mod:`app.services.ai_service`."""
from __future__ import annotations

from .ai_service import (  # noqa: F401
    PROMPTS_DIR,
    add_tokens,
    fetch_models,
    generate_city,
    load_prompt,
    load_settings,
    reset_tokens,
    save_settings,
    test_connection,
)
