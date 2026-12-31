"""Comprehensive unit tests for grid_builder.py."""

from __future__ import annotations

import copy
import json
import pathlib
import time
import unittest
from collections import Counter

import check_puzzle
from grid_builder import build_grid, verify_grid

ROOT = pathlib.Path(__file__).parent
SAMPLE_PATH = ROOT / "sample_puzzle.json"


def _make_source(slug: str, news_date: str = "2026-12-30") -> dict:
    return {
        "title": f"Headline about {slug}",
        "url": f"https://example.com/news/{slug}",
        "published_date": news_date,
    }


def _cand(answer: str, topic: str = "entertainment", clue: str = "Test clue text", **extra) -> dict:
    item = {
        "answer": answer,
        "clue": clue,
        "topic": topic,
        "source": _make_source(answer.lower().replace(" ", "-")),
    }
    item.update(extra)
    return item


def _make_pool_24() -> list[dict]:
    sports = ["WICKET", "MEDAL", "STRIKER", "DERBY", "TROPHY", "SERVE", "COACH", "RELAY"]
    entertainment = ["TRAILER", "ALBUM", "ACTOR", "SINGER", "OSCAR", "NOVEL", "DRAMA", "STAGE"]
    current = ["BUDGET", "MERGER", "TARIFF", "SENATE", "TREATY", "ELECTION", "SUMMIT", "RATE"]
    pool = []
    for w in sports:
        pool.append(_cand(w, "sports", f"Daily headline descriptor for item {len(pool)}"))
    for w in entertainment:
        pool.append(_cand(w, "entertainment", f"Daily headline descriptor for item {len(pool)}"))
    for w in current:
        pool.append(_cand(w, "current_affairs", f"Daily headline descriptor for item {len(pool)}"))
    return pool


def _wrap_for_check_puzzle(grid: list[str], words: list[dict], news_date: str = "2026-12-30") -> dict:
    """Wrap grid and words in a minimal valid puzzle dict for check_puzzle.check()."""
    plays = []
    for persona in sorted(check_puzzle.LIMIT):
        plays.append(
            {
                "persona": persona,
                "attempts": [{"word": w["id"], "guess": w["answer"]} for w in words],
                "gave_up": False,
                "words_solved": len(words),
            }
        )
    return {
        "puzzle_id": "test-1",
        "news_date": news_date,
        "grid": grid,
        "words": words,
        "plays": plays,
    }


class TestVerifyGrid(unittest.TestCase):
    def test_sample_puzzle_passes(self) -> None:
        sample = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(verify_grid(sample["grid"], sample["words"]), [])
        self.assertEqual(check_puzzle.check(sample), [])

    def test_rejects_bad_dimensions_and_chars(self) -> None:
        errs = verify_grid(["A" * 9] * 8, [])
        self.assertTrue(errs)
        errs = verify_grid(["a" * 9] + ["#" * 9] * 8, [])
        self.assertTrue(errs)

    def test_rejects_accidental_parallel_run(self) -> None:
        # Two adjacent horizontal words CAT and DOG create accidental 2-letter vertical runs CD, AO, TG.
        grid = [
            "CAT######",
            "DOG######",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
        ]
        words = [
            {"id": "1A", "direction": "across", "row": 1, "col": 1, "answer": "CAT"},
            {"id": "4A", "direction": "across", "row": 2, "col": 1, "answer": "DOG"},
        ]
        errs = verify_grid(grid, words, size=9, target_count=2)
        self.assertTrue(any("1D" in e or "2D" in e or "3D" in e for e in errs), errs)

    def test_rejects_word_extension_run(self) -> None:
        grid = [
            "CATDOG###",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
        ]
        words = [
            {"id": "1A", "direction": "across", "row": 1, "col": 1, "answer": "CAT"},
            {"id": "2A", "direction": "across", "row": 1, "col": 4, "answer": "DOG"},
        ]
        errs = verify_grid(grid, words, size=9, target_count=2)
        self.assertTrue(errs)

    def test_rejects_disconnected_words(self) -> None:
        grid = [
            "CAT######",
            "#########",
            "#########",
            "######DOG",
            "#########",
            "#########",
            "#########",
            "#########",
            "#########",
        ]
        words = [
            {"id": "1A", "direction": "across", "row": 1, "col": 1, "answer": "CAT"},
            {"id": "2A", "direction": "across", "row": 4, "col": 7, "answer": "DOG"},
        ]
        errs = verify_grid(grid, words, size=9, target_count=2)
        self.assertIn("words are not all connected", errs)

    def test_rejects_duplicate_answer_and_wrong_count(self) -> None:
        sample = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
        words_short = sample["words"][:-1]
        errs = verify_grid(sample["grid"], words_short)
        self.assertTrue(any("need exactly 8 words" in e for e in errs), errs)

        words_dup = copy.deepcopy(sample["words"])
        words_dup[1]["answer"] = words_dup[0]["answer"]
        errs = verify_grid(sample["grid"], words_dup)
        self.assertIn("duplicate answer", errs)

    def test_rejects_wrong_numbering(self) -> None:
        sample = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
        words = copy.deepcopy(sample["words"])
        words[0]["id"] = "99D"
        errs = verify_grid(sample["grid"], words)
        self.assertTrue(any("1D" in e or "99D" in e for e in errs), errs)


