# real_label_mismatch
Tiny pack whose records all carry `"synthetic": true`.

Expected: importing it with source_kind `real_pack` is refused (synthetic records must not be labelled as real; error code e.g. `synthetic_marked_real`),
nothing persisted. Importing with source_kind `synthetic` succeeds (1 prompt, 3 responses, 1 citation).
