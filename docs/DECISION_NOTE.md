# Decision note: Kasparro AI-visibility snapshot (run of 31 Jul 2026)

**What the data shows.** Kasparro is named in 71/74 analysed answers to the 25 branded prompts and in **0/75 answers to the 25
generic ones**, on all three engines. It is recommended in 6/74. Coverage: 150 eligible, 149 analysed, 1 failed (malformed
output, listed, not scored). **D1 (loss):** invisible in generic discovery; 29/75 generic answers name other vendors (most
often Peec AI, Semrush, Profound, Ahrefs). **D2 (risk):** 18/71 mentions add doubt or prefer a competitor (ChatGPT 13, Google
AI Mode 5). **D3 (risk):** 9/150 answers give information about **Kaspr**, a LinkedIn contact-data tool; 3 Gemini answers are
only about Kaspr. An AI-assisted check against dated references (`docs/ACCURACY_CHECK.json`, for me to confirm) found 2
answers that contradict Kasparro's homepage and 2 unverified prices.

**Scoring (vis-v1, 0–100 per answer).** `100·(0.40·Presence + 0.30·Recommendation + 0.15·Position + 0.15·OwnCitation) − 30·Negative`,
clipped. Presence is deterministic code (Kaspr does not count). A local model judges recommendation, negative and position,
each needing a verbatim quote or it is dropped. Aggregates are num/den with Wilson intervals by engine, category and branded
vs generic; branded presence is never reported as a win. Diagnostics are ranked by a stated formula; code picks the quotes.

**Top remedy (R1): investigate first.** Review the pages cited in generic tool-discovery answers for whether Kasparro is
absent, mis-listed or off-fit (the prompts say B2B SaaS; the brand brief says D2C). Test: re-capture the same 50 prompts and
compare the generic mention rate (baseline 0/75) per engine with intervals. One snapshot cannot attribute change.

**Backend and review.** FastAPI and SQLite. Roles come from configured tokens; a role in a body is rejected. Same ID and hash
is reused; changed content is rejected. Edits need the current ETag (`If-Match`). Submit needs three diagnostics and three
remedies backed by verbatim quotes from the named engine, then freezes a hashed version; later edits create a new draft.
Export needs the latest version approved within 30 days under the current method versions (else 409); an older approved
version exports only by number, labelled `superseded_by`. Failures are visible, never zeros.

**Alternatives rejected:** model-only classification (counts belong in code), silent upserts (they hide changed data), a job
queue (a thread suffices for 150 answers), a hosted model (needs hiring-team approval).

**Failure → fix.** With `classify-v2`, qwen2.5:7b read "Peec AI has drawbacks" as negative for Kasparro and missed "Choose …
Kasparro … if you want better value". `classify-v3` says criticism must be about Kasparro and counts conditional
recommendations. The 7B model still failed, so before scoring blind labels I froze classify-v3 with qwen2.5:14b, the only
model passing all 4 tuning cases. Regression RR02 passes (`eval/FAILURE_LOG.md`).

**Evaluation.** On 20 random answers labelled by an AI agent blind to system output, the 14B pipeline matches the gold score
exactly in **17/20** (MAE 5.25) against 9/20 (24.75) for rules; qwen 7B gets 14/20 and Llama 8B 15/20. All three models give
the same three diagnostics; their recommended counts range 2–14 and negatives 7–18.

**Largest risk.** Recommendation and doubt counts depend on the classifier; the 14B model misses mild doubt (negative recall
0.60 on blind labels), so 18/71 is likely an undercount. D1 does not depend on the model.

**Omissions.** No run-to-run variance for one model, no cited-page inspection, no persistent job queue, one reviewer.

**Questions before release.** Will Kasparro approve a hosted model? Should a conditional endorsement count as a recommendation?
Does one reviewer suffice for client exports?

**AI assistance and time.** Built with Claude Code (Opus and Sonnet agents). Checks are 234 tests, a 23-step curl demo and a reproducible evaluation. Claude Code ran, largely
unattended, on 16 Dec 2026, about 14:25–19:50 UTC, and 17 Dec, about 05:09–05:36 UTC. My own active time was about 6 hours.
