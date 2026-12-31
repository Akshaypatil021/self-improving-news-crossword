# Self-Improving AI News Crossword Engine

An automated, single-command pipeline that builds daily 9×9, 8-word crosswords from real news articles, simulates three distinct reader personas playing them, diagnoses failures, evolves the creator's strategy over **5 self-improvement rounds**, and then evaluates the **frozen learned strategy** on **3 unseen final days**.

## Requirements

- Python 3.10+ (tested on Python 3.14 via `uv`)
- A Gemini API key (`GEMINI_API_KEY`) for live runs (optional for `--dry-run`)

## Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
   (Or with `uv`: `uv pip install -r requirements.txt`.)

2. Configure environment variables:
   ```bash
   copy .env.example .env
   ```
   Edit `.env` and set:
   ```env
   GEMINI_API_KEY=your_gemini_api_key_here
   GEMINI_MODEL=gemini-2.5-flash
   ```
   Never commit `.env` (it is already in `.gitignore`).

## Usage

### 1. Live self-improvement run (default)

Fetches real news via RSS, uses Gemini for puzzle creation / persona play / strategy improvement, runs 5 training rounds, freezes the learned strategy, and writes `outputs/final-1.json`, `outputs/final-2.json`, and `outputs/final-3.json`:

```bash
python run_loop.py
```

To target specific unseen dates before the deadline (for example, Dec 31–Jan 2):

```bash
python run_loop.py --train-dates 2026-12-23,2026-12-24,2026-12-25,2026-12-26,2026-12-27 --final-dates 2026-12-31,2027-01-01,2027-01-02
```

### 2. Offline dry-run (no API credits required)

Runs the full 5-round + 3-final-day loop using deterministic mock calls (`use_mock=True`). If real news is not cached under `data/news/<date>.json`, synthetic December 2026 fallback articles are used in memory (never written to `data/news/`):

```bash
python run_loop.py --dry-run
```

### 3. Validate outputs with `check_puzzle.py`

`run_loop.py` validates every round and final puzzle automatically, and you can also run the provided validator directly:

```bash
python check_puzzle.py outputs/final-1.json outputs/final-2.json outputs/final-3.json
```

To validate the 5 training rounds as well:

```bash
python check_puzzle.py outputs/rounds/round-1.json outputs/rounds/round-2.json outputs/rounds/round-3.json outputs/rounds/round-4.json outputs/rounds/round-5.json
```

## Outputs

After running `python run_loop.py`, `outputs/` contains:

- `rounds/round-1.json` … `rounds/round-5.json` — the 5 self-improvement puzzles + plays
- `learned_strategy.json` — final evolved creator strategy (frozen before the final run)
- `improvement_log.json` — structured metrics, persona results, and strategy diffs per round
- `improvement_log.md` — human-readable summary of all 5 training rounds and 3 final puzzles
- `final-1.json`, `final-2.json`, `final-3.json` — 3 unseen-day puzzles generated with the frozen strategy

## Architecture

| File | Responsibility |
|---|---|
| `news_fetcher.py` | Fetches/caches daily RSS news (`sports`, `entertainment`, `current_affairs`) and enforces strict persona views via `load_persona_view`. |
| `grid_builder.py` | Deterministic backtracking 9×9 grid packer guaranteeing exactly 8 connected words, standard numbering, and zero accidental runs. |
| `llm_client.py` | Gemini wrapper reading `GEMINI_API_KEY` from `.env`, supporting `google-genai` or stdlib REST, plus offline mock mode. |
| `strategy.json` | Initial Round 1 creator policy (topic targets, difficulty per topic, word length range, clue style, learned rules). |
| `creator_agent.py` | Generates grounded candidate words/clues from daily news, filters invalid clues/answers, and builds a valid grid. |
| `player_agent.py` | Fixed, stateless persona simulator enforcing exact miss streak limits (`3`/`4`/`6`) and strict topic information isolation. |
| `improver.py` | Reads only play telemetry and updates the creator strategy toward 5–6 words solved per persona without giving up. |
| `run_loop.py` | Orchestrates all 5 training rounds, saves logs, freezes strategy, generates 3 final puzzles, and runs `check_puzzle.py`. |
| `check_puzzle.py` | Assignment validator (unmodified). |

## CLI Options (`run_loop.py`)

- `--dry-run` — offline mock mode with in-memory synthetic Dec 2026 fallback news if uncached
- `--train-dates` — 5 comma-separated `YYYY-MM-DD` dates (default: `2026-12-23..2026-12-27`)
- `--final-dates` — 3 comma-separated unseen `YYYY-MM-DD` dates (default: `2026-12-28..2026-12-30`)
- `--out-dir` — output folder (default: `outputs`)
- `--strategy` — optional initial strategy JSON path (default: `strategy.json`)
- `--seed` — base integer seed for deterministic grid layout (default: `42`)
