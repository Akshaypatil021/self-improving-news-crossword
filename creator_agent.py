"""Creator agent that builds grounded 9x9 news crosswords from a creator strategy."""

from __future__ import annotations

import json
import random
import re
from typing import Any

import grid_builder
import llm_client

VALID_TOPICS = {"sports", "entertainment", "current_affairs", "other"}
STOPWORDS = {
    "THE", "AND", "FOR", "WITH", "FROM", "INTO", "OVER", "AFTER", "BEFORE",
    "THAT", "THIS", "THESE", "THOSE", "WILL", "WOULD", "COULD", "SHOULD",
    "HAVE", "HAS", "HAD", "BEEN", "BEING", "ABOUT", "AGAINST", "BETWEEN",
    "THROUGH", "DURING", "UNDER", "ABOVE", "WHILE", "WHERE", "WHEN", "WHAT",
    "WHICH", "WHOSE", "THEIR", "THERE", "THEM", "THEY", "MORE", "MOST",
    "SOME", "MANY", "MUCH", "VERY", "JUST", "ONLY", "ALSO", "EVEN", "STILL",
    "BACK", "DOWN", "HERE", "NEWS", "SAID", "SAYS", "SAYING", "MADE", "MAKE",
    "YEAR", "YEARS", "WEEK", "WEEKS", "MONTH", "DAYS", "TODAY", "NEW", "NEXT",
    "LAST", "FIRST", "SECOND", "THIRD", "FOUR", "FIVE", "HIGH", "LOW", "OPEN",
    "PLAY", "GAME", "PLAN", "SHOW", "TIME", "PART", "WORK", "LIFE", "HOME",
    "CITY", "WORLD", "STATE", "TEAM", "SET", "WIN", "WINS", "WON", "LOST",
    "REPORT", "REPORTS", "SAYS", "OFFICIAL", "OFFICIALS", "PEOPLE", "GROUP",
    "OUT", "OFF", "ALL", "ANY", "CAN", "NOT", "BUT", "WAS", "WERE", "ARE",
    "HIS", "HER", "ITS", "OUR", "YOUR", "WHO", "HOW", "WHY", "ONE", "TWO",
    "THREE", "LIVE", "READ", "UPDATE", "UPDATES", "VIDEO", "WATCH", "PHOTO",
    "DECEMBER", "JANUARY", "FEBRUARY", "MARCH", "APRIL", "JUNE", "JULY",
    "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER",
    "ACROSS", "AMONG", "UNTIL", "SINCE", "BEHIND", "AROUND", "ALONG", "BEYOND",
    "WITHIN", "WITHOUT", "AGAIN", "NEVER", "ALWAYS", "OFTEN", "MAYBE", "QUITE",
    "RATHER", "ALMOST", "ALREADY", "HOWEVER", "INSTEAD", "ANOTHER", "SEVERAL",
    "TOWARD", "TOWARDS", "DESPITE", "PENDING", "AMID", "USING", "EVERY", "OTHER",
}


def _normalize_clue_alpha(clue: str) -> str:
    return re.sub(r"[^a-z]", "", clue.lower())


def clue_contains_answer(answer: str, clue: str) -> bool:
    """Return True if answer appears inside normalized alpha-only clue text."""
    ans_low = answer.lower()
    return bool(ans_low) and ans_low in _normalize_clue_alpha(clue)


def filter_valid_articles(articles: list[dict[str, Any]], news_date: str) -> list[dict[str, Any]]:
    """Keep only articles that strictly satisfy check_puzzle source rules."""
    valid: list[dict[str, Any]] = []
    for art in articles:
        if not isinstance(art, dict):
            continue
        url = str(art.get("url", "")).strip()
        pub_date = str(art.get("published_date", "")).strip()
        topic = str(art.get("topic", "other")).strip()
        title = str(art.get("title", "")).strip()
        if not url.startswith("http"):
            continue
        if pub_date != news_date:
            continue
        if topic not in VALID_TOPICS:
            continue
        if not title:
            continue
        valid.append(art)
    return valid


