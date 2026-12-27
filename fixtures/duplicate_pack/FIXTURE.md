# duplicate_pack
Assumes `data_synthetic` has ALREADY been imported. Responses are copied byte-for-byte from it (SYNTHETIC test data).

Expected (import with source_kind `synthetic`):
- `sr_001_chatgpt`, `sr_003_gemini`, `sr_004_google_ai_mode`: identical content hash -> `reused` (linked to new dataset, not re-inserted).
- `sr_004_chatgpt`: same id, DIFFERENT answer text -> rejected `duplicate_conflict`; original row unchanged.
- `fr_dup_new`: new id, appears twice in the file -> first accepted (new), second rejected `duplicate_in_payload`.
- Prompts and the citations for the reused responses are also identical copies (reused).
