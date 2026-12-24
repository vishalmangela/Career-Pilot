# LLM provider wire formats — checked against vendor documentation on 2026-12-24

Source: a read-only research pass over vendor-owned documentation pages (URLs listed per provider).
Nothing here was exercised against a live endpoint. Adapters built from these notes carry the evidence
label `mock` until an authorised live run is recorded. Items marked **NOT VERIFIED** were not stated on
any page that could be opened.

## Changes that break adapters written from older knowledge

- Anthropic: current `anthropic-version` is `2026-10-21`; on it `temperature`, `top_p`, `top_k` return 400.
  Auth is `Authorization: Bearer <key>` (`x-api-key` is a legacy fallback). Structured output is `output_config.format`.
- OpenAI: `max_tokens` is deprecated → `max_completion_tokens`; `developer` role replaces `system` on reasoning models.
- Gemini: REST structured output is `generationConfig.responseFormat.text.{mimeType,schema}`; embedding options are
  nested under `embedContentConfig`; function-call `id` and `thoughtSignature` must be echoed back.
- Azure OpenAI: `/openai/v1/` is GA and needs no `api-version`. Last dated GA is `2024-10-21`.
- Bedrock: bearer API keys are documented. Structured output is `outputConfig.textFormat` (schema as a JSON *string*).
- DeepSeek: models are `deepseek-flash`, `deepseek-v4-pro`. No `json_schema` response format.
- vLLM: `guided_*` removed in v0.12.0 → `structured_outputs.{json,regex,choice,grammar}`.
- Hugging Face: feature-extraction task page deprecated in favour of `POST /v1/embeddings`.

## OpenAI
Base `https://api.openai.com/v1` · `Authorization: Bearer` · `POST /chat/completions`, `POST /embeddings`, `GET /models`.
Request `{"model","messages":[{"role":"developer|system|user|assistant|tool","content"}],"max_completion_tokens"}`.
Response `choices[0].message.{content,refusal,tool_calls}`, `finish_reason` `stop|length|tool_calls|content_filter`,
`usage.{prompt_tokens,completion_tokens,total_tokens}`.
Structured: `response_format:{"type":"json_schema","json_schema":{"name","schema","strict":true}}` (name ≤64 chars `[A-Za-z0-9_-]`).
Tools: `tools:[{"type":"function","function":{"name","description","parameters","strict"}}]`; `tool_choice` `none|auto|required`;
response `message.tool_calls:[{"id","type":"function","function":{"name","arguments":"<JSON string>"}}]`;
result `{"role":"tool","tool_call_id","content"}`.
Streaming: SSE `data: {chat.completion.chunk}` … `data: [DONE]`; deltas in `choices[].delta.{content,tool_calls[{index,id?,function{name?,arguments}}]}`;
usage only with `stream_options:{"include_usage":true}` as a final chunk with `choices: []`.
Embeddings `{"model","input":str|[..],"dimensions"}` → `data[].embedding`, `usage.prompt_tokens`. Models → `data[].id`.
NOT VERIFIED: literal named-function `tool_choice`, JSON-mode shape.
Docs: developers.openai.com/api/reference/resources/chat , …/embeddings/methods/create , …/models/methods/list , /api/docs/guides/structured-outputs

## Anthropic
Base `https://api.anthropic.com` · `POST /v1/messages`, `GET /v1/models` · headers `Authorization: Bearer <key>` (or `x-api-key`),
`anthropic-version: 2026-10-21`, `content-type: application/json`.
Request `{"model","max_tokens","system":str|[{"type":"text","text"}],"messages":[{"role":"user|assistant","content":str|blocks}]}`.
Do **not** send `temperature/top_p/top_k` on `2026-10-21`. `output_config.effort` `low|medium|high|xhigh|max`. Expect `thinking` blocks in `content`.
Response `content:[{"type":"text","text"}|{"type":"tool_use","id","name","input"}|{"type":"thinking",…}]`,
`stop_reason` `end_turn|max_tokens|stop_sequence|tool_use|pause_turn|refusal|model_context_window_exceeded|schema_enforcement_failed`,
`usage.{input_tokens,output_tokens,cache_creation_input_tokens,cache_read_input_tokens}` (total input = sum of the three input fields).
Tools `tools:[{"name","description","input_schema","strict"?}]`; `tool_choice` `{"type":"auto|any|none"}` or `{"type":"tool","name"}`;
result in next user message `{"type":"tool_result","tool_use_id","content"}`.
Structured: `output_config:{"format":{"type":"json_schema","schema":{…}}}`; discard the response on `schema_enforcement_failed`.
Streaming: named SSE events, no `[DONE]`: `message_start` → `content_block_start` / `content_block_delta` (`text_delta{text}`,
`input_json_delta{partial_json}`, `thinking_delta`, `signature_delta`) / `content_block_stop` → `message_delta` (`delta.stop_reason`,
cumulative `usage.output_tokens`) → `message_stop`; `ping` and `error` anywhere.
Models `GET /v1/models?limit=&after_id=` → `data[].{id,display_name,max_input_tokens,max_tokens}`, `has_more`, `last_id`.
Model IDs on the page: `claude-fable-5-2`, `claude-opus-5-6`, `claude-sonnet-5-6`, `claude-haiku-5-5`.
Docs: platform.claude.com/docs/en/api/messages/create , /api/versioning , /api/migration-2026-10-21 , /build-with-claude/streaming , /api/models/list

