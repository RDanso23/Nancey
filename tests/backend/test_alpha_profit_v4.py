from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.schemas import (
    AccountSnapshot,
    AlphaAssessment if False else AccountSnapshot,
)
