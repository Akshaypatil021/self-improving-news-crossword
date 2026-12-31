"""Self-improvement agent that updates creator strategy from player outcomes only.

Never modifies player_agent.py or reads future puzzles. Reads only each persona's
observed play results (`words_solved`, `gave_up`, per-topic & per-length solve rates)
to tune the creator's evolvable strategy JSON toward 5-6 words solved per persona.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import llm_client

TARGET_MIN, TARGET_MAX = 5, 6
MAIN_TOPICS = ("sports", "entertainment", "current_affairs")
PERSONA_TO_TOPIC = {
    "sports_fan": "sports",
    "entertainment_fan": "entertainment",
    "current_affairs_fan": "current_affairs",
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, round(value, 2)))


def _normalize_topic_targets(targets: dict[str, Any]) -> dict[str, int]:
    """Guarantee non-negative integer topic_targets summing strictly to 8."""
    result = {
        "sports": max(1, int(targets.get("sports", 2))),
        "entertainment": max(1, int(targets.get("entertainment", 3))),
        "current_affairs": max(1, int(targets.get("current_affairs", 3))),
        "other": 0,
    }
    # Cap each main topic to at most 4 so all 3 personas always stay engaged.
    for t in MAIN_TOPICS:
        result[t] = min(4, result[t])

    total = sum(result.values())
    order_up = ["entertainment", "current_affairs", "sports"]
    order_dn = ["entertainment", "current_affairs", "sports"]
    while total < 8:
        for t in order_up:
            if total >= 8:
                break
            if result[t] < 4:
                result[t] += 1
                total += 1
    while total > 8:
        for t in order_dn:
            if total <= 8:
                break
            if result[t] > 1:
                result[t] -= 1
                total -= 1
    return result


def _length_bucket(length: int) -> str:
    if length <= 4:
        return "short_3_4"
    if length <= 6:
        return "medium_5_6"
    return "long_7_9"


def _analyze_round(puzzle: dict[str, Any], plays: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute persona, topic, and word-length diagnostics from play outcomes."""
    words_by_id = {w["id"]: w for w in puzzle.get("words", [])}

    persona_results: dict[str, dict[str, Any]] = {}
    topic_stats: dict[str, dict[str, Any]] = {
        t: {"words_in_puzzle": 0, "attempts": 0, "solved": 0, "solve_rate": 0.0}
        for t in (*MAIN_TOPICS, "other")
    }
    length_stats: dict[str, dict[str, Any]] = {
        "short_3_4": {"attempts": 0, "solved": 0, "solve_rate": 0.0},
        "medium_5_6": {"attempts": 0, "solved": 0, "solve_rate": 0.0},
        "long_7_9": {"attempts": 0, "solved": 0, "solve_rate": 0.0},
    }

    for w in words_by_id.values():
        t = w.get("topic", "other")
        if t in topic_stats:
            topic_stats[t]["words_in_puzzle"] += 1

    for play in plays:
        persona = play["persona"]
        solved_count = int(play["words_solved"])
        gave_up = bool(play["gave_up"])
        attempts = play.get("attempts", [])

        own_topic = PERSONA_TO_TOPIC.get(persona, "other")
        own_solved = 0
        own_attempted = 0
        for a in attempts:
            w = words_by_id.get(a.get("word", ""))
            if not w:
                continue
            t = w.get("topic", "other")
            bucket = _length_bucket(len(w["answer"]))
            is_correct = a.get("guess") == w["answer"]

            if t in topic_stats:
                topic_stats[t]["attempts"] += 1
                if is_correct:
                    topic_stats[t]["solved"] += 1
            length_stats[bucket]["attempts"] += 1
            if is_correct:
                length_stats[bucket]["solved"] += 1

            if t == own_topic:
                own_attempted += 1
                if is_correct:
                    own_solved += 1

        persona_results[persona] = {
            "words_solved": solved_count,
            "gave_up": gave_up,
            "attempts_count": len(attempts),
            "in_target_range": TARGET_MIN <= solved_count <= TARGET_MAX,
            "own_topic_solved": own_solved,
            "own_topic_attempted": own_attempted,
        }

    for st in topic_stats.values():
        att = st["attempts"]
        st["solve_rate"] = round(st["solved"] / att, 2) if att else 0.0
    for st in length_stats.values():
        att = st["attempts"]
        st["solve_rate"] = round(st["solved"] / att, 2) if att else 0.0

    solved_vals = [r["words_solved"] for r in persona_results.values()]
    avg_solved = round(sum(solved_vals) / len(solved_vals), 2) if solved_vals else 0.0
    all_in_target = all(r["in_target_range"] for r in persona_results.values())

    issues: list[str] = []
    for persona, res in persona_results.items():
        ws = res["words_solved"]
        if ws < TARGET_MIN:
            suffix = " and gave up" if res["gave_up"] else ""
            issues.append(f"{persona} solved {ws}/8 (below {TARGET_MIN}-{TARGET_MAX}){suffix}.")
        elif ws > TARGET_MAX:
            issues.append(f"{persona} solved {ws}/8 (above {TARGET_MIN}-{TARGET_MAX}).")
        elif res["gave_up"]:
            issues.append(f"{persona} hit target ({ws}/8) but still gave up on a miss streak.")

    for t in MAIN_TOPICS:
        st = topic_stats[t]
        if st["attempts"] > 0 and st["solve_rate"] < 0.45:
            issues.append(f"Topic '{t}' solve rate was low ({st['solve_rate']:.0%}).")
        elif st["attempts"] > 0 and st["solve_rate"] > 0.85:
            issues.append(f"Topic '{t}' solve rate was very high ({st['solve_rate']:.0%}).")

    long_st = length_stats["long_7_9"]
    short_st = length_stats["short_3_4"]
    if long_st["attempts"] >= 2 and long_st["solve_rate"] < 0.45:
        issues.append(f"Long words (7-9 letters) struggled ({long_st['solve_rate']:.0%} solved).")
    if short_st["attempts"] >= 2 and short_st["solve_rate"] > 0.9:
        issues.append(f"Short words (3-4 letters) were very easy ({short_st['solve_rate']:.0%} solved).")

    return {
        "persona_results": persona_results,
        "topic_stats": topic_stats,
        "length_stats": length_stats,
        "avg_words_solved": avg_solved,
        "all_in_target": all_in_target,
        "diagnosed_issues": issues,
    }


