"""FIXED, stateless player agent simulating 3 distinct news-reader personas.

IMPORTANT DESIGN INVARIANTS (never modified by improver.py):
1. Completely stateless: NO memory between puzzles, no disk reads/writes, no history.
2. Blind to answers & grid letters: solvers receive ONLY clue text, word length,
   word id/direction, and their allowed article view from
   `news_fetcher.load_persona_view(articles, persona)`.
   They NEVER receive `answer`, `source`, or `puzzle["grid"]`.
3. Enforces exact consecutive-miss limits matching check_puzzle.py:
     - sports_fan:          3 misses
     - entertainment_fan:   4 misses
     - current_affairs_fan: 6 misses
4. Attempt order rule (deterministic, documented for writeup):
   Each persona scans the clues using only its allowed article view, attempts
   clues matching its interest area / highest confidence first, and breaks ties
   in natural crossword order (`words` order). As soon as the miss streak reaches
   the persona's limit, the persona stops immediately (zero extra attempts).
"""

from __future__ import annotations

import json
import re
from typing import Any

import llm_client
import news_fetcher

PERSONA_ORDER = ("sports_fan", "entertainment_fan", "current_affairs_fan")
MISS_LIMIT = {
    "sports_fan": 3,
    "entertainment_fan": 4,
    "current_affairs_fan": 6,
}

PERSONA_DESCRIPTIONS = {
    "sports_fan": (
        "You are an avid sports fan. You read full sports articles every day, "
        "but only skim headlines for entertainment and current affairs. "
        "You lose patience quickly and quit after 3 misses in a row."
    ),
    "entertainment_fan": (
        "You are a dedicated entertainment fan (movies, music, TV, streaming, celebrities). "
        "You read full entertainment articles, but only skim headlines for sports and current affairs. "
        "You quit after 4 misses in a row."
    ),
    "current_affairs_fan": (
        "You are a patient current-affairs reader (politics, economy, policy, world news, science). "
        "You read full current-affairs articles, and only skim headlines for sports and entertainment. "
        "You stay persistent and quit after 6 misses in a row."
    ),
}

_STOPWORDS = {
    "the", "and", "for", "with", "from", "into", "over", "after", "before",
    "that", "this", "these", "those", "will", "would", "could", "should",
    "have", "has", "had", "been", "being", "about", "against", "between",
    "news", "clue", "fill", "blank", "headline", "report", "term", "linked",
    "story", "sports", "entertainment", "current", "affairs", "says", "said",
    "key", "its", "his", "her", "their", "one", "two", "new",
}


def _sanitize_guess(raw: Any) -> str:
    if raw is None:
        return ""
    return re.sub(r"[^A-Z]", "", str(raw).upper())


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z]{3,}", text.lower())
        if tok not in _STOPWORDS
    }


def _build_blind_clues(puzzle: dict[str, Any]) -> list[dict[str, Any]]:
    """Strip answers, sources, topics, and grid before handing clues to any solver."""
    blind: list[dict[str, Any]] = []
    for order_idx, w in enumerate(puzzle.get("words", [])):
        blind.append(
            {
                "id": w["id"],
                "direction": w["direction"],
                "length": len(w["answer"]),
                "clue": w["clue"],
                "_order": order_idx,
            }
        )
    return blind


