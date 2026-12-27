SYNTHETIC PACK - not real data (see ../SYNTHETIC_NOTICE.txt)

prompts.jsonl    {prompt_id, prompt_text, synthetic}
responses.jsonl  {response_id, prompt_id, engine ("ChatGPT"|"Gemini"|"Google AI Mode"), model (null or "unknown"),
                  answer_text (plain text), answer_markdown, captured_at (simulated, 2026-07-31), location, language, synthetic}
citations.jsonl  {citation_id, response_id, url, title, position (1-based within source_type), source_type ("inline"|"sources_panel"),
                  published_at (always null = unknown), synthetic}
run.json         generator metadata, counts and edge-case ids.
Field names are a plausible guess at the real format; ingestion maps aliases.