def filter_candidates(
    raw_candidates: list[dict[str, Any]],
    valid_articles: list[dict[str, Any]],
    news_date: str,
    length_range: tuple[int, int] = (3, 9),
    seen_answers: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Strictly validate and bind candidates to verified news articles."""
    min_len, max_len = max(3, int(length_range[0])), min(9, int(length_range[1]))
    used = set(seen_answers) if seen_answers else set()
    by_url = {str(a["url"]).strip(): a for a in valid_articles}
    cleaned: list[dict[str, Any]] = []

    for item in raw_candidates:
        if not isinstance(item, dict):
            continue
        raw_answer = str(item.get("answer", "")).strip()
        if not re.fullmatch(r"[A-Za-z]+", raw_answer):
            continue
        answer = raw_answer.upper()
        if not (min_len <= len(answer) <= max_len):
            continue
        if answer in used:
            continue

        clue = str(item.get("clue", "")).strip()
        if len(clue) < 8:
            continue
        if clue_contains_answer(answer, clue):
            continue

        # Resolve source strictly from verified articles.
        art: dict[str, Any] | None = None
        if isinstance(item.get("article_index"), int):
            idx = item["article_index"]
            if 0 <= idx < len(valid_articles):
                art = valid_articles[idx]
        if art is None:
            url = str(item.get("source_url") or (item.get("source") or {}).get("url") or "").strip()
            art = by_url.get(url)
        if art is None:
            continue

        topic = str(art.get("topic", "other")).strip()
        if topic not in VALID_TOPICS:
            continue
        pub_date = str(art.get("published_date", "")).strip()
        url = str(art.get("url", "")).strip()
        if pub_date != news_date or not url.startswith("http"):
            continue

        used.add(answer)
        cleaned.append(
            {
                "answer": answer,
                "clue": clue,
                "topic": topic,
                "source": {
                    "title": str(art.get("title", "")).strip(),
                    "url": url,
                    "published_date": pub_date,
                },
            }
        )

    return cleaned


def _mask_word_in_text(text: str, answer: str) -> str:
    """Replace occurrences of answer (and simple inflections) with a blank phrase."""
    pattern = re.compile(rf"\b{re.escape(answer)}[a-zA-Z]{{0,3}}\b", re.IGNORECASE)
    masked = pattern.sub("____", text)
    # Double-check contiguous alpha substring wasn't left behind.
    if clue_contains_answer(answer, masked):
        return ""
    return re.sub(r"\s+", " ", masked).strip()


def _mock_generate_candidates(
    valid_articles: list[dict[str, Any]],
    strategy: dict[str, Any],
    seed: int | None = None,
) -> dict[str, Any]:
    """Offline candidate generator that extracts grounded words & clues from articles.

    Respects strategy difficulty_by_topic and word_length_range so dry-runs show
    meaningful round-over-round creator adaptation without touching the player.
    """
    rng = random.Random(seed if seed is not None else 42)
    diff_map = strategy.get("difficulty_by_topic") or {}
    len_range = strategy.get("word_length_range") or [4, 8]
    min_len = max(3, int(len_range[0]))
    max_len = min(9, int(len_range[1]))

    # Domain-flavored vague descriptors used when topic difficulty is higher.
    topic_label = {
        "sports": "In sports news",
        "entertainment": "In entertainment",
        "current_affairs": "In current affairs",
        "other": "In the news",
    }

    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()

    # Pass 1: pull strong headline words (easier / clearly headline-grounded),
    # then body words (harder when difficulty is elevated).
    indices = list(range(len(valid_articles)))
    rng.shuffle(indices)

    for idx in indices:
        art = valid_articles[idx]
        topic = art.get("topic", "other")
        title = str(art.get("title", "")).strip()
        summary = str(art.get("summary", "")).strip()
        full_text = str(art.get("full_text", "")).strip()
        difficulty = float(diff_map.get(topic, 0.5))

        title_words = [
            w.upper()
            for w in re.findall(r"[A-Za-z]{3,9}", title)
            if w.upper() not in STOPWORDS
        ]
        body_words = [
            w.upper()
            for w in re.findall(r"[A-Za-z]{3,9}", f"{summary} {full_text}")
            if w.upper() not in STOPWORDS and w.upper() not in title_words
        ]

        # Prioritize words matching current strategy word_length_range.
        def sort_key(word: str) -> tuple[int, int, str]:
            in_range = 0 if min_len <= len(word) <= max_len else 1
            # Higher difficulty slightly prefers longer words; lower prefers shorter.
            target_len = 4 + round(difficulty * 4)
            dist = abs(len(word) - target_len)
            return (in_range, dist, word)

        # Mix title words and (at higher difficulty) body words.
        if difficulty >= 0.7 and body_words:
            pool = sorted(set(body_words), key=sort_key)[:2] + sorted(set(title_words), key=sort_key)[:3]
        elif difficulty <= 0.35:
            pool = sorted(set(title_words), key=sort_key)[:4] + sorted(set(body_words), key=sort_key)[:1]
        else:
            pool = sorted(set(title_words), key=sort_key)[:3] + sorted(set(body_words), key=sort_key)[:2]

        for ans in pool:
            if ans in seen or not (3 <= len(ans) <= 9):
                continue

            # Craft clue grounded in the article without leaking the answer substring.
            if difficulty <= 0.45:
                # Easier: clear headline context with masked answer.
                base = _mask_word_in_text(title, ans)
                if base and "____" in base:
                    clue = f"Fill the headline blank: {base}"
                elif base:
                    clue = f"Key term in report: {base}"
                else:
                    clue = f"{topic_label.get(topic, 'News')} term linked to this story"
            elif difficulty >= 0.72:
                # Harder: indirect clue drawing from body/summary sentence.
                sentences = re.split(r"(?<=[.!?])\s+", f"{summary} {full_text}".strip())
                chosen_sent = ""
                for s in sentences:
                    if re.search(rf"\b{re.escape(ans)}\b", s, re.IGNORECASE) and len(s) >= 25:
                        chosen_sent = s
                        break
                if chosen_sent:
                    trimmed = chosen_sent[:110].rstrip(" ,;:")
                    base = _mask_word_in_text(trimmed, ans)
                    clue = f"{topic_label.get(topic, 'News')}: {base}" if base else ""
                else:
                    base = _mask_word_in_text(title, ans)
                    # Strip half the headline tokens to make it tougher/less direct.
                    tokens = base.split()
                    keep = " ".join(tokens[: max(4, len(tokens) // 2)])
                    clue = f"{topic_label.get(topic, 'News')} clue ({keep}...)" if base else ""
            else:
                # Moderate difficulty: paraphrased title/summary blank.
                source_line = title
                if ans.lower() not in title.lower():
                    sentences = re.split(r"(?<=[.!?])\s+", f"{summary} {full_text}".strip())
                    for s in sentences:
                        if re.search(rf"\b{re.escape(ans)}\b", s, re.IGNORECASE):
                            source_line = s[:110]
                            break
                base = _mask_word_in_text(source_line, ans)
                clue = f"{topic_label.get(topic, 'News')}: {base}" if base else ""

            if not clue or len(clue) < 10 or clue_contains_answer(ans, clue):
                continue

            seen.add(ans)
            candidates.append(
                {
                    "answer": ans,
                    "clue": clue,
                    "article_index": idx,
                    "topic": topic,
                }
            )
            if len(candidates) >= 30:
                return {"candidates": candidates}

    return {"candidates": candidates}


def _build_creator_prompt(
    valid_articles: list[dict[str, Any]],
    strategy: dict[str, Any],
    news_date: str,
    desired_count: int = 26,
    avoid_answers: set[str] | None = None,
) -> tuple[str, str]:
    """Construct system and user prompts for Gemini candidate generation."""
    system_prompt = (
        "You are an expert crossword puzzle creator specializing in daily news puzzles. "
        "Every answer and clue MUST be strictly grounded in the provided news articles. "
        "Respond with valid JSON only."
    )

    compact_articles = []
    for i, a in enumerate(valid_articles):
        compact_articles.append(
            {
                "article_index": i,
                "topic": a.get("topic"),
                "title": a.get("title"),
                "summary": (a.get("summary") or "")[:350],
                "excerpt": (a.get("full_text") or "")[:500],
            }
        )

    topic_targets = strategy.get("topic_targets") or {
        "sports": 2,
        "entertainment": 3,
        "current_affairs": 3,
        "other": 0,
    }
    difficulty = strategy.get("difficulty_by_topic") or {
        "sports": 0.5,
        "entertainment": 0.5,
        "current_affairs": 0.5,
    }
    len_range = strategy.get("word_length_range") or [4, 8]
    clue_style = strategy.get("clue_style", "")
    learned_rules = strategy.get("learned_rules") or []

    avoid_note = ""
    if avoid_answers:
        avoid_note = f"\nDo NOT reuse these answers: {sorted(avoid_answers)}\n"

    rules_block = "\n".join(f"- {r}" for r in learned_rules)
    prompt = f"""Generate {desired_count} crossword candidate words for news date {news_date}.

Target puzzle composition (8 words will be chosen to intersect on a 9x9 grid):
- Desired topic counts: {json.dumps(topic_targets)}
- Difficulty by topic (0.1=very accessible/headline-direct, 0.95=challenging/subtle): {json.dumps(difficulty)}
- Preferred word length range: {len_range[0]} to {len_range[1]} letters (include several 4-6 letter words rich in common letters A,E,I,O,R,S,T,N,L so the 9x9 grid crosses cleanly).

Clue style guidance:
{clue_style}

Learned rules to obey:
{rules_block}
{avoid_note}
Hard constraints (violations are rejected automatically):
1. `answer` MUST be a single word, uppercase letters A-Z only, length 3..9 (no spaces, hyphens, digits, or apostrophes).
2. `answer` MUST NOT appear anywhere inside `clue` as a substring when ignoring spaces and punctuation (case-insensitive).
3. `article_index` MUST be the exact integer index of the article the word & clue come from.
4. Balance candidates across sports, entertainment, and current_affairs (aim for at least 7-8 candidates per topic when articles permit).
5. Avoid obscure words unlikely to connect in a crossword.

Articles:
{json.dumps(compact_articles, ensure_ascii=False)}

Return JSON in this exact format:
{{
  "candidates": [
    {{
      "answer": "WICKET",
      "clue": "It fell on the final delivery to clinch a thrilling one-run victory",
      "article_index": 0
    }}
  ]
}}
"""
    return system_prompt, prompt


def _generate_candidate_pool(
    valid_articles: list[dict[str, Any]],
    strategy: dict[str, Any],
    news_date: str,
    use_mock: bool = False,
    seed: int | None = None,
    avoid_answers: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Call LLM (or mock) to generate raw candidate words + clues."""
    system_prompt, prompt = _build_creator_prompt(
        valid_articles=valid_articles,
        strategy=strategy,
        news_date=news_date,
        desired_count=26,
        avoid_answers=avoid_answers,
    )
    resp = llm_client.generate_json(
        prompt=prompt,
        system_prompt=system_prompt,
        temperature=0.5,
        mock_fn=lambda: _mock_generate_candidates(valid_articles, strategy, seed=seed),
        use_mock=use_mock,
    )
    if isinstance(resp, dict):
        raw = resp.get("candidates", [])
    elif isinstance(resp, list):
        raw = resp
    else:
        raw = []
    return raw if isinstance(raw, list) else []


def create_puzzle(
    puzzle_id: str,
    news_date: str,
    articles: list[dict[str, Any]],
    strategy: dict[str, Any],
    use_mock: bool = False,
    seed: int | None = None,
) -> dict[str, Any]:
    """Build a complete, valid 9x9 news crossword puzzle (with empty `plays`).

    Args:
        puzzle_id: Unique identifier (e.g. "round-1", "final-1").
        news_date: ISO date string "YYYY-MM-DD".
        articles: List of articles for `news_date` from news_fetcher.
        strategy: Current creator strategy dict (from strategy.json / improver).
        use_mock: If True, use offline deterministic generation instead of Gemini.
        seed: Optional integer seed for reproducible grid layout / mock sampling.

    Returns:
        Puzzle dict matching check_puzzle.py schema with `plays: []`.
    """
    valid_articles = filter_valid_articles(articles, news_date)
    if not valid_articles:
        raise ValueError(f"No valid articles found for news_date={news_date}.")

    len_range = strategy.get("word_length_range") or [4, 8]
    pref_range = (max(3, int(len_range[0])), min(9, int(len_range[1])))
    topic_targets = strategy.get("topic_targets") or {
        "sports": 2,
        "entertainment": 3,
        "current_affairs": 3,
        "other": 0,
    }

    pool: list[dict[str, Any]] = []
    seen_answers: set[str] = set()
    last_err: Exception | None = None

    for attempt in range(3):
        # First attempt uses strategy length range; retries widen to [3, 9] for grid flexibility.
        cur_range = pref_range if attempt == 0 else (3, 9)
        cur_seed = None if seed is None else seed + attempt * 17

        raw = _generate_candidate_pool(
            valid_articles=valid_articles,
            strategy=strategy,
            news_date=news_date,
            use_mock=use_mock,
            seed=cur_seed,
            avoid_answers=seen_answers if attempt > 0 else None,
        )
        added = filter_candidates(
            raw_candidates=raw,
            valid_articles=valid_articles,
            news_date=news_date,
            length_range=cur_range,
            seen_answers=seen_answers,
        )
        for cand in added:
            seen_answers.add(cand["answer"])
            pool.append(cand)

        if len(pool) >= 12:
            # Prefer strategy-range candidates first, keeping wider pool as backup.
            preferred = [c for c in pool if pref_range[0] <= len(c["answer"]) <= pref_range[1]]
            candidates_for_grid = preferred if len(preferred) >= 16 else pool
            try:
                grid, numbered_words = grid_builder.build_grid(
                    candidates=candidates_for_grid,
                    target_count=8,
                    size=9,
                    topic_targets=topic_targets,
                    seed=cur_seed,
                )
                return {
                    "puzzle_id": puzzle_id,
                    "news_date": news_date,
                    "grid": grid,
                    "words": numbered_words,
                    "plays": [],
                }
            except ValueError as exc:
                last_err = exc
                # Retry grid build with full pool before calling LLM again.
                if candidates_for_grid is not pool:
                    try:
                        grid, numbered_words = grid_builder.build_grid(
                            candidates=pool,
                            target_count=8,
                            size=9,
                            topic_targets=topic_targets,
                            seed=cur_seed,
                        )
                        return {
                            "puzzle_id": puzzle_id,
                            "news_date": news_date,
                            "grid": grid,
                            "words": numbered_words,
                            "plays": [],
                        }
                    except ValueError as exc2:
                        last_err = exc2

        # In mock mode, if still short, supplement directly with widened length range.
        if use_mock and len(pool) < 16:
            extra_raw = _mock_generate_candidates(valid_articles, {"difficulty_by_topic": strategy.get("difficulty_by_topic", {}), "word_length_range": [3, 9]}, seed=(seed or 0) + 101 + attempt)
            extra = filter_candidates(
                raw_candidates=extra_raw.get("candidates", []),
                valid_articles=valid_articles,
                news_date=news_date,
                length_range=(3, 9),
                seen_answers=seen_answers,
            )
            for cand in extra:
                seen_answers.add(cand["answer"])
                pool.append(cand)

    # Final fallback attempt across full pool with relaxed topic targets.
    if len(pool) >= 8:
        grid, numbered_words = grid_builder.build_grid(
            candidates=pool,
            target_count=8,
            size=9,
            topic_targets=None,
            seed=seed,
        )
        return {
            "puzzle_id": puzzle_id,
            "news_date": news_date,
            "grid": grid,
            "words": numbered_words,
            "plays": [],
        }

    raise ValueError(
        f"Failed to build valid 8-word crossword for {puzzle_id} ({news_date}); "
        f"only {len(pool)} valid candidates gathered. Last error: {last_err}"
    )
