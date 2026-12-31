# One-Page Writeup — Self-Improving AI News Crossword Engine

> **Status:** Template pre-filled with architecture, design decisions, and dry-run verification notes. Replace the `[TBD — fill from live run]` fields after executing `python run_loop.py` with your `GEMINI_API_KEY` and inspecting `outputs/improvement_log.md`.

## 1. Key Choices

- **Strict separation between grid geometry and LLM creativity:** LLMs are unreliable at enforcing 9×9 crossword topology, numbering, and zero accidental runs. Instead, the creator LLM only proposes grounded `(answer, clue, topic, source)` candidates (18–24 per day), and a deterministic backtracking packer (`grid_builder.py`) guarantees 100% `check_puzzle.py` compliance (exactly 8 words, connected, standard left-to-right/top-to-bottom numbering, no accidental 2+ letter runs).
- **Explicit, inspectable strategy state (`strategy.json`):** Rather than mutating Python code or keeping opaque prompt history, everything the creator learns lives in structured JSON: `topic_targets` (summing to 8), `difficulty_by_topic` (0.1–0.95), `word_length_range`, `clue_style`, and `learned_rules`. This makes every round's change auditable and trivially freezable before the 3 unseen final days.
- **Hard persona information isolation:** `news_fetcher.load_persona_view` enforces that each persona (`sports_fan`, `entertainment_fan`, `current_affairs_fan`) receives `full_text` only for its home topic and headlines (`title` only) for all other topics. The player agent is stateless, never sees answers or grid letters of unsolved words, and enforces exact miss-streak limits (`3`, `4`, `6`).
- **Single-command reproducibility:** `python run_loop.py` executes all 5 training rounds, logs every change to `outputs/improvement_log.json` and `outputs/improvement_log.md`, freezes the strategy, generates `final-1.json`..`final-3.json`, and validates all 8 puzzles with `check_puzzle.py`.

## 2. What We Rejected

- **Having the LLM draw the 9×9 grid directly:** Rejected because even strong models frequently create illegal touching words (accidental 2-letter runs), disconnected islands, or wrong `row`/`col`/numbering IDs.
- **Optimizing by letting the improver edit the player or peek at future news:** Rejected because it defeats the self-improvement goal. `improver.py` sees only play outcomes (`words_solved`, `gave_up`, per-topic solve rates, word lengths solved vs. missed) and updates only `strategy.json`.
- **Making clues trivial so nobody ever gives up:** Rejected because a puzzle where every persona scores 8/8 misses the assignment's 5–6 word sweet spot. The improver pushes *up* when a persona struggles/gives up and *tightens* difficulty when a persona breezes through too easily.
- **Caching synthetic dry-run news into `data/news/`:** Rejected so offline testing can never pollute real December 2026 RSS caches.

## 3. What the Creator Learned

*(Fill exact round-by-round lessons from `outputs/improvement_log.md` after live Gemini run.)*

- **Starting policy (`strategy.json` v1):** `[TBD — e.g., topic_targets S/E/C = 2/3/3, difficulty 0.5/0.5/0.5, length [4, 8]]`
- **Key adjustments observed across Rounds 1–5:**
  - *Topic balance:* `[TBD — how topic_targets shifted to protect sports_fan (3-miss limit) while challenging current_affairs_fan (6-miss limit)]`
  - *Clue style & specificity:* `[TBD — exact learned_rules added by improver.py]`
  - *Difficulty & word length calibration:* `[TBD — how difficulty_by_topic and word_length_range moved]`

## 4. Did It Improve?

| Run Phase | Date(s) | sports_fan (lim 3) | entertainment_fan (lim 4) | current_affairs_fan (lim 6) | Any `gave_up`? |
|---|---|---:|---:|---:|---|
| Round 1 (baseline) | `[TBD]` | `[TBD]/8` | `[TBD]/8` | `[TBD]/8` | `[TBD]` |
| Round 5 (final train) | `[TBD]` | `[TBD]/8` | `[TBD]/8` | `[TBD]/8` | `[TBD]` |
| `final-1` (frozen) | `[TBD]` | `[TBD]/8` | `[TBD]/8` | `[TBD]/8` | `[TBD]` |
| `final-2` (frozen) | `[TBD]` | `[TBD]/8` | `[TBD]/8` | `[TBD]/8` | `[TBD]` |
| `final-3` (frozen) | `[TBD]` | `[TBD]/8` | `[TBD]/8` | `[TBD]/8` | `[TBD]` |

- **Honest verdict:** `[TBD — state clearly whether scores converged toward 5–6/8 with fewer gave_up events on unseen days, or note where variance across real news days remained.]`

## 5. Where Our Player Agent Is Unlike a Real Person

- **No crossing-letter deduction during solving:** A real crossword solver uses already-solved crossing letters (`_ I _ K _ T`) to unlock unfamiliar topics. Our player solves from clues, word length, and its persona news view without reading crossing grid cells (ensuring strict fairness and no accidental leaks).
- **Fixed topic-first scan order:** Real players jump around dynamically based on confidence, clue length, or partial letters rather than strictly following a deterministic topic-first order.
- **Mechanical miss-streak quitting:** Human fatigue is gradual and influenced by sunk cost, clue wit, and partial progress; our agent stops the instant `streak == LIMIT[persona]` (`3`, `4`, or `6`).
- **World-knowledge mismatch:** An LLM persona draws on broad pretraining knowledge, so it may recognize common news vocabulary even when restricted to headlines—or conversely fail on breaking December 2026 names outside its headline snippet.
- **Uniform attention to articles:** Real readers skim headlines, forget details, and bring personal bias; our persona receives clean, structured `full_text` for its assigned topic on every puzzle.
