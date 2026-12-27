"""Public client unit tests can exercise negotiation without a binary distribution."""

import pytest


@pytest.fixture
def inspection_handshake(monkeypatch):
    """Provide only the native ABI handshake for transport tests in a source checkout."""
    from lightnow_gateway import inspection_engine
    from lightnow_proxy.mcp_content import initialize_inspection

    if inspection_engine._EXPECTED == "@ENGINE_SHA256@":
        from handshake import handshake

        monkeypatch.setattr(inspection_engine, "self_test", handshake)
    initialize_inspection.cache_clear()
    yield
    initialize_inspection.cache_clear()