def _apply_deterministic_adjustments(
    new_strategy: dict[str, Any],
    analysis: dict[str, Any],
) -> list[str]:
    """Apply bounded, data-driven updates to topic_targets, difficulty, and word lengths."""
    changes: list[str] = []
    persona_results = analysis["persona_results"]
    topic_stats = analysis["topic_stats"]
    length_stats = analysis["length_stats"]
    avg_solved = analysis["avg_words_solved"]

    # 1. Adjust difficulty_by_topic based on topic solve rate + matching persona result.
    diff = dict(new_strategy.get("difficulty_by_topic") or {})
    for t in MAIN_TOPICS:
        old_d = float(diff.get(t, 0.5))
        rate = topic_stats[t]["solve_rate"]
        attempts = topic_stats[t]["attempts"]
        persona = f"{t}_fan"
        p_res = persona_results.get(persona, {})
        ws = p_res.get("words_solved", 5)

        delta = 0.0
        if attempts > 0:
            if rate < 0.35:
                delta -= 0.12
            elif rate < 0.55:
                delta -= 0.08
            elif rate > 0.90:
                delta += 0.12
            elif rate > 0.78:
                delta += 0.08

        # Gentle persona-level alignment, and prevent raising a topic's difficulty
        # in the same round its matching persona fell below target.
        if ws < TARGET_MIN:
            delta = min(delta, 0.0) - 0.05
        elif ws > TARGET_MAX:
            delta += 0.05

        delta = max(-0.15, min(0.15, delta))

        if delta != 0.0:
            new_d = _clamp(old_d + delta, 0.1, 0.95)
            if new_d != old_d:
                diff[t] = new_d
                changes.append(f"difficulty_by_topic.{t}: {old_d:.2f} -> {new_d:.2f} (solve_rate={rate:.0%}, {persona}={ws}/8)")
        else:
            diff[t] = old_d
    new_strategy["difficulty_by_topic"] = diff

    # 2. Shift topic_targets by at most 1 slot when personas are imbalanced.
    old_targets = _normalize_topic_targets(new_strategy.get("topic_targets") or {})
    targets = dict(old_targets)
    under = [
        (PERSONA_TO_TOPIC[p], r["words_solved"])
        for p, r in persona_results.items()
        if r["words_solved"] < TARGET_MIN and p in PERSONA_TO_TOPIC
    ]
    over = [
        (PERSONA_TO_TOPIC[p], r["words_solved"])
        for p, r in persona_results.items()
        if r["words_solved"] > TARGET_MAX and p in PERSONA_TO_TOPIC
    ]

    if under:
        under.sort(key=lambda x: x[1])
        boost_topic = under[0][0]
        donor_topic = None
        if over:
            over.sort(key=lambda x: -x[1])
            for cand_t, _ in over:
                if targets[cand_t] > 1 and cand_t != boost_topic:
                    donor_topic = cand_t
                    break
        if donor_topic is None:
            # Borrow from highest-count other topic that stays >= 2.
            for cand_t in sorted(MAIN_TOPICS, key=lambda t: -targets[t]):
                if cand_t != boost_topic and targets[cand_t] >= 3:
                    donor_topic = cand_t
                    break
        if donor_topic and targets[boost_topic] < 4:
            targets[boost_topic] += 1
            targets[donor_topic] -= 1
            changes.append(f"topic_targets: shifted +1 to {boost_topic} from {donor_topic} ({targets})")
    elif over and all(r["words_solved"] >= TARGET_MIN for r in persona_results.values()):
        # Gently trim over-represented easy topic toward an underrepresented one.
        over.sort(key=lambda x: -x[1])
        donor_topic = over[0][0]
        if targets[donor_topic] > 2:
            # Move 1 slot to topic with lowest solve rate.
            rec_topic = min(
                (t for t in MAIN_TOPICS if t != donor_topic and targets[t] < 4),
                key=lambda t: topic_stats[t]["solve_rate"],
                default=None,
            )
            if rec_topic:
                targets[donor_topic] -= 1
                targets[rec_topic] += 1
                changes.append(f"topic_targets: rebalanced +1 to {rec_topic} from {donor_topic} ({targets})")

    new_strategy["topic_targets"] = _normalize_topic_targets(targets)

    # 3. Adjust word_length_range within [3, 9], keeping span >= 3 for grid builder.
    old_range = new_strategy.get("word_length_range") or [4, 8]
    lo, hi = max(3, int(old_range[0])), min(9, int(old_range[1]))
    new_lo, new_hi = lo, hi
    long_rate = length_stats["long_7_9"]["solve_rate"]
    short_rate = length_stats["short_3_4"]["solve_rate"]

    if avg_solved < TARGET_MIN - 0.1:
        if length_stats["long_7_9"]["attempts"] > 0 and long_rate < 0.5 and new_hi > 6:
            new_hi -= 1
        elif new_lo > 3:
            new_lo -= 1
    elif avg_solved > TARGET_MAX + 0.1:
        if length_stats["short_3_4"]["attempts"] > 0 and short_rate > 0.85 and new_lo < 5:
            new_lo += 1
        elif new_hi < 9:
            new_hi += 1

    if new_hi - new_lo < 3:
        if new_hi < 9:
            new_hi = min(9, new_lo + 3)
        else:
            new_lo = max(3, new_hi - 3)

    if [new_lo, new_hi] != [lo, hi]:
        new_strategy["word_length_range"] = [new_lo, new_hi]
        changes.append(f"word_length_range: [{lo}, {hi}] -> [{new_lo}, {new_hi}]")
    else:
        new_strategy["word_length_range"] = [lo, hi]

    return changes


