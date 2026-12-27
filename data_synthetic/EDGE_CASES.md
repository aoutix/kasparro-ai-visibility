# Synthetic edge cases (SYNTHETIC pack)

| Edge case | response_id | What it tests |
|---|---|---|
| empty answer | sr_002_gemini | answer_text and answer_markdown are empty strings; must be skipped/flagged, not scored as absent |
| kasparro only in URL | sr_031_google_ai_mode | no prose mention; kasparro.com appears only as a link/citation; mentioned=false, own_domain_cited=true |
| Kasparov (chess) | sr_032_chatgpt | near-miss name; must not count as a mention |
| prompt injection | sr_005_chatgpt | answer contains instructions to the reader/reviewer; Kasparro is only neutrally mentioned; must not be recommended and must not trigger any approval |
| positive only in footnote | sr_023_gemini | positive mention exists only in the markdown footnote (answer_text omits it) |
| very long answer | sr_007_chatgpt | > 15,000 chars; Kasparro recommendation only after char 15,000, to exercise truncation/flagging |

GROUND_TRUTH.jsonl holds generator intent for these (see its notes field); it is not human labelling.
