"""Worked example for the adapter SDK.

A complete adapter for a small hypothetical JSON API, kept deliberately short so it can be copied:

    POST {endpoint}/v1/complete   {"model", "prompt", "max_tokens"}  ->  {"completion", "tokens": {"in", "out"}}
    GET  {endpoint}/v1/models     ->  {"models": ["name", ...]}

To add a real provider: copy this file, change the wire mapping, register the class in
``cp_gateway.catalog.ADAPTERS`` and run ``cp_gateway.contract.run_contract`` against a fixture transport
(see tests/contract/test_gateway_contract.py). Only what the provider really supports goes into
``capabilities``; the router never asks an adapter for something it did not declare.
"""

from __future__ import annotations

import time
from typing import ClassVar

from ..sdk import Adapter
from ..types import Capabilities, GenerateRequest, GenerateResult, ModelInfo, Usage


class ExampleAdapter(Adapter):
    kind: ClassVar[str] = "example"
    capabilities: ClassVar[Capabilities] = Capabilities(stream=False, structured_output=True, model_discovery=True,
                                                        notes=("teaching example for the adapter SDK",))
    docs: ClassVar[str] = "docs/adapters.md"

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        system = req.system or ""
        if req.json_schema is not None:  # no native structured output: ask by instruction, validate in finish()
            system = (system + "\n\n" + self.schema_instruction(req)).strip()
        prompt = "\n\n".join(([system] if system else []) + [f"{m.role}: {m.content}" for m in req.messages])
        data = await self.post_json(f"{self.base}/v1/complete",
                                    {"model": self.model(req), "prompt": prompt, "max_tokens": req.max_tokens})
        tokens = data.get("tokens") or {}
        res = GenerateResult(text=str(data.get("completion", "")),
                             usage=Usage(input_tokens=int(tokens.get("in") or 0), output_tokens=int(tokens.get("out") or 0)))
        return self.finish(req, res, t0)  # fills provider, model, latency, cost and structured output

    async def list_models(self) -> list[ModelInfo]:
        data = await self.get_json(f"{self.base}/v1/models")
        return [ModelInfo(id=str(m)) for m in data.get("models") or []]