def _mock_reflect(analysis: dict[str, Any], round_num: int) -> dict[str, Any]:
    """Deterministic reflection output for dry-run mode."""
    rules: list[str] = []
    clue_note = ""
    persona_results = analysis["persona_results"]
    topic_stats = analysis["topic_stats"]

    if any(r["words_solved"] < TARGET_MIN for r in persona_results.values()):
        low_topics = [
            t for t in MAIN_TOPICS
            if topic_stats[t]["attempts"] > 0 and topic_stats[t]["solve_rate"] < 0.55
        ]
        if low_topics:
            rules.append(
                f"Round {round_num}: Anchor {', '.join(low_topics)} clues directly in headline facts so non-specialists can infer them."
            )
            clue_note = "Prioritize clear, headline-supported phrasing with concrete context for lower-performing topics."
        else:
            rules.append(
                f"Round {round_num}: Avoid overly vague phrasing; include one unambiguous factual cue per clue."
            )
    elif any(r["words_solved"] > TARGET_MAX for r in persona_results.values()):
        rules.append(
            f"Round {round_num}: Slightly tighten clues by paraphrasing headline phrasing instead of verbatim fill-in-the-blank."
        )
        clue_note = "Keep clues fair and grounded in the article, while paraphrasing key words slightly so puzzles stay challenging."
    else:
        rules.append(
            f"Round {round_num}: Target band achieved; maintain balanced headline accessibility across all three topics."
        )

    return {
        "clue_style_update": clue_note,
        "new_rules": rules,
    }


