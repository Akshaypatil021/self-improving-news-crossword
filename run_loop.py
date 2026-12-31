#!/usr/bin/env python3
"""Single-command runner for the self-improving AI news crossword engine.

Runs:
  1. 5 automatic self-improvement rounds on 5 distinct December 2026 training dates
     (fetch news -> create puzzle -> play puzzle -> validate -> improve strategy).
  2. Saves round puzzles, learned strategy, and JSON + Markdown improvement logs.
  3. Freezes the final learned strategy (no further updates) and generates + plays +
     validates 3 unseen final puzzles: final-1.json, final-2.json, final-3.json.

Usage:
  Live run (real RSS news + Gemini API using GEMINI_API_KEY from .env):
      python run_loop.py

  Offline dry-run (mock creator/player/improver + synthetic Dec 2026 fallback news):
      python run_loop.py --dry-run

  Custom dates (e.g., before the Jan 3 deadline):
      python run_loop.py --final-dates 2026-12-31,2027-01-01,2027-01-02
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import check_puzzle
import creator_agent
import improver
import news_fetcher
import player_agent

DEFAULT_TRAIN_DATES = [
    "2026-12-23",
    "2026-12-24",
    "2026-12-25",
    "2026-12-26",
    "2026-12-27",
]
DEFAULT_FINAL_DATES = [
    "2026-12-28",
    "2026-12-29",
    "2026-12-30",
]
EXPECTED_FINAL_IDS = ["final-1", "final-2", "final-3"]
PERSONAS = ["sports_fan", "entertainment_fan", "current_affairs_fan"]
REQUIRED_TOPICS = ("sports", "entertainment", "current_affairs")

FALLBACK_STRATEGY: dict[str, Any] = {
    "version": 1,
    "topic_targets": {
        "sports": 2,
        "entertainment": 3,
        "current_affairs": 3,
        "other": 0,
    },
    "difficulty_by_topic": {
        "sports": 0.5,
        "entertainment": 0.5,
        "current_affairs": 0.5,
    },
    "word_length_range": [4, 8],
    "clue_style": (
        "Write crisp, concrete, fair clues grounded directly in the day's news article. "
        "Never include the answer word as a substring of the clue."
    ),
    "learned_rules": [],
    "history_notes": [],
}

# Synthetic December 2026 articles used ONLY when --dry-run is active and live/cached
# news is unavailable or incomplete. Never used in default live mode.
_SYNTHETIC_BANK: dict[str, list[dict[str, str]]] = {
    "sports": [
        {
            "keyword": "WICKET",
            "title": "Boxing Day thriller sealed by last-ball wicket",
            "summary": "A dramatic pace attack took the final wicket in the closing over.",
            "full_text": (
                "A packed stadium witnessed a tense red-ball finish as the fast bowler "
                "captured the decisive wicket on the final delivery to clinch a one-run victory. "
                "Captains praised the fielding unit after three late breakthroughs shifted momentum."
            ),
        },
        {
            "keyword": "STRIKER",
            "title": "Veteran striker nets stoppage-time winner in derby",
            "summary": "A low volley from the club striker secured three vital league points.",
            "full_text": (
                "The visiting striker struck a curling shot inside the far post in the 93rd minute "
                "to lift the league leaders past their city rivals. Supporters celebrated the late "
                "goal as the team extended its unbeaten December run to seven matches."
            ),
        },
        {
            "keyword": "MEDAL",
            "title": "Teenage sprinter earns surprise winter games medal",
            "summary": "A personal best brought home a breakthrough podium medal.",
            "full_text": (
                "Competing in her first senior international final, the 19-year-old sprinter "
                "clocked a national record to claim a bronze medal. Her coach credited months of "
                "start-line acceleration drills for the narrow photo-finish victory."
            ),
        },
        {
            "keyword": "TROPHY",
            "title": "Underdogs lift national cup trophy after shootout",
            "summary": "Two diving saves secured the historic cup trophy in front of 60,000 fans.",
            "full_text": (
                "The second-tier side upset defending champions in penalties to hoist the coveted "
                "trophy for the first time in 34 years. The goalkeeper saved attempts from the spot "
                "before players ran straight toward the travelling supporters section."
            ),
        },
        {
            "keyword": "RALLY",
            "title": "Top seed survives five-set indoor rally to reach final",
            "summary": "A relentless baseline rally turned the decisive tiebreak.",
            "full_text": (
                "In a grueling three-hour semifinal, the top seed won a 29-shot rally at match point "
                "to advance to Sunday's championship clash. Unforced errors fell sharply in the final "
                "set as serve-and-volley tactics regained control."
            ),
        },
        {
            "keyword": "RELAY",
            "title": "National quartet shatters short-course relay record",
            "summary": "Crisp exchanges powered the four-swimmer relay to gold.",
            "full_text": (
                "Clean wall turns and a blistering anchor leg lifted the mixed relay squad past the "
                "previous world mark by four-tenths of a second. Analysts noted that every swimmer "
                "posted their fastest split of the winter season."
            ),
        },
        {
            "keyword": "DERBY",
            "title": "Fog delays second half of heated coastal derby",
            "summary": "Referees paused the packed local derby for twenty minutes.",
            "full_text": (
                "Thick coastal mist briefly halted play midway through the second half of the rival "
                "derby before conditions cleared. Both managers pushed attacking substitutes late on "
                "as the match ended in a fiery 2-2 draw."
            ),
        },
    ],
    "entertainment": [
        {
            "keyword": "TRAILER",
            "title": "Sci-fi sequel trailer sets single-day streaming record",
            "summary": "The two-minute teaser trailer drew 95 million views in 24 hours.",
            "full_text": (
                "Studio executives revealed that the theatrical trailer for next summer's space epic "
                "shattered the platform's one-day viewership record. Fans flooded social feeds "
                "praising practical miniature effects and a haunting orchestral motif."
            ),
        },
        {
            "keyword": "ALBUM",
            "title": "Indie trio drops surprise midnight studio album",
            "summary": "The 11-track winter album arrived with zero prior promotion.",
            "full_text": (
                "Listeners woke up to an unannounced eleven-song album recorded live in an old coastal "
                "lighthouse studio. Critics highlighted analog synth textures and intimate acoustic "
                "harmonies across the closing trilogy."
            ),
        },
        {
            "keyword": "ACTOR",
            "title": "Lead actor announces feature directing debut for autumn",
            "summary": "The award-winning actor will step behind the camera on a period mystery.",
            "full_text": (
                "After two decades headlining prestige dramas, the acclaimed actor signed on to direct "
                "an original mystery set on a snowbound mountain train. Production begins in September "
                "with an ensemble cast drawn largely from stage theatre."
            ),
        },
        {
            "keyword": "SINGER",
            "title": "Pop singer adds five stadium dates after instant sell-out",
            "summary": "High demand pushed the touring singer to expand the spring schedule.",
            "full_text": (
                "Tickets vanished within twelve minutes, prompting the chart-topping singer to confirm "
                "five extra arena and stadium concerts across Europe and Asia. Organizers introduced "
                "strict face-value resale controls after earlier fan complaints."
            ),
        },
        {
            "keyword": "DRAMA",
            "title": "Historical courtroom drama sweeps winter critics awards",
            "summary": "The three-hour legal drama claimed best picture and screenplay honors.",
            "full_text": (
                "Regional film critics voted overwhelmingly for the restrained courtroom drama, citing "
                "its taut dialogue and meticulous period production design. The distributor confirmed "
                "a wider theatrical expansion ahead of January nominations."
            ),
        },
        {
            "keyword": "CINEMA",
            "title": "Holiday weekend lifts independent cinema attendance sharply",
            "summary": "Restored classics boosted neighborhood cinema ticket sales by 28 percent.",
            "full_text": (
                "Arthouse venues across major cities reported their strongest December box office in "
                "six years as families sought curated cinema screenings. Double features in 35mm film "
                "sold out nearly every evening slot."
            ),
        },
        {
            "keyword": "COMEDY",
            "title": "Ensemble holiday comedy tops global streaming chart",
            "summary": "The lighthearted road-trip comedy drew 41 million household views.",
            "full_text": (
                "A breezy family comedy following three siblings stranded in a mountain town surged to "
                "number one in 62 countries over the weekend. Showrunners credited sharp improvisational "
                "banter for driving repeat holiday viewing."
            ),
        },
    ],
    "current_affairs": [
        {
            "keyword": "BUDGET",
            "title": "Municipal council passes winter budget boosting transit",
            "summary": "The revised annual budget directs fresh funds to schools and rail.",
            "full_text": (
                "Lawmakers narrowly approved a 4.2 billion city budget after midnight negotiations over "
                "commuter rail reliability and classroom staffing. Opposition members supported the "
                "transit package while warning against higher commercial property levies."
            ),
        },
        {
            "keyword": "MERGER",
            "title": "Regional airlines submit final plan for landmark merger",
            "summary": "Regulators opened a 60-day review of the proposed carrier merger.",
            "full_text": (
                "Two mid-sized domestic airlines filed remedies aimed at clearing antitrust hurdles for "
                "their long-awaited merger, pledging to retain routes serving smaller island towns. "
                "Consumer advocates pressed authorities to guarantee fare caps for three years."
            ),
        },
        {
            "keyword": "SUMMIT",
            "title": "Trade ministers conclude coastal summit with grid pact",
            "summary": "Delegates at the two-day summit endorsed shared power links.",
            "full_text": (
                "Energy and trade envoys wrapped up the annual summit by signing a cross-border grid "
                "modernization pact designed to stabilize winter electricity prices. Joint working "
                "groups will publish implementation timelines before mid-year."
            ),
        },
        {
            "keyword": "TARIFF",
            "title": "Exporters brace as updated steel tariff schedule takes effect",
            "summary": "Manufacturers recalculated margins ahead of the January tariff change.",
            "full_text": (
                "Port operators accelerated year-end shipments after the commerce ministry released its "
                "revised tariff band on imported construction steel. Small fabricators asked for a "
                "transitional rebate covering orders placed earlier in the quarter."
            ),
        },
        {
            "keyword": "TREATY",
            "title": "Nations ratify ocean monitoring treaty before year end",
            "summary": "The environmental treaty adds shared satellite tracking of fisheries.",
            "full_text": (
                "Three additional parliaments ratified the maritime conservation treaty this week, "
                "meeting the threshold required for spring enforcement. Coastal patrol agencies will "
                "pool automated vessel data to deter illegal deep-sea trawling."
            ),
        },
        {
            "keyword": "MARKET",
            "title": "Bond market steadies following central bank liquidity note",
            "summary": "Long-term yields edged lower as the wholesale market digested guidance.",
            "full_text": (
                "Government debt prices recovered from early losses after officials reaffirmed routine "
                "winter liquidity operations in the overnight market. Economists expect calmer trading "
                "until January inflation and employment readings arrive."
            ),
        },
        {
            "keyword": "POLICY",
            "title": "Health ministry outlines rural clinic policy for 2027",
            "summary": "The phased policy expands telemedicine vans and generic drug stocks.",
            "full_text": (
                "Public health directors unveiled a multi-year staffing policy aimed at cutting wait "
                "times across remote districts. Regional hospitals will share digital diagnostic hubs "
                "while retaining local emergency triage teams."
            ),
        },
    ],
}


def parse_dates(raw: str, label: str, expected_count: int) -> list[str]:
    dates = [d.strip() for d in raw.split(",") if d.strip()]
    if len(dates) != expected_count:
        raise ValueError(f"{label} must contain exactly {expected_count} dates, got {len(dates)}: {dates}")
    if len(set(dates)) != len(dates):
        raise ValueError(f"{label} must contain distinct dates, got duplicates: {dates}")
    for d in dates:
        date.fromisoformat(d)
    return dates


def load_initial_strategy(strategy_path: Path | None) -> dict[str, Any]:
    if strategy_path and strategy_path.exists():
        data = json.loads(strategy_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Strategy file must contain a JSON object: {strategy_path}")
        return data
    default_path = Path("strategy.json")
    if default_path.exists():
        data = json.loads(default_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return copy.deepcopy(FALLBACK_STRATEGY)


def strategy_fingerprint(strategy: dict[str, Any]) -> str:
    payload = json.dumps(strategy, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:12]


def build_synthetic_articles(news_date: str, day_index: int) -> list[dict[str, Any]]:
    """Build deterministic synthetic Dec 2026 articles for --dry-run fallback ONLY."""
    articles: list[dict[str, Any]] = []
    compact = news_date.replace("-", "")
    for topic in REQUIRED_TOPICS:
        pool = _SYNTHETIC_BANK[topic]
        offset = day_index % len(pool)
        rotated = pool[offset:] + pool[:offset]
        for idx, item in enumerate(rotated, start=1):
            slug = item["keyword"].lower()
            articles.append(
                {
                    "title": f"[{news_date}] {item['title']}",
                    "url": f"https://example.com/dry-run/{compact}/{topic}/{idx}-{slug}",
                    "published_date": news_date,
                    "topic": topic,
                    "summary": item["summary"],
                    "full_text": item["full_text"],
                }
            )
    return articles


def _has_enough_topics(articles: list[dict[str, Any]], min_per_topic: int = 4) -> bool:
    counts = {t: 0 for t in REQUIRED_TOPICS}
    for art in articles:
        topic = art.get("topic")
        if topic in counts:
            counts[topic] += 1
    return all(counts[t] >= min_per_topic for t in REQUIRED_TOPICS)


def fetch_articles(news_date: str, day_index: int, dry_run: bool) -> tuple[list[dict[str, Any]], str]:
    """Fetch articles for a date. Synthetic fallback is strictly restricted to --dry-run."""
    if not dry_run:
        articles = news_fetcher.fetch_news_for_date(news_date)
        if not articles:
            raise RuntimeError(f"No live news articles fetched for {news_date}")
        return articles, "live"

    # In --dry-run mode, reuse already-cached real articles if present; do NOT write
    # synthetic articles into data/news/ cache so real cache stays clean.
    cached_path = Path("data/news") / f"{news_date}.json"
    if cached_path.exists():
        try:
            cached = json.loads(cached_path.read_text(encoding="utf-8"))
            if isinstance(cached, list) and _has_enough_topics(cached, min_per_topic=3):
                for art in cached:
                    art.setdefault("published_date", news_date)
                return cached, "cache"
        except (OSError, json.JSONDecodeError):
            pass

    return build_synthetic_articles(news_date, day_index), "dry-run-synthetic"


def validate_or_raise(puzzle: dict[str, Any], label: str) -> None:
    errs = check_puzzle.check(puzzle)
    if errs:
        details = "\n  - ".join(errs)
        raise RuntimeError(f"check_puzzle validation FAILED for {label}:\n  - {details}")


def summarize_plays(plays: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    summary: dict[str, dict[str, Any]] = {}
    for play in plays:
        persona = play["persona"]
        summary[persona] = {
            "words_solved": play["words_solved"],
            "gave_up": bool(play["gave_up"]),
            "attempts": len(play["attempts"]),
        }
    return summary


def format_persona_line(summary: dict[str, dict[str, Any]]) -> str:
    parts = []
    for p in PERSONAS:
        info = summary.get(p, {})
        gu = "GAVE UP" if info.get("gave_up") else "finished"
        parts.append(f"{p}={info.get('words_solved', '?')}/8 ({gu})")
    return " | ".join(parts)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _extract_changes_text(entry: dict[str, Any]) -> str:
    raw = entry.get("improver_log") or {}
    for key in ("changes", "changes_made", "adjustments", "summary"):
        val = raw.get(key)
        if isinstance(val, list) and val:
            return "; ".join(str(v) for v in val)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "Strategy updated (see improvement_log.json for details)."


def render_improvement_markdown(log_data: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Self-Improvement Loop Log",
        "",
        f"- **Mode:** `{log_data['mode']}`",
        f"- **Generated (UTC):** `{log_data['generated_at']}`",
        f"- **Training dates (5 rounds):** `{', '.join(log_data['train_dates'])}`",
        f"- **Final unseen dates (frozen strategy):** `{', '.join(log_data['final_dates'])}`",
        f"- **Target sweet spot:** 5–6 words solved per persona, `gave_up = false`",
        "",
        "## Training Rounds Summary",
        "",
        "| Round | Date | sports_fan | entertainment_fan | current_affairs_fan | Topic Targets (S/E/C) | Strategy v |",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]

    for r in log_data["rounds"]:
        ps = r["persona_summary"]
        def fmt_cell(name: str) -> str:
            d = ps.get(name, {})
            flag = " (GAVE UP)" if d.get("gave_up") else ""
            return f"{d.get('words_solved', '?')}/8{flag}"

        tt = r.get("strategy_after", {}).get("topic_targets", {})
        tt_str = f"{tt.get('sports', '?')}/{tt.get('entertainment', '?')}/{tt.get('current_affairs', '?')}"
        ver = r.get("strategy_after", {}).get("version", "?")
        lines.append(
            f"| {r['round']} | {r['news_date']} | {fmt_cell('sports_fan')} | "
            f"{fmt_cell('entertainment_fan')} | {fmt_cell('current_affairs_fan')} | {tt_str} | v{ver} |"
        )

    lines.extend(["", "## Round-by-Round Details", ""])
    for r in log_data["rounds"]:
        ps = r["persona_summary"]
        raw = r.get("improver_log") or {}
        lines.append(f"### Round {r['round']} — `{r['news_date']}` (`{r['puzzle_id']}`, news: `{r['news_source']}`)")
        lines.append("")
        for p in PERSONAS:
            d = ps.get(p, {})
            status = "gave up" if d.get("gave_up") else "did not give up"
            lines.append(
                f"- **{p}:** {d.get('words_solved', '?')}/8 words solved, `{d.get('attempts', '?')}` attempts, {status}"
            )
        issues = raw.get("diagnosed_issues") or raw.get("issues") or []
        if issues:
            if isinstance(issues, list):
                lines.append(f"- **Diagnosed issues:** {'; '.join(str(i) for i in issues)}")
            else:
                lines.append(f"- **Diagnosed issues:** {issues}")
        lines.append(f"- **What the creator changed:** {_extract_changes_text(r)}")
        before = r.get("strategy_before", {})
        after = r.get("strategy_after", {})
        lines.append(
            f"- **Topic targets:** `{before.get('topic_targets')}` -> `{after.get('topic_targets')}`"
        )
        lines.append(
            f"- **Difficulty by topic:** `{before.get('difficulty_by_topic')}` -> `{after.get('difficulty_by_topic')}`"
        )
        lines.append(
            f"- **Word length range:** `{before.get('word_length_range')}` -> `{after.get('word_length_range')}`"
        )
        new_rules = after.get("learned_rules") or []
        if new_rules:
            lines.append(f"- **Active learned rules ({len(new_rules)}):** {new_rules[-1]}")
        lines.append("")

    lines.extend(
        [
            "## Final Run (Frozen Strategy on 3 Unseen Days)",
            "",
            f"- **Frozen strategy fingerprint:** `{log_data['frozen_strategy_hash']}`",
            "",
            "| Puzzle ID | Date | sports_fan | entertainment_fan | current_affairs_fan | check_puzzle |",
            "|---|---|---:|---:|---:|---|",
        ]
    )

    for fr in log_data["final_results"]:
        ps = fr["persona_summary"]
        def fmt_cell(name: str) -> str:
            d = ps.get(name, {})
            flag = " (GAVE UP)" if d.get("gave_up") else ""
            return f"{d.get('words_solved', '?')}/8{flag}"

        lines.append(
            f"| `{fr['puzzle_id']}` | {fr['news_date']} | {fmt_cell('sports_fan')} | "
            f"{fmt_cell('entertainment_fan')} | {fmt_cell('current_affairs_fan')} | PASS |"
        )

    lines.append("")
    return "\n".join(lines)


def _strategy_snapshot(strategy: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": strategy.get("version"),
        "topic_targets": copy.deepcopy(strategy.get("topic_targets")),
        "difficulty_by_topic": copy.deepcopy(strategy.get("difficulty_by_topic")),
        "word_length_range": copy.deepcopy(strategy.get("word_length_range")),
        "learned_rules": copy.deepcopy(strategy.get("learned_rules", [])),
    }


def run_pipeline(args: argparse.Namespace) -> int:
    train_dates = parse_dates(args.train_dates, "--train-dates", 5)
    final_dates = parse_dates(args.final_dates, "--final-dates", 3)

    overlap = set(train_dates) & set(final_dates)
    if overlap:
        raise ValueError(f"Final unseen dates must not overlap with training dates: {sorted(overlap)}")

    out_dir = Path(args.out_dir)
    rounds_dir = out_dir / "rounds"
    rounds_dir.mkdir(parents=True, exist_ok=True)

    dry_run = bool(args.dry_run)
    mode = "dry-run" if dry_run else "live"
    base_seed = args.seed

    initial_strategy = load_initial_strategy(Path(args.strategy) if args.strategy else None)
    strategy = copy.deepcopy(initial_strategy)

    print(f"=== AI News Crossword Self-Improvement Loop ({mode}) ===")
    print(f"Training dates (5 rounds): {train_dates}")
    print(f"Final unseen dates (3):    {final_dates}")
    print(f"Output directory:          {out_dir.resolve()}\n")

    round_records: list[dict[str, Any]] = []
    validation_targets: list[Path] = []

    for round_num, news_date in enumerate(train_dates, start=1):
        puzzle_id = f"round-{round_num}"
        round_seed = (base_seed + round_num) if base_seed is not None else None
        articles, news_source = fetch_articles(news_date, round_num - 1, dry_run=dry_run)

        puzzle = creator_agent.create_puzzle(
            puzzle_id=puzzle_id,
            news_date=news_date,
            articles=articles,
            strategy=copy.deepcopy(strategy),
            use_mock=dry_run,
            seed=round_seed,
        )
        puzzle["puzzle_id"] = puzzle_id
        puzzle["news_date"] = news_date

        plays = player_agent.play_puzzle(puzzle, articles, use_mock=dry_run)
        puzzle["plays"] = plays

        round_path = rounds_dir / f"{puzzle_id}.json"
        write_json(round_path, puzzle)
        validate_or_raise(puzzle, str(round_path))
        validation_targets.append(round_path)

        before_snap = _strategy_snapshot(strategy)
        new_strategy, log_entry = improver.improve_strategy(
            copy.deepcopy(strategy),
            puzzle,
            plays,
            round_num,
            use_mock=dry_run,
        )
        strategy = new_strategy
        after_snap = _strategy_snapshot(strategy)

        learned_path = out_dir / "learned_strategy.json"
        write_json(learned_path, strategy)

        persona_summary = summarize_plays(plays)
        record = {
            "round": round_num,
            "puzzle_id": puzzle_id,
            "news_date": news_date,
            "news_source": news_source,
            "puzzle_path": str(round_path).replace("\\", "/"),
            "persona_summary": persona_summary,
            "strategy_before": before_snap,
            "strategy_after": after_snap,
            "improver_log": log_entry,
        }
        round_records.append(record)
        print(f"[Round {round_num} | {news_date} | {news_source}] PASS | {format_persona_line(persona_summary)}")

    # Freeze strategy before unseen final run — NO further updates allowed.
    frozen_strategy = copy.deepcopy(strategy)
    frozen_hash = strategy_fingerprint(frozen_strategy)
    print(f"\n--- Strategy frozen (hash={frozen_hash}) — running 3 unseen final days ---\n")

    final_results: list[dict[str, Any]] = []
    for idx, (final_id, news_date) in enumerate(zip(EXPECTED_FINAL_IDS, final_dates), start=1):
        final_seed = (base_seed + 100 + idx) if base_seed is not None else None
        articles, news_source = fetch_articles(news_date, 5 + idx - 1, dry_run=dry_run)

        puzzle = creator_agent.create_puzzle(
            puzzle_id=final_id,
            news_date=news_date,
            articles=articles,
            strategy=copy.deepcopy(frozen_strategy),
            use_mock=dry_run,
            seed=final_seed,
        )
        puzzle["puzzle_id"] = final_id
        puzzle["news_date"] = news_date

        plays = player_agent.play_puzzle(puzzle, articles, use_mock=dry_run)
        puzzle["plays"] = plays

        final_path = out_dir / f"{final_id}.json"
        write_json(final_path, puzzle)
        validate_or_raise(puzzle, str(final_path))
        validation_targets.append(final_path)

        persona_summary = summarize_plays(plays)
        final_results.append(
            {
                "puzzle_id": final_id,
                "news_date": news_date,
                "news_source": news_source,
                "puzzle_path": str(final_path).replace("\\", "/"),
                "persona_summary": persona_summary,
                "strategy_hash": strategy_fingerprint(frozen_strategy),
            }
        )
        print(f"[{final_id} | {news_date} | {news_source}] PASS | {format_persona_line(persona_summary)}")

    # Verify strategy remained strictly unchanged during final run.
    if strategy_fingerprint(frozen_strategy) != frozen_hash:
        raise RuntimeError("Frozen strategy mutated during final run!")

    log_data: dict[str, Any] = {
        "mode": mode,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "train_dates": train_dates,
        "final_dates": final_dates,
        "frozen_strategy_hash": frozen_hash,
        "initial_strategy": initial_strategy,
        "final_strategy": frozen_strategy,
        "rounds": round_records,
        "final_results": final_results,
    }

    log_json_path = out_dir / "improvement_log.json"
    log_md_path = out_dir / "improvement_log.md"
    write_json(log_json_path, log_data)
    log_md_path.write_text(render_improvement_markdown(log_data), encoding="utf-8")

    # Final explicit check_puzzle pass across all 8 generated puzzle files.
    print("\n--- Final check_puzzle.py verification ---")
    for path in validation_targets:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        validate_or_raise(loaded, str(path))
        print(f"PASS {path}")

    print(f"\nSaved learned strategy: {out_dir / 'learned_strategy.json'}")
    print(f"Saved improvement log:  {log_json_path}")
    print(f"Saved readable summary: {log_md_path}")
    print("All 5 training rounds and 3 unseen final puzzles passed check_puzzle.py.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run 5 self-improvement rounds and 3 frozen final unseen news crosswords."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Use mock LLM calls (and synthetic Dec 2026 fallback articles if live cache is missing).",
    )
    parser.add_argument(
        "--train-dates",
        default=",".join(DEFAULT_TRAIN_DATES),
        help="Comma-separated list of 5 distinct YYYY-MM-DD dates for self-improvement rounds.",
    )
    parser.add_argument(
        "--final-dates",
        default=",".join(DEFAULT_FINAL_DATES),
        help="Comma-separated list of 3 distinct unseen YYYY-MM-DD dates for final-1..final-3.",
    )
    parser.add_argument(
        "--out-dir",
        default="outputs",
        help="Directory to write round puzzles, learned strategy, logs, and final-*.json (default: outputs).",
    )
    parser.add_argument(
        "--strategy",
        default=None,
        help="Optional path to starting strategy JSON (default: strategy.json).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Base integer seed for deterministic grid generation (default: 42).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return run_pipeline(args)


if __name__ == "__main__":
    sys.exit(main())
