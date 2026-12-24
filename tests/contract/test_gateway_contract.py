"""Adapter contract suite, run for every registered provider kind.

Evidence label ``mock``: each adapter talks to a wire-format simulator through a fixture transport.
This shows the mapping to and from the documented wire format, error normalisation, streaming and the
egress boundary. It does not show that the vendor's real service accepts the request.
"""

from __future__ import annotations

import pytest
from cp_gateway.catalog import ADAPTERS
from cp_gateway.contract import run_contract


@pytest.mark.evidence("mock")
@pytest.mark.parametrize("kind", sorted(ADAPTERS))
async def test_adapter_contract(kind: str) -> None:
    checks = await run_contract(kind)
    assert checks, "the contract ran no checks"
    failed = [f"{c.name}: {c.detail}" for c in checks if not c.passed]
    assert not failed, failed
    names = {c.name for c in checks}
    caps = ADAPTERS[kind].capabilities
    # every declared capability was exercised
    assert ("generate.text" in names) == caps.generate
    assert ("stream.text" in names) == (caps.generate and caps.stream)
    assert ("structured.parsed" in names) == caps.structured_output
    assert ("tools.call_returned" in names) == caps.tool_calls
    assert ("embeddings.shape" in names) == caps.embeddings
    assert ("models.listed" in names) == caps.model_discovery
    if kind != "builtin":
        assert "egress.local_only" in names and "errors.timeout" in names
