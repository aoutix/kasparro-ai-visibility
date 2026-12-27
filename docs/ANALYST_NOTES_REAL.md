Analyst notes (added to the draft by the analyst before submission; dated 2026-12-17)

For the marketing/growth lead. Snapshot: 50 prompts x 3 engines, captured 31 Jul 2026 (India, English, DataForSEO). One answer per prompt and engine, so this is a snapshot, not a ranking. Labels come from one recorded run of a local model (qwen2.5:14b-instruct); 149 of 150 answers were analysed and 1 failed (the model's output was cut off at the length limit), which is excluded from rates, not scored as zero.

What the numbers say
- Prompts 001-025 name Kasparro; 026-050 are generic category questions. Kasparro is named in 71/74 analysed branded answers (expected: the user asked about it) and in 0/75 generic answers on every engine. Discovery, not description, is the main gap.
- When asked by name, engines recommend Kasparro in 6/74 branded answers, and 18/71 answers that mention it add doubt (little independent evidence, very new, a competitor preferred). ChatGPT carries most of the doubt (13 of 18); Gemini none.
- 9/150 answers give the reader information about Kaspr, a different product (LinkedIn contact data); 3 Gemini answers are only about Kaspr. 2 more answers only say "not Kaspr", and 9 cite Kaspr pages without naming it; neither is counted as confusion.
- How sure: on 20 blind-labelled answers the classifier matched the gold score (AI-labelled, blind to system output) exactly in 17; it misses some mild doubt (negative recall 0.60), so 18/71 is more likely an undercount than an overcount. One of the 6 recommendations (Gemini 017, "Buy Kasparro if:") is in an answer that describes Kaspr under Kasparro's name, so 5/74 is the safer count of genuine recommendations.

Accuracy check against dated references (docs/ACCURACY_CHECK.json; AI-assisted, to be confirmed by the analyst, not exhaustive; cited pages not opened)
- Contradicts Kasparro's archived homepage description (which names ChatGPT, Claude, Perplexity, Gemini and Copilot): Google AI Mode on prompt 010 says Kasparro "appears to be missing major AI models like Anthropic's Claude and Google's Gemini"; ChatGPT on prompt 006 says it found no public documentation that Kasparro tracks Copilot.
- Unverified prices: ChatGPT 016 states "starts at ₹49,999" (third-party site); Gemini 016 gives an ACV of "$10,000 to $30,000" (job listing). Neither appears in the supplied references.
- Consistent: Gemini 010 (covers Gemini and Claude); the ChatGPT answer to 023 that US and India brands can sign up (homepage areaServed "Worldwide").
- A company page shows what the company says; it does not independently prove a capability.

What would change these conclusions
- Repeat captures of the same 50 prompts showing Kasparro in generic answers would weaken D1; opening the cited sources may show the doubt in D2 is accurate (a real trust gap) rather than a representation problem; Kaspr answers disappearing on re-capture would weaken D3.
- A different classifier changes the counts of recommendations (2 to 14 across three local models) and doubt (7 to 18), but not D1 (mention detection is deterministic), and all three models give the same three diagnostics: see the cross-model table in eval/results/report_real_compare.md.