def _llm_reflect(
    strategy: dict[str, Any],
    analysis: dict[str, Any],
    round_num: int,
    use_mock: bool = False,
) -> dict[str, Any]:
    """Ask Gemini (or mock) to reflect on round outcomes and propose rule/style updates."""
    system_prompt = (
        "You are a crossword difficulty tuner improving a puzzle creator's strategy "
        "so that ALL three news personas (sports_fan with 3-miss limit, entertainment_fan "
        "with 4-miss limit, current_affairs_fan with 6-miss limit) solve 5 or 6 out of 8 words "
        "without changing the players. Respond with valid JSON only."
    )
    prompt = f"""Round {round_num} finished with these observed player results:
{json.dumps(analysis, indent=2)}

Current strategy:
{json.dumps({
    "topic_targets": strategy.get("topic_targets"),
    "difficulty_by_topic": strategy.get("difficulty_by_topic"),
    "word_length_range": strategy.get("word_length_range"),
    "clue_style": strategy.get("clue_style"),
    "learned_rules": strategy.get("learned_rules"),
}, indent=2)}

Propose concise creator-side refinements only:
- `clue_style_update`: a 1-2 sentence improved clue-writing instruction (or empty string to keep current).
- `new_rules`: 1 to 2 specific, actionable rules for future candidate/clue generation (strings).

Return JSON:
{{
  "clue_style_update": "...",
  "new_rules": ["..."]
}}
"""
    resp = llm_client.generate_json(
        prompt=prompt,
        system_prompt=system_prompt,
        temperature=0.3,
        mock_fn=lambda: _mock_reflect(analysis, round_num),
        use_mock=use_mock,
    )
    return resp if isinstance(resp, dict) else {}


def improve_strategy(
    strategy: dict[str, Any],
    puzzle: dict[str, Any],
    plays: list[dict[str, Any]],
    round_num: int,
    use_mock: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Produce an updated creator strategy and structured log entry from one round.

    Args:
        strategy: Current creator strategy dict (not mutated).
        puzzle: Completed puzzle dict from this round.
        plays: Persona play results returned by player_agent.play_puzzle.
        round_num: 1-based round number.
        use_mock: If True, use deterministic offline reflection instead of Gemini.

    Returns:
        (new_strategy, log_entry)
    """
    before_snapshot = {
        "version": int(strategy.get("version", 1)),
        "topic_targets": dict(strategy.get("topic_targets") or {}),
        "difficulty_by_topic": dict(strategy.get("difficulty_by_topic") or {}),
        "word_length_range": list(strategy.get("word_length_range") or [4, 8]),
    }

    new_strategy = copy.deepcopy(strategy)
    new_strategy["version"] = before_snapshot["version"] + 1

    analysis = _analyze_round(puzzle, plays)
    changes = _apply_deterministic_adjustments(new_strategy, analysis)

    reflection = _llm_reflect(new_strategy, analysis, round_num, use_mock=use_mock)
    clue_update = str(reflection.get("clue_style_update") or "").strip()
    if clue_update and clue_update != new_strategy.get("clue_style"):
        new_strategy["clue_style"] = clue_update
        changes.append(f"clue_style updated: {clue_update}")

    existing_rules = list(new_strategy.get("learned_rules") or [])
    new_rules_raw = reflection.get("new_rules") or []
    added_rules: list[str] = []
    if isinstance(new_rules_raw, list):
        for rule in new_rules_raw[:2]:
            rule_str = str(rule).strip()
            if rule_str and rule_str not in existing_rules:
                existing_rules.append(rule_str)
                added_rules.append(rule_str)
                changes.append(f"learned_rule added: {rule_str}")

    # Keep core 3 rules + up to 7 most recent learned rules.
    if len(existing_rules) > 10:
        existing_rules = existing_rules[:3] + existing_rules[-7:]
    new_strategy["learned_rules"] = existing_rules

    if not changes:
        changes.append("No parameter changes needed (all personas within target 5-6).")

    history_notes = list(new_strategy.get("history_notes") or [])
    summary_line = (
        f"Round {round_num} ({puzzle.get('news_date')}): "
        + ", ".join(
            f"{p}={r['words_solved']}/8{'(quit)' if r['gave_up'] else ''}"
            for p, r in analysis["persona_results"].items()
        )
        + f" | avg={analysis['avg_words_solved']}"
    )
    history_notes.append(summary_line)
    new_strategy["history_notes"] = history_notes

    after_snapshot = {
        "version": new_strategy["version"],
        "topic_targets": dict(new_strategy["topic_targets"]),
        "difficulty_by_topic": dict(new_strategy["difficulty_by_topic"]),
        "word_length_range": list(new_strategy["word_length_range"]),
    }

    log_entry = {
        "round": round_num,
        "puzzle_id": puzzle.get("puzzle_id", f"round-{round_num}"),
        "news_date": puzzle.get("news_date", ""),
        "persona_results": analysis["persona_results"],
        "topic_stats": analysis["topic_stats"],
        "length_stats": analysis["length_stats"],
        "avg_words_solved": analysis["avg_words_solved"],
        "all_in_target": analysis["all_in_target"],
        "diagnosed_issues": analysis["diagnosed_issues"],
        "changes": changes,
        "strategy_before": before_snapshot,
        "strategy_after": after_snapshot,
    }
    return new_strategy, log_entry
