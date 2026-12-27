# Fixtures (controlled failure scenarios, all SYNTHETIC)

Regenerate with `.venv/bin/python scripts/make_synthetic_pack.py` (also rebuilds data_synthetic/).

| Fixture | Purpose | Expected outcome |
|---|---|---|
| invalid_pack | partial failure | 6 valid responses imported; malformed JSON, missing response_id, engine "Bing Copilot", unknown prompt_id, orphan citation each rejected with a reason |
| all_invalid_pack | nothing valid | whole import refused, 422 `no_valid_records`, nothing persisted |
| duplicate_pack | duplicate policy (needs data_synthetic imported first) | 3 `reused`; 1 `duplicate_conflict`; 1 new accepted + its repeat `duplicate_in_payload` |
| real_label_mismatch | provenance guard | import as `real_pack` refused; as `synthetic` accepted |

Each directory has `data/{prompts,responses,citations}.jsonl` and a FIXTURE.md.
