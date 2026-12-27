# invalid_pack
Partially valid import (SYNTHETIC test data). 6 valid responses (2 prompts x 3 engines) plus 4 invalid response lines and 1 orphan citation.

Expected (import with source_kind `synthetic`):
- HTTP success with partial outcome; 6 responses imported.
- Rejected: line with truncated/malformed JSON (`malformed_json`), response missing `response_id` (`missing_field`), engine `Bing Copilot` (`invalid_engine`),
  response with unknown prompt_id `fp_999` (`unknown_prompt`), citation for unknown response_id (`unknown_response`).
- Rejections are listed with line number and reason; valid records are not blocked.
