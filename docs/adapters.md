# Adding a model or speech adapter

The gateway talks to every provider through one small class per wire format. This page shows how to add
one, how to describe an endpoint without writing code, and what the contract suite checks. Code lives in
`packages/ai_gateway/cp_gateway`.

| File | Purpose |
|---|---|
| `sdk.py` | `Adapter` base class: HTTP helpers, error normalisation, stream parsers |
| `types.py` | Neutral request and result types, `Capabilities`, `ProviderConfig`, `ProviderError` |
| `adapters/example.py` | A complete adapter in about forty lines, meant to be copied |
| `catalog.py` | `ADAPTERS` registry and `build_adapter` |
| `contract.py` | `run_contract` and the wire simulator it runs against |
| `egress.py` | The outbound policy every adapter's HTTP client enforces |
| `speech.py` | `SpeechAdapter` base class and the speech engines |

## Three ways to connect a model

1. **An OpenAI-compatible endpoint** needs no code. Add a provider of kind `openai_compat` (or `enterprise`,
   `vllm`, `lmstudio`, `huggingface`) in Providers and set its endpoint, model and credential reference.
2. **Any JSON-over-HTTP endpoint** needs no code either. Add a provider of kind `rest` and describe the wire
   format in its mapping:

   ```json
   {
     "path": "/generate",
     "request": {"model": "{{model}}", "input": "{{prompt}}", "limit": "{{max_tokens}}"},
     "text": "output.text",
     "input_tokens": "usage.in",
     "output_tokens": "usage.out",
     "embed": {"path": "/embed", "request": {"texts": "{{texts}}"}, "vectors": "data"},
     "models": {"path": "/models", "list": "items", "id": "name"}
   }
   ```

   Placeholders: `model`, `prompt` (the conversation flattened to text), `system`, `messages` (a list of
   role/content pairs), `max_tokens`, `temperature`, `texts`. Result paths are dotted. The mapping's paths are
   relative to the provider's endpoint and cannot leave it.
3. **A new wire format** needs an adapter class, described below.

## Writing an adapter

Copy `adapters/example.py`. An adapter declares what it is and what it can do, then maps one request.

```python
class ExampleAdapter(Adapter):
    kind = "example"
    capabilities = Capabilities(stream=False, structured_output=True, model_discovery=True)

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        data = await self.post_json(f"{self.base}/v1/complete",
                                    {"model": self.model(req), "prompt": ..., "max_tokens": req.max_tokens})
        res = GenerateResult(text=data["completion"], usage=Usage(input_tokens=..., output_tokens=...))
        return self.finish(req, res, t0)
```

Implement only what the provider has: `generate`, and where they exist `stream`, `embed` and `list_models`.
`health` has a default that uses `list_models` or a minimal request.

### Rules

* **Declare capabilities honestly.** `Capabilities` has `generate`, `stream`, `structured_output`, `embeddings`,
  `tool_calls` and `model_discovery`. The router never asks an adapter for something it did not declare, and
  the interface shows an undeclared operation as unsupported instead of failing at run time.
* **Use the client you are given.** It is built by `egress.guarded_client`, which validates the destination,
  rejects private and link-local addresses unless they are listed, pins the connection to the validated address
  and enforces local-only mode. An adapter that opens its own connection bypasses all of that and will not be
  accepted.
* **Credentials** arrive in `cfg.credential` just before a call, and go only into headers (`auth_headers()`).
  Never put them in a URL, a log line or an error message.
* **Errors** are raised as `ProviderError(kind, ...)`. `self.fail(response)` and `self.wrap(exception)` do the
  mapping. Kinds: `auth`, `rate_limit`, `timeout`, `unavailable`, `bad_request`, `not_found`, `blocked`,
  `bad_output`, `unsupported`, `cancelled`, `budget`, `circuit_open`, `refusal`. Only `rate_limit`, `timeout`
  and `unavailable` are retried or failed over.
* **Structured output**: when the provider has no native JSON mode, append `self.schema_instruction(req)` to the
  system prompt. `self.finish()` parses and validates the result against the schema and raises `bad_output`
  when it does not match; it also fills provider, model, latency and cost.
* **Log nothing.** Prompts and answers can contain personal data. Usage and timings are recorded by the
  gateway, not by adapters.

### Registering

Add the class to `ADAPTERS` in `catalog.py`. Provider settings (endpoint, credential reference, auth type,
region, model, deployment, API version, context and output limits, temperature, timeout, rate limits, prices,
budgets, privacy class, priority) are generic and need no change.

## The contract suite

```python
from cp_gateway.contract import run_contract

checks = await run_contract("example")
assert all(c.passed for c in checks), [c for c in checks if not c.passed]
```

`tests/contract/test_gateway_contract.py` runs this for every registered kind. For each capability the adapter
declares, the suite checks:

* a plain request returns the expected text, finish reason and token usage, names its provider and marks the
  cost as an estimate;
* the credential is sent in a header and never in the URL;
* streaming arrives incrementally and ends with usage and an end event;
* structured output is parsed against the schema;
* a tool call is returned with typed arguments, the tool result round-trips, and tool calls also work while
  streaming;
* embeddings return one vector per text;
* model discovery lists models and the health check succeeds;
* an authentication failure, a rate limit (with its retry-after), an outage, a timeout and a non-JSON body each
  map to the right `ProviderError` kind and the right retry decision;
* local-only mode blocks a cloud destination before a socket opens; a cloud provider cannot reach a private
  address; a provider declared local is refused when its host resolves to a public address, and may reach a
  private one.

The suite runs against `WireSimulator`, which answers in each provider family's documented wire format. A new
kind needs a handler there: add a method named `_<kind>` to `WireSimulator` (see `_example`), or pass your own
simulator with `run_contract(kind, simulator=...)`.

Passing the contract shows that the adapter speaks the documented format and that errors, streaming and the
outbound policy behave. It does not show that the real service accepts the request. That needs an authorised
live run with a real credential, and is recorded separately: every adapter in this repository is `mock` or
`sandbox` evidence and reports `live_verified: false` until such a run exists.

## Speech adapters

Speech engines follow the same pattern with `SpeechAdapter` in `speech.py`:

```python
class MyEngine(SpeechAdapter):
    kind = "my_engine"
    label = "My engine"
    capabilities = SpeechCapabilities(interim=False, word_times=True, vocabulary_hints=True)

    async def transcribe(self, audio, *, language="en", hints=None, diarize=False) -> Transcript:
        r = await self.send("POST", f"{self.base}/v1/recognize", headers={...}, content=audio.wav())
        data = self.parse(r)
        return self.result(data["text"], language)
```

Register it in `SPEECH_ADAPTERS`. `SpeechCapabilities` declares interim results, word timings, speaker labels,
vocabulary hints, whether the engine is local, the longest audio per request and the languages. `self.send`
applies the same outbound policy and error mapping as model adapters. An endpoint that returns JSON can also be
configured without code as kind `custom`, with dotted paths for the text and the segments.

`tests/contract/test_speech_adapters.py` checks every engine's request against its vendor's documented format
using recorded shapes. As with models, none has run against the real service.

## Before you open a pull request

* `ruff check packages tests`
* `pytest tests/contract -q`
* The adapter's `docs` attribute points at the vendor page you implemented from, and `capabilities.notes`
  states any limits a user should see.