class TestBuildGrid(unittest.TestCase):
    def test_tight_exact_8_words_from_sample(self) -> None:
        sample = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
        candidates = [
            {
                "answer": w["answer"],
                "clue": w["clue"],
                "topic": w["topic"],
                "source": w["source"],
            }
            for w in sample["words"]
        ]
        grid, words = build_grid(candidates, seed=42, max_time_sec=5.0)
        self.assertEqual(len(grid), 9)
        self.assertEqual(len(words), 8)
        self.assertEqual(verify_grid(grid, words), [])
        self.assertEqual(check_puzzle.check(_wrap_for_check_puzzle(grid, words)), [])

    def test_multiple_seeds_pass_check_puzzle_and_are_deterministic(self) -> None:
        pool = _make_pool_24()
        targets = {"sports": 2, "entertainment": 3, "current_affairs": 3}

        g1, w1 = build_grid(pool, topic_targets=targets, seed=7)
        g2, w2 = build_grid(pool, topic_targets=targets, seed=7)
        self.assertEqual(g1, g2)
        self.assertEqual(w1, w2)

        distinct_grids = set()
        for seed in range(10):
            grid, words = build_grid(pool, topic_targets=targets, seed=seed, max_time_sec=5.0)
            self.assertEqual(verify_grid(grid, words), [], f"seed={seed}")
            self.assertEqual(check_puzzle.check(_wrap_for_check_puzzle(grid, words)), [], f"seed={seed}")
            counts = Counter(w["topic"] for w in words)
            self.assertEqual(dict(counts), targets, f"seed={seed}")
            distinct_grids.add(tuple(grid))
            # Confirm words are sorted in standard numbering order (numeric prefix, A before D).
            keys = [(int(w["id"][:-1]), 0 if w["id"][-1] == "A" else 1) for w in words]
            self.assertEqual(keys, sorted(keys))
        self.assertGreaterEqual(len(distinct_grids), 2)

    def test_topic_targets_partial_and_infeasible_and_none(self) -> None:
        pool = _make_pool_24()

        # Partial targets (sum < 8): ensure minimums are met.
        grid, words = build_grid(pool, topic_targets={"sports": 2, "entertainment": 2}, seed=11)
        self.assertEqual(verify_grid(grid, words), [])
        counts = Counter(w["topic"] for w in words)
        self.assertGreaterEqual(counts["sports"], 2)
        self.assertGreaterEqual(counts["entertainment"], 2)

        # Infeasible targets: only 1 sports word available, 2 requested.
        scarce_pool = [c for c in pool if c["topic"] != "sports"] + [
            _cand("STRIKER", "sports", "Player who scored late winner")
        ]
        grid, words = build_grid(
            scarce_pool,
            topic_targets={"sports": 2, "entertainment": 3, "current_affairs": 3},
            seed=13,
        )
        self.assertEqual(verify_grid(grid, words), [])
        counts = Counter(w["topic"] for w in words)
        self.assertEqual(counts["sports"], 1)
        self.assertEqual(sum(counts.values()), 8)

        # topic_targets=None
        grid, words = build_grid(pool, topic_targets=None, seed=19)
        self.assertEqual(verify_grid(grid, words), [])
        self.assertEqual(check_puzzle.check(_wrap_for_check_puzzle(grid, words)), [])

    def test_sanitization_deduplication_and_field_preservation(self) -> None:
        base = _make_pool_24()[:10]
        raw_candidates = [
            _cand("hi", "sports", "Too short"),
            _cand("ABCDEFGHIJ", "sports", "Too long"),
            _cand("12345", "sports", "No letters"),
            _cand("new-york", "current_affairs", "Big Apple skyline", extra_tag="keep-me"),
            _cand("NEW YORK", "sports", "Duplicate after sanitize", extra_tag="drop-me"),
            {"clue": "Missing answer", "topic": "other", "source": _make_source("x")},
        ] + base
        snapshot = copy.deepcopy(raw_candidates)
        grid, words = build_grid(raw_candidates, target_count=8, size=9, seed=3)

        # Caller input must not be mutated.
        self.assertEqual(raw_candidates, snapshot)
        self.assertEqual(verify_grid(grid, words), [])
        for w in words:
            self.assertRegex(w["answer"], r"^[A-Z]{3,9}$")
            self.assertIn("clue", w)
            self.assertIn("topic", w)
            self.assertIn("source", w)
            if w["answer"] == "NEWYORK":
                self.assertEqual(w.get("extra_tag"), "keep-me")
                self.assertEqual(w["topic"], "current_affairs")

    def test_preserves_extra_fields_on_all_returned_words(self) -> None:
        pool = [_cand(w["answer"], w["topic"], w["clue"], custom_meta=i) for i, w in enumerate(_make_pool_24()[:14])]
        grid, words = build_grid(pool, seed=5)
        self.assertEqual(verify_grid(grid, words), [])
        for w in words:
            self.assertIn("custom_meta", w)
            self.assertIsInstance(w["custom_meta"], int)

    def test_raises_value_error_on_impossible_inputs(self) -> None:
        # Too few candidates after filtering.
        with self.assertRaises(ValueError):
            build_grid([_cand("CAT"), _cand("DOG"), _cand("AI"), _cand("cat")], target_count=8)

        # Disjoint shared-letter components (no component has 8 words).
        disjoint = [
            _cand("AAA"), _cand("BBB"), _cand("CCC"), _cand("DDD"),
            _cand("EEE"), _cand("FFF"), _cand("GGG"), _cand("HHH"),
        ]
        with self.assertRaises(ValueError):
            build_grid(disjoint, target_count=8, size=9, max_time_sec=1.0)

        # Invalid params.
        with self.assertRaises(ValueError):
            build_grid(_make_pool_24(), target_count=0)
        with self.assertRaises(ValueError):
            build_grid(_make_pool_24(), target_count=8, size=2)

    def test_impossible_single_shared_letter_pool_raises(self) -> None:
        # Eight words sharing ONLY the letter 'Q' cannot all cross at the same single cell.
        # (At most 2 words can cross at a single cell: 1 across, 1 down.)
        words = [
            _cand("QAA"), _cand("QBB"), _cand("QCC"), _cand("QDD"),
            _cand("QEE"), _cand("QFF"), _cand("QGG"), _cand("QHH"),
        ]
        with self.assertRaises(ValueError):
            build_grid(words, target_count=8, size=9, max_time_sec=1.0)

    def test_custom_size_and_count(self) -> None:
        pool = [
            _cand("APPLE", "other"),
            _cand("PLANT", "other"),
            _cand("TABLE", "other"),
            _cand("LEMON", "other"),
            _cand("MELON", "other"),
            _cand("STONE", "other"),
            _cand("NOTES", "other"),
        ]
        grid, words = build_grid(pool, target_count=5, size=7, seed=21)
        self.assertEqual(verify_grid(grid, words, size=7, target_count=5), [])

    def test_well_connected_and_fast_on_30_word_pool(self) -> None:
        pool = _make_pool_24() + [
            _cand("PILOT", "current_affairs"),
            _cand("BRIDGE", "current_affairs"),
            _cand("CONCERT", "entertainment"),
            _cand("COMEDY", "entertainment"),
            _cand("KEEPER", "sports"),
            _cand("PITCH", "sports"),
        ]
        targets = {"sports": 2, "entertainment": 3, "current_affairs": 3}
        t0 = time.monotonic()
        grid, words = build_grid(pool, topic_targets=targets, seed=99, max_time_sec=5.0)
        elapsed = time.monotonic() - t0
        self.assertEqual(verify_grid(grid, words), [])
        self.assertLess(elapsed, 3.0)
        # Connected tree needs >= 7 intersections; verify we achieve at least 7.
        filled = sum(ch != "#" for row in grid for ch in row)
        total_len = sum(len(w["answer"]) for w in words)
        intersections = total_len - filled
        self.assertGreaterEqual(intersections, 7)


if __name__ == "__main__":
    unittest.main()