## Google Gemini API
Base `https://generativelanguage.googleapis.com` · `x-goog-api-key` header · paths under `/v1beta`:
`POST /models/{model}:generateContent`, `:streamGenerateContent?alt=sse`, `:embedContent`, `GET /models?pageSize=&pageToken=`.
Request `{"systemInstruction":{"parts":[{"text"}]},"contents":[{"role":"user|model","parts":[{"text"}]}],"generationConfig":{"maxOutputTokens","temperature"}}`.
Response `candidates[0].content.parts[].text`, `finishReason` (`STOP`, `MAX_TOKENS`, `SAFETY`, …),
`usageMetadata.{promptTokenCount,candidatesTokenCount,thoughtsTokenCount,totalTokenCount}`.
Structured: `generationConfig.responseFormat.text.{mimeType:"APPLICATION_JSON",schema}` (older `responseMimeType`+`responseJsonSchema` still listed).
Tools: `tools:[{"functionDeclarations":[{"name","description","parameters"}]}]`, `toolConfig.functionCallingConfig.mode` `AUTO|ANY|NONE|VALIDATED`;
response part `{"functionCall":{"id","name","args"},"thoughtSignature"}`; result `{"role":"user","parts":[{"functionResponse":{"id","name","response"}}]}`.
Streaming: each SSE `data:` is a GenerateContentResponse; the last carries `finishReason` and `usageMetadata`.
Embeddings `{"model":"models/gemini-embedding-2","content":{"parts":[{"text"}]},"embedContentConfig":{"taskType","outputDimensionality"}}` → `embedding.values`.
Models → `models[].{name:"models/…",displayName,inputTokenLimit,outputTokenLimit,supportedGenerationMethods}`, `nextPageToken`.
Docs: aistudio.google.com/api-reference/generate-content.md , /embeddings/embed-content.md , /models/list-models.md , /docs/structured-output.md , /docs/function-calling.md

## Azure OpenAI
v1 (GA): `https://{resource}.openai.azure.com/openai/v1/` + `chat/completions` | `embeddings`; no `api-version`; body `model` = deployment name; OpenAI schema.
Legacy: `…/openai/deployments/{deployment}/chat/completions?api-version=2024-10-21` (api-version required).
Auth: `api-key: <key>` or `Authorization: Bearer <Entra token>` (scope `https://ai.azure.com/.default`, legacy `https://cognitiveservices.azure.com/.default`).
Docs: learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle , /azure/foundry/openai/reference

## Amazon Bedrock
Runtime `https://bedrock-runtime.{region}.amazonaws.com` · `POST /model/{modelId}/converse`, `/converse-stream`, `/invoke`;
control plane `GET https://bedrock.{region}.amazonaws.com/foundation-models`.
Auth: SigV4 with service name `bedrock` (+ `X-Amz-Security-Token` for temporary credentials), or `Authorization: Bearer <Bedrock API key>` on the runtime.
Converse request `{"system":[{"text"}],"messages":[{"role","content":[{"text"}]}],"inferenceConfig":{"maxTokens","temperature","topP","stopSequences"}}`.
Response `output.message.content[].text`, `stopReason` `end_turn|tool_use|max_tokens|stop_sequence|guardrail_intervened|content_filtered|…`,
`usage.{inputTokens,outputTokens,totalTokens}`.
Tools `toolConfig:{"tools":[{"toolSpec":{"name","description","inputSchema":{"json":{…}}}}],"toolChoice":{"auto":{}}|{"any":{}}|{"tool":{"name"}}}`;
response block `{"toolUse":{"toolUseId","name","input"}}`; result `{"toolResult":{"toolUseId","content":[{"text"}|{"json"}],"status"}}`.
Structured `outputConfig:{"textFormat":{"type":"json_schema","structure":{"jsonSchema":{"schema":"<string>","name"}}}}` (every object needs
`additionalProperties:false`; first use may take ~90 s → read timeout ≥ 120 s).
Streaming is AWS EventStream (binary), events `messageStart`, `contentBlockStart`, `contentBlockDelta{delta:{text|toolUse:{input}}}`, `contentBlockStop`,
`messageStop{stopReason}`, `metadata{usage}`. Frame layout NOT VERIFIED from a page (implemented from the public event-stream encoding; contract-tested with fixtures only).
Embeddings: `POST /model/amazon.titan-embed-text-v2:0/invoke` `{"inputText","dimensions":1024|512|256,"normalize":true}` → `{"embedding","inputTextTokenCount"}`.
Models → `modelSummaries[].{modelId,modelName,providerName,outputModalities,responseStreamingSupported}`.
NOT VERIFIED: API keys against the control plane; URL-encoding rule for `modelId` with `:`.
Docs: docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html , …ConverseStream.html , …InvokeModel.html , /userguide/api-keys.html , /userguide/structured-output.html

