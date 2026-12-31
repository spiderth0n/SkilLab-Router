"""SkilLab-Router: SPEEK's nervous system.

Receive a request (for example from the Ved voice assistant), classify the intent, select a skill from
SkilLab-SKILLS, pass context into it, execute it, check the result with the Sentinel healers and return a
conversational, speech-ready result with suggested next options.

    >>> from skillab_router import Router
    >>> result = Router().route("Write a cold email to a new sales lead")
    >>> result.skill["id"], result.speech, result.next_options
"""

from __future__ import annotations

__version__ = "0.1.0"

from .catalog import Catalog, Skill, load_catalog
from .classify import Intent, KeywordClassifier
from .config import RouterConfig
from .providers import FakeProvider, make_provider
from .router import Router, RouteResult
from .speech import to_speech

__all__ = [
    "Catalog",
    "FakeProvider",
    "Intent",
    "KeywordClassifier",
    "RouteResult",
    "Router",
    "RouterConfig",
    "Skill",
    "__version__",
    "load_catalog",
    "make_provider",
    "to_speech",
]
from . import discovery