def _mock_solve_persona(
    persona: str,
    blind_clues: list[dict[str, Any]],
    persona_view: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministic offline solver using ONLY blind clues and persona_view.

    Never sees `answer`, `topic`, `source`, or `grid`. Searches candidate words
    inside the persona's allowed article text (`full_text` for its own topic,
    `title` only for other topics) and matches against the clue context.
    """
    persona_topic = persona.replace("_fan", "")
    # Slightly different guessing sharpness per persona to mirror real reading habits.
    headline_bonus = {"sports_fan": 0.12, "entertainment_fan": 0.18, "current_affairs_fan": 0.22}[persona]

    guesses: list[dict[str, Any]] = []
    for entry in blind_clues:
        wid = entry["id"]
        target_len = int(entry["length"])
        clue = str(entry["clue"])
        clue_tokens = _tokenize(clue)
        has_blank = "____" in clue

        # Find best-matching article in the persona's allowed view.
        best_art: dict[str, Any] | None = None
        best_score = 0.0
        for art in persona_view:
            title = str(art.get("title", ""))
            summary = str(art.get("summary", ""))
            full_text = str(art.get("full_text", ""))
            is_own = art.get("topic") == persona_topic

            title_tokens = _tokenize(title)
            body_tokens = _tokenize(f"{summary} {full_text}") if is_own else set()

            title_overlap = len(clue_tokens & title_tokens)
            body_overlap = len(clue_tokens & body_tokens)
            denom = max(1, len(clue_tokens))
            score = (title_overlap * 1.4 + body_overlap * 0.9) / denom
            if is_own:
                score += 0.15
            if score > best_score:
                best_score = score
                best_art = art

        guess = ""
        interest_match = False
        confidence = 0.0

        if best_art is not None and best_score >= 0.25:
            is_own = best_art.get("topic") == persona_topic
            interest_match = is_own
            title = str(best_art.get("title", ""))
            full_scope = (
                f"{title} {best_art.get('summary', '')} {best_art.get('full_text', '')}"
                if is_own
                else title
            )
            # Extract candidate words of exact length that do NOT appear in the clue.
            clue_alpha = re.sub(r"[^a-z]", "", clue.lower())
            seen_cands: list[str] = []
            for raw_tok in re.findall(r"[A-Za-z]+", full_scope):
                up = raw_tok.upper()
                if len(up) != target_len:
                    continue
                if up.lower() in clue_alpha:
                    continue
                if up.lower() in _STOPWORDS:
                    continue
                if up not in seen_cands:
                    seen_cands.append(up)

            # For blanked headline clues, align by surrounding words directly inside full_scope.
            chosen = ""
            if has_blank and seen_cands:
                # Extract window of tokens immediately before/after "____".
                m = re.search(r"([A-Za-z0-9'\-]*)\s*____\s*([A-Za-z0-9'\-]*)", clue)
                if m:
                    left_ctx, right_ctx = m.group(1).lower(), m.group(2).lower()
                    scope_tokens = re.findall(r"[A-Za-z0-9'\-]+", full_scope)
                    for i, tok in enumerate(scope_tokens):
                        clean_tok = re.sub(r"[^A-Za-z]", "", tok).upper()
                        if len(clean_tok) != target_len or clean_tok.lower() in clue_alpha:
                            continue
                        prev_ok = (not left_ctx) or (i > 0 and left_ctx in scope_tokens[i - 1].lower())
                        next_ok = (not right_ctx) or (i + 1 < len(scope_tokens) and right_ctx in scope_tokens[i + 1].lower())
                        if prev_ok and next_ok:
                            chosen = clean_tok
                            break

            # Fallback heuristic: only commit if confident enough.
            if not chosen and seen_cands:
                # Easier headline match: higher overlap allows persona to pick the standout word.
                threshold = 0.55 if is_own else (0.85 - headline_bonus)
                # Penalize very long words for impatient personas without full text.
                if not is_own and target_len >= 8:
                    threshold += 0.25
                if best_score >= threshold:
                    chosen = seen_cands[0]

            if chosen:
                guess = chosen
                confidence = min(0.99, round(best_score + (0.2 if has_blank else 0.0), 2))
            else:
                confidence = round(best_score * 0.4, 2)

        guesses.append(
            {
                "word": wid,
                "guess": guess,
                "interest_match": interest_match,
                "confidence": confidence,
            }
        )

    return {"guesses": guesses}


def _build_player_prompt(
    persona: str,
    blind_clues: list[dict[str, Any]],
    persona_view: list[dict[str, Any]],
) -> tuple[str, str]:
    """Construct stateless prompt containing ONLY clues/lengths and persona news view."""
    system_prompt = (
        f"{PERSONA_DESCRIPTIONS[persona]} "
        "You solve crossword clues strictly from the clue text, answer length, "
        "and the news material you personally read below. Respond with valid JSON only."
    )

    public_clues = [
        {
            "id": c["id"],
            "direction": c["direction"],
            "length": c["length"],
            "clue": c["clue"],
        }
        for c in blind_clues
    ]

    # Compact article view strictly matching what load_persona_view permits.
    news_items = []
    for a in persona_view:
        item: dict[str, Any] = {
            "topic": a.get("topic"),
            "title": a.get("title"),
        }
        if a.get("summary"):
            item["summary"] = str(a["summary"])[:300]
        if a.get("full_text"):
            item["full_text"] = str(a["full_text"])[:700]
        news_items.append(item)

    prompt = f"""Solve these crossword clues as `{persona}`.