## Google Vertex AI
`POST https://{region}-aiplatform.googleapis.com/v1/projects/{P}/locations/{region}/publishers/google/models/{MODEL}:generateContent`
(global host `aiplatform.googleapis.com`), `:streamGenerateContent`. Auth `Authorization: Bearer <OAuth access token>` (scope `cloud-platform`).
Body and response as Gemini (`contents`, `systemInstruction`, `tools`, `generationConfig` with `responseMimeType` + `responseSchema`).
Embeddings: `…/models/gemini-embedding-001:predict` `{"instances":[{"content","task_type"}],"parameters":{"outputDimensionality"}}` →
`predictions[].embeddings.values` (one input per request for `gemini-embedding-001`).
NOT VERIFIED: `?alt=sse` on Vertex; API-key/express mode.
Docs: docs.cloud.google.com/vertex-ai/generative-ai/docs/model-reference/inference , …/text-embeddings-api

## OpenAI-compatible family
| Provider | Base URL | Notes |
|---|---|---|
| DeepSeek | `https://api.deepseek.com` (`/chat/completions`, `/models`) | `max_tokens`; `response_format` only `text|json_object`; `message.reasoning_content`; no embeddings; usage on the last content chunk |
| Mistral | `https://api.mistral.ai/v1` | `max_tokens`, `random_seed`; `tool_choice` adds `any`; json_schema supported; embeddings `mistral-embed`; models may be a bare array |
| Groq | `https://api.groq.com/openai/v1` | `max_completion_tokens`; `n` must be 1; no logprobs/penalties; embeddings NOT VERIFIED |
| OpenRouter | `https://openrouter.ai/api/v1` | optional `HTTP-Referer`, `X-OpenRouter-Title`; SSE comment lines start with `:`; mid-stream errors arrive as a chunk with top-level `error`; `usage.cost` |
| LM Studio | `http://localhost:1234/v1` | auth off by default; json_schema structured output; `stream_options` NOT VERIFIED |
| vLLM | `http://localhost:8000/v1` | optional bearer key; `structured_outputs` or `response_format` json_schema |
| Hugging Face | `https://router.huggingface.co/v1` | bearer `hf_…`; model suffix `:fastest|:cheapest|:<provider>`; `/embeddings` |
| Ollama (compat) | `http://localhost:11434/v1` | key required but ignored; no `tool_choice` |

## Cohere
`POST https://api.cohere.com/v2/chat`, `/v2/embed` · bearer. Request `{"model","messages":[{"role":"system|user|assistant|tool","content"}],"stream":false,"max_tokens","temperature"}`.
Response `message.content:[{"type":"text","text"}]`, `finish_reason` `COMPLETE|STOP_SEQUENCE|MAX_TOKENS|TOOL_CALL|ERROR|TIMEOUT`,
`usage.tokens.{input_tokens,output_tokens}`. Tools use the OpenAI function shape; response `message.tool_calls[].function.{name,arguments}`.
`response_format:{"type":"json_object","json_schema":{…}}` (not combinable with tools).
Streaming SSE events `message-start`, `content-delta` (`delta.message.content.text`), `tool-call-start|delta|end`, `message-end` (`delta.finish_reason`, `delta.usage`).
Embed `{"model","input_type":"search_document|search_query|…","texts":[..],"embedding_types":["float"]}` → `embeddings.float[][]` (≤ 96 texts).
Docs: docs.cohere.com/reference/chat , /reference/chat-stream , /reference/embed

## Ollama (native)
Base `http://localhost:11434` · `POST /api/chat`, `/api/generate`, `/api/embed`, `GET /api/tags` · no auth locally.
Chat `{"model","messages","stream":false,"format":"json"|{schema},"options":{"temperature","num_predict"},"tools"}` →
`{"message":{"role","content","tool_calls"},"done":true,"done_reason","prompt_eval_count","eval_count"}`.
Streaming is NDJSON (one object per line; final has `done:true`). Tool calls have no `id`; `arguments` is an object; result `{"role":"tool","tool_name","content"}`.
Embed `{"model","input":str|[..]}` → `{"embeddings":[[..]],"prompt_eval_count"}`. Tags → `models[].{name,model,size,details}`.
Docs: docs.ollama.com/api/chat.md , /api/embed.md , /api/tags.md , /capabilities/structured-outputs.md
