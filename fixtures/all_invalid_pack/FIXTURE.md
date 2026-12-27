# all_invalid_pack
Every response is invalid (bad engine, unknown prompt, missing id). SYNTHETIC test data.

Expected: the whole import is refused with HTTP 422 `no_valid_records`; nothing is persisted (no dataset row, no prompts/responses/citations).
