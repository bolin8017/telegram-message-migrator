from unittest.mock import MagicMock

import pytest

from app.config import init_settings
from app.live_forwarder import LiveForwarder
from app.transfer_engine import TransferEngine

from .conftest import TEST_API_HASH, TEST_API_ID


@pytest.fixture(autouse=True)
def _setup_settings(monkeypatch):
    """Set required env vars and initialize settings for relay forward tests."""
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)
    init_settings()


def test_engine_has_relay_state():
    engine = TransferEngine(session_manager=MagicMock(), persist_checkpoints=False)
    assert engine._relay_source is None
    assert engine._relay_dest is None
    assert engine._pending_relay_ids == []
    assert engine._source_entity_a is None


def test_get_op_type_relay_forward():
    engine = TransferEngine(session_manager=MagicMock(), persist_checkpoints=False)
    engine._effective_mode = "relay_forward"
    assert engine._get_op_type(has_file=False) == "relay_forward"
    assert engine._get_op_type(has_file=True) == "relay_forward"


def test_get_op_type_forward_and_copy():
    engine = TransferEngine(session_manager=MagicMock(), persist_checkpoints=False)
    engine._effective_mode = "forward"
    assert engine._get_op_type(has_file=False) == "forward"
    engine._effective_mode = "copy"
    assert engine._get_op_type(has_file=True) == "copy_file"
    assert engine._get_op_type(has_file=False) == "copy_text"


def test_live_forwarder_has_relay_state():
    lf = LiveForwarder(session_manager=MagicMock())
    assert lf._relay_a is None
    assert lf._relay_b is None
    assert lf._pending_relay_ids == []