You only know what is in your allowed news reading below plus normal everyday general knowledge.
If you are not reasonably sure of a clue (especially outside your main interest), leave `"guess": ""` rather than inventing a wrong word—remember, guessing wrong also counts as a miss!

Clues (with exact letter count):
{json.dumps(public_clues, ensure_ascii=False)}

Your news reading (full text only for your interest topic; headlines only for other topics):
{json.dumps(news_items, ensure_ascii=False)}

Return JSON in this exact format, with one entry per clue id:
{{
  "guesses": [
    {{
      "word": "1A",
      "guess": "UPPERCASEANSWER",
      "interest_match": true,
      "confidence": 0.9
    }}
  ]
}}
"""
    return system_prompt, prompt


def _play_single_persona(
    persona: str,
    puzzle: dict[str, Any],
    articles: list[dict[str, Any]],
    use_mock: bool = False,
) -> dict[str, Any]:
    """Run one stateless persona attempt sequence against a puzzle."""
    blind_clues = _build_blind_clues(puzzle)
    persona_view = news_fetcher.load_persona_view(articles, persona)

    system_prompt, prompt = _build_player_prompt(persona, blind_clues, persona_view)
    response = llm_client.generate_json(
        prompt=prompt,
        system_prompt=system_prompt,
        temperature=0.1,
        mock_fn=lambda: _mock_solve_persona(persona, blind_clues, persona_view),
        use_mock=use_mock,
    )

    raw_guesses = response.get("guesses", []) if isinstance(response, dict) else response
    guess_map: dict[str, dict[str, Any]] = {}
    if isinstance(raw_guesses, list):
        for g in raw_guesses:
            if not isinstance(g, dict):
                continue
            wid = str(g.get("word", "")).strip()
            if wid:
                guess_map[wid] = {
                    "guess": _sanitize_guess(g.get("guess", "")),
                    "interest_match": bool(g.get("interest_match", False)),
                    "confidence": float(g.get("confidence", 0.0) or 0.0),
                }

    # Deterministic realistic attempt order:
    # 1) interest-topic clues first, 2) highest confidence, 3) natural crossword order.
    ordered_clues = sorted(
        blind_clues,
        key=lambda c: (
            0 if guess_map.get(c["id"], {}).get("interest_match") else 1,
            -guess_map.get(c["id"], {}).get("confidence", 0.0),
            c["_order"],
        ),
    )

    # Referee scoring (answers are accessed ONLY here, never passed to solver).
    answers_by_id = {w["id"]: w["answer"] for w in puzzle["words"]}
    limit = MISS_LIMIT[persona]
    streak = 0
    solved: set[str] = set()
    attempts: list[dict[str, str]] = []

    for clue in ordered_clues:
        if streak >= limit:
            break
        wid = clue["id"]
        guess = guess_map.get(wid, {}).get("guess", "")
        attempts.append({"word": wid, "guess": guess})
        if guess == answers_by_id[wid]:
            solved.add(wid)
            streak = 0
        else:
            streak += 1

    return {
        "persona": persona,
        "attempts": attempts,
        "gave_up": streak >= limit,
        "words_solved": len(solved),
    }


def play_puzzle(
    puzzle: dict[str, Any],
    articles: list[dict[str, Any]],
    use_mock: bool = False,
) -> list[dict[str, Any]]:
    """Have all 3 fixed, stateless personas play `puzzle` and return `plays` list."""
    return [
        _play_single_persona(persona, puzzle, articles, use_mock=use_mock)
        for persona in PERSONA_ORDER
    ]
