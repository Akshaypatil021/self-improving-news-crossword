"""Backtracking crossword grid builder and strict validator.

Produces 9x9 (or custom-size) crossword layouts satisfying every grid,
numbering, accidental-run, and connectivity rule enforced by check_puzzle.py.
"""

from __future__ import annotations

import random
import re
import time
from collections import Counter

ACROSS = "across"
DOWN = "down"
ACROSS_BIT = 1
DOWN_BIT = 2
_NON_ALPHA = re.compile(r"[^A-Z]")
_VALID_ROW = re.compile(r"[A-Z#]+")
_VALID_ANSWER = re.compile(r"[A-Z]+")


def _sanitize_candidates(candidates: list[dict], size: int) -> list[dict]:
    """Return deduplicated candidate copies with uppercase A-Z answers of length 3..size."""
    pool: list[dict] = []
    seen: set[str] = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        raw_answer = item.get("answer")
        if not isinstance(raw_answer, str):
            continue
        ans = _NON_ALPHA.sub("", raw_answer.upper())
        if not (3 <= len(ans) <= size):
            continue
        if ans in seen:
            continue
        seen.add(ans)
        cleaned = dict(item)
        cleaned["answer"] = ans
        pool.append(cleaned)
    return pool


def _number_grid(grid: list[str]) -> list[tuple[str, str, int, int, str]]:
    """Compute standard left-to-right, top-to-bottom crossword runs.

    Returns list of (id, direction, row_1idx, col_1idx, answer).
    """
    rows = len(grid)
    cols = len(grid[0]) if rows else 0

    def at(r: int, c: int) -> str:
        return grid[r][c] if 0 <= r < rows and 0 <= c < cols else "#"

    runs: list[tuple[str, str, int, int, str]] = []
    n = 0
    for r in range(rows):
        for c in range(cols):
            if at(r, c) == "#":
                continue
            starts: list[tuple[str, str]] = []
            for direction, dr, dc in ((ACROSS, 0, 1), (DOWN, 1, 0)):
                if at(r - dr, c - dc) == "#" and at(r + dr, c + dc) != "#":
                    letters: list[str] = []
                    y, x = r, c
                    while at(y, x) != "#":
                        letters.append(at(y, x))
                        y += dr
                        x += dc
                    starts.append((direction, "".join(letters)))
            if starts:
                n += 1
                for direction, word in starts:
                    runs.append((f"{n}{direction[0].upper()}", direction, r + 1, c + 1, word))
    return runs


def verify_grid(
    grid: list[str],
    words: list[dict],
    size: int = 9,
    target_count: int = 8,
) -> list[str]:
    """Validate grid and word entries against exact check_puzzle.py layout rules.

    Returns a list of error strings (empty list means valid).
    """
    errors: list[str] = []
    if (
        not isinstance(grid, list)
        or len(grid) != size
        or any(not isinstance(r, str) or len(r) != size or not _VALID_ROW.fullmatch(r) for r in grid)
    ):
        return [f"grid must be {size} strings of {size} characters, A-Z or #"]

    runs_list = _number_grid(grid)
    runs = {wid: (direction, row, col, ans) for wid, direction, row, col, ans in runs_list}

    by_id: dict[str, dict] = {}
    for w in words:
        if not isinstance(w, dict) or "id" not in w:
            errors.append("word entry missing id")
            continue
        by_id[w["id"]] = w

    if len(words) != target_count or len(by_id) != target_count:
        errors.append(f"need exactly {target_count} words with unique ids")

    answers = [w.get("answer") for w in words if isinstance(w, dict)]
    if len(set(answers)) != len(answers):
        errors.append("duplicate answer")

    listed: dict[str, tuple] = {}
    for wid, w in by_id.items():
        ans = w.get("answer")
        if not isinstance(ans, str) or not _VALID_ANSWER.fullmatch(ans):
            errors.append(f"{wid}: answer must contain only A-Z")
        elif len(ans) < 3 or len(ans) > size:
            errors.append(f"{wid}: answer length must be 3..{size}")
        listed[wid] = (w.get("direction"), w.get("row"), w.get("col"), ans)

    for wid in sorted(runs.keys() | listed.keys()):
        if runs.get(wid) != listed.get(wid):
            errors.append(f"{wid}: grid has {runs.get(wid)}, words has {listed.get(wid)}")

    cells = {(r, c) for r in range(size) for c in range(size) if grid[r][c] != "#"}
    if target_count > 0 and not cells:
        errors.append("grid has no letters")
    else:
        seen: set[tuple[int, int]] = set()
        todo = list(cells)[:1]
        while todo:
            r, c = todo.pop()
            if (r, c) in seen or (r, c) not in cells:
                continue
            seen.add((r, c))
            todo.extend(((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)))
        if seen != cells:
            errors.append("words are not all connected")

    return errors


def _topic_error(
    counts: Counter[str],
    topic_targets: dict[str, int] | None,
    target_count: int,
) -> int:
    if not topic_targets:
        return 0
    total_target = sum(topic_targets.values())
    if total_target < target_count:
        return sum(max(0, t - counts.get(k, 0)) for k, t in topic_targets.items())
    keys = topic_targets.keys() | counts.keys()
    return sum(abs(counts.get(k, 0) - topic_targets.get(k, 0)) for k in keys)


def _min_possible_topic_error(
    counts: Counter[str],
    remaining: int,
    topic_targets: dict[str, int] | None,
    target_count: int,
) -> int:
    """Optimistic lower bound on final _topic_error given current counts and remaining slots."""
    if not topic_targets:
        return 0
    total_target = sum(topic_targets.values())
    if total_target < target_count:
        shortage = sum(max(0, t - counts.get(k, 0)) for k, t in topic_targets.items())
        return max(0, shortage - remaining)
    shortage = sum(max(0, t - counts.get(k, 0)) for k, t in topic_targets.items())
    excess = sum(max(0, counts.get(k, 0) - topic_targets.get(k, 0)) for k in counts)
    # Each remaining word can reduce shortage by at most 1 (if it belongs to a short topic);
    # otherwise it increases excess by 1.
    if remaining <= shortage:
        return excess + (shortage - remaining)
    # All shortage can be filled, leaving (remaining - shortage) forced excess words.
    return excess + (remaining - shortage)


def _largest_component_size(words: list[str]) -> int:
    """Return size of largest connected component in the shared-letter graph."""
    n = len(words)
    if n == 0:
        return 0
    sets = [set(w) for w in words]
    visited = [False] * n
    best = 0
    for start in range(n):
        if visited[start]:
            continue
        stack = [start]
        visited[start] = True
        comp = 0
        while stack:
            u = stack.pop()
            comp += 1
            su = sets[u]
            for v in range(n):
                if not visited[v] and (su & sets[v]):
                    visited[v] = True
                    stack.append(v)
        if comp > best:
            best = comp
    return best


def _best_achievable_topic_error(
    topics: list[str],
    topic_targets: dict[str, int] | None,
    target_count: int,
) -> int:
    """Minimum _topic_error achievable by selecting any target_count items from topics."""
    if not topic_targets:
        return 0
    avail = Counter(topics)
    total_target = sum(topic_targets.values())
    if total_target < target_count:
        return sum(max(0, t - avail.get(k, 0)) for k, t in topic_targets.items())
    # Greedily take as many words as possible from target topics up to each target.
    matched = sum(min(avail.get(k, 0), max(0, t)) for k, t in topic_targets.items())
    used_matched = min(matched, target_count)
    shortage = sum(max(0, t) for t in topic_targets.values()) - used_matched
    excess = target_count - used_matched
    return shortage + excess


def _can_meet_topic_targets_in_pool(
    topics: list[str],
    topic_targets: dict[str, int] | None,
    target_count: int,
) -> bool:
    if not topic_targets:
        return True
    if any(v < 0 for v in topic_targets.values()):
        return False
    total_target = sum(topic_targets.values())
    if total_target > target_count:
        return False
    avail = Counter(topics)
    return all(avail.get(k, 0) >= v for k, v in topic_targets.items())


def _materialize(
    placements: list[tuple[int, int, int, int]],
    pool: list[dict],
    size: int,
) -> tuple[list[str], list[dict]]:
    """Build grid strings and standard-numbered word list from raw placements."""
    board = [["#" for _ in range(size)] for _ in range(size)]
    placed_map: dict[tuple[str, int, int, str], dict] = {}
    for w_idx, dir_bit, r, c in placements:
        cand = pool[w_idx]
        word = cand["answer"]
        dr, dc = (0, 1) if dir_bit == ACROSS_BIT else (1, 0)
        for i, ch in enumerate(word):
            board[r + i * dr][c + i * dc] = ch
        direction = ACROSS if dir_bit == ACROSS_BIT else DOWN
        placed_map[(direction, r + 1, c + 1, word)] = cand

    grid = ["".join(row) for row in board]
    runs = _number_grid(grid)
    numbered: list[dict] = []
    for wid, direction, row, col, ans in runs:
        src = placed_map.get((direction, row, col, ans))
        if src is None:
            raise RuntimeError(f"Accidental run detected during materialization: {wid} {direction} ({row},{col}) {ans}")
        entry = dict(src)
        entry["id"] = wid
        entry["direction"] = direction
        entry["row"] = row
        entry["col"] = col
        entry["answer"] = ans
        numbered.append(entry)
    return grid, numbered


def build_grid(
    candidates: list[dict],
    target_count: int = 8,
    size: int = 9,
    topic_targets: dict[str, int] | None = None,
    seed: int | None = None,
    max_time_sec: float = 5.0,
) -> tuple[list[str], list[dict]]:
    """Build a valid connected crossword grid from candidate words.

    Selects ``target_count`` unique sanitized words from ``candidates`` using
    backtracking search that matches ``topic_targets`` as closely as possible
    and prefers well-connected crossings and balanced across/down counts.

    Raises ``ValueError`` if no valid connected layout exists within constraints.
    """
    if size < 3:
        raise ValueError(f"Grid size must be >= 3, got {size}")
    if target_count <= 0:
        raise ValueError(f"target_count must be positive, got {target_count}")

    pool = _sanitize_candidates(candidates, size)
    if len(pool) < target_count:
        raise ValueError(
            f"Need at least {target_count} valid unique words of length 3..{size}, got {len(pool)}"
        )

    words = [c["answer"] for c in pool]
    topics = [str(c.get("topic", "other")) for c in pool]
    n_pool = len(pool)

    if _largest_component_size(words) < target_count:
        raise ValueError(
            f"Cannot form a connected {target_count}-word crossword: "
            "largest shared-letter component is too small"
        )

    rng = random.Random(seed)
    start_time = time.monotonic()
    deadline = start_time + max(0.05, float(max_time_sec))

    # Precompute letter frequency across pool and per-word letter index positions.
    letter_freq: Counter[str] = Counter()
    for w in words:
        for ch in set(w):
            letter_freq[ch] += 1

    word_letter_pos: list[dict[str, tuple[int, ...]]] = []
    word_conn_score: list[float] = []
    for w in words:
        pos: dict[str, list[int]] = {}
        for i, ch in enumerate(w):
            pos.setdefault(ch, []).append(i)
        word_letter_pos.append({ch: tuple(idxs) for ch, idxs in pos.items()})
        # Prefer longer words with widely shared distinct letters as anchors.
        shared = sum(letter_freq[ch] - 1 for ch in pos)
        word_conn_score.append(shared + 0.35 * len(w))

    # Reusable mutable board state for backtracking.
    board = [["" for _ in range(size)] for _ in range(size)]
    dir_mask = [[0 for _ in range(size)] for _ in range(size)]
    used = [False] * n_pool
    topic_counts: Counter[str] = Counter()
    topic_avail = Counter(topics)
    placements: list[tuple[int, int, int, int]] = []
    occupied: list[tuple[int, int]] = []

    best_score: tuple[int, int, int] | None = None
    best_placements: list[tuple[int, int, int, int]] | None = None
    polish_deadline: float | None = None
    target_err_floor = _best_achievable_topic_error(topics, topic_targets, target_count)
    exact_target_mode = (
        topic_targets is not None
        and sum(topic_targets.values()) == target_count
    )

    def can_place(word: str, dir_bit: int, r: int, c: int) -> int:
        """Return crossing count (>= 0) if legal on current board, or -1 if illegal."""
        length = len(word)
        if dir_bit == ACROSS_BIT:
            dr, dc, pr, pc = 0, 1, 1, 0
            if r < 0 or r >= size or c < 0 or c + length > size:
                return -1
        else:
            dr, dc, pr, pc = 1, 0, 0, 1
            if c < 0 or c >= size or r < 0 or r + length > size:
                return -1

        # Cells immediately before start and after end must be empty.
        br, bc = r - dr, c - dc
        if 0 <= br < size and 0 <= bc < size and board[br][bc]:
            return -1
        ar, ac = r + length * dr, c + length * dc
        if 0 <= ar < size and 0 <= ac < size and board[ar][ac]:
            return -1

        crossings = 0
        for i, ch in enumerate(word):
            y = r + i * dr
            x = c + i * dc
            existing = board[y][x]
            if existing:
                if existing != ch or (dir_mask[y][x] & dir_bit):
                    return -1
                crossings += 1
            else:
                # Newly filled cell must have no orthogonal perpendicular neighbors.
                n1r, n1c = y - pr, x - pc
                if 0 <= n1r < size and 0 <= n1c < size and board[n1r][n1c]:
                    return -1
                n2r, n2c = y + pr, x + pc
                if 0 <= n2r < size and 0 <= n2c < size and board[n2r][n2c]:
                    return -1
        return crossings

    def place(w_idx: int, dir_bit: int, r: int, c: int) -> list[tuple[int, int]]:
        word = words[w_idx]
        dr, dc = (0, 1) if dir_bit == ACROSS_BIT else (1, 0)
        newly_added: list[tuple[int, int]] = []
        for i, ch in enumerate(word):
            y = r + i * dr
            x = c + i * dc
            if not board[y][x]:
                board[y][x] = ch
                occupied.append((y, x))
                newly_added.append((y, x))
            dir_mask[y][x] |= dir_bit
        used[w_idx] = True
        t = topics[w_idx]
        topic_counts[t] += 1
        topic_avail[t] -= 1
        placements.append((w_idx, dir_bit, r, c))
        return newly_added

    def unplace(w_idx: int, dir_bit: int, r: int, c: int, newly_added: list[tuple[int, int]]) -> None:
        word = words[w_idx]
        dr, dc = (0, 1) if dir_bit == ACROSS_BIT else (1, 0)
        placements.pop()
        t = topics[w_idx]
        topic_counts[t] -= 1
        if topic_counts[t] == 0:
            del topic_counts[t]
        topic_avail[t] += 1
        used[w_idx] = False
        for i in range(len(word)):
            y = r + i * dr
            x = c + i * dc
            dir_mask[y][x] &= ~dir_bit
        if newly_added:
            for y, x in newly_added:
                board[y][x] = ""
            del occupied[-len(newly_added):]

    def generate_moves(strict_topic: bool, remaining: int) -> list[tuple[float, int, int, int, int, int]]:
        """Generate legal crossing placements scored best-first."""
        moves: list[tuple[float, int, int, int, int, int]] = []
        # Pre-check which topics are still allowed/needed.
        if strict_topic and topic_targets is not None:
            for t, target in topic_targets.items():
                if target - topic_counts.get(t, 0) > topic_avail.get(t, 0):
                    return moves

        # Group occupied single-direction cells by character and perpendicular direction.
        cross_points: dict[tuple[str, int], list[tuple[int, int]]] = {}
        for y, x in occupied:
            mask = dir_mask[y][x]
            if mask == ACROSS_BIT:
                cross_points.setdefault((board[y][x], DOWN_BIT), []).append((y, x))
            elif mask == DOWN_BIT:
                cross_points.setdefault((board[y][x], ACROSS_BIT), []).append((y, x))

        if not cross_points:
            return moves

        across_so_far = sum(1 for _, d, _, _ in placements if d == ACROSS_BIT)
        down_so_far = len(placements) - across_so_far

        for w_idx in range(n_pool):
            if used[w_idx]:
                continue
            t = topics[w_idx]
            topic_bonus = 0.0
            if topic_targets is not None:
                tgt = topic_targets.get(t, 0)
                cur = topic_counts.get(t, 0)
                if strict_topic:
                    if exact_target_mode and cur >= tgt:
                        continue
                    if not exact_target_mode:
                        # Still allow non-short topics only if enough slots remain for all shortages.
                        shortage = sum(max(0, tv - topic_counts.get(tk, 0)) for tk, tv in topic_targets.items())
                        need_this = max(0, tgt - cur)
                        if need_this == 0 and shortage >= remaining:
                            continue
                if cur < tgt:
                    topic_bonus = 4.0 + (tgt - cur)
                elif exact_target_mode:
                    topic_bonus = -5.0

            word = words[w_idx]
            pos_map = word_letter_pos[w_idx]
            seen_pos: set[tuple[int, int, int]] = set()
            base_score = topic_bonus + 0.08 * word_conn_score[w_idx]

            for (ch, dir_bit), coords in cross_points.items():
                idxs = pos_map.get(ch)
                if not idxs:
                    continue
                dr, dc = (0, 1) if dir_bit == ACROSS_BIT else (1, 0)
                dir_bonus = 0.35 if (
                    (dir_bit == ACROSS_BIT and across_so_far <= down_so_far)
                    or (dir_bit == DOWN_BIT and down_so_far <= across_so_far)
                ) else 0.0

                for y, x in coords:
                    for i in idxs:
                        r = y - i * dr
                        c = x - i * dc
                        key = (dir_bit, r, c)
                        if key in seen_pos:
                            continue
                        seen_pos.add(key)
                        crossings = can_place(word, dir_bit, r, c)
                        if crossings >= 1:
                            # Strongly prefer multi-crossings; small jitter breaks ties deterministically by seed.
                            priority = (
                                base_score
                                + 3.0 * crossings
                                + dir_bonus
                                + rng.random() * 0.25
                            )
                            moves.append((priority, crossings, w_idx, dir_bit, r, c))

        moves.sort(key=lambda m: m[0], reverse=True)
        return moves

    def evaluate_complete() -> tuple[int, int, int]:
        err = _topic_error(topic_counts, topic_targets, target_count)
        total_letters = sum(len(words[w_idx]) for w_idx, _, _, _ in placements)
        intersections = total_letters - len(occupied)
        across_cnt = sum(1 for _, d, _, _ in placements if d == ACROSS_BIT)
        imbalance = abs(across_cnt - (target_count - across_cnt))
        return (err, -intersections, imbalance)

    def stop_search(now: float) -> bool:
        if now >= deadline:
            return True
        if polish_deadline is not None and now >= polish_deadline:
            return True
        return False

    def search(
        depth: int,
        strict_topic: bool,
        node_limit: int | None,
        state: list[int],
        move_cap: int | None,
    ) -> bool:
        """DFS backtracking. Returns True if caller should stop early."""
        nonlocal best_score, best_placements, polish_deadline
        state[0] += 1
        if state[0] & 63 == 0 or depth == target_count:
            now = time.monotonic()
            if stop_search(now):
                return True
        if node_limit is not None and state[0] >= node_limit:
            return True

        remaining = target_count - depth
        if remaining == 0:
            score = evaluate_complete()
            if best_score is None or score < best_score:
                best_score = score
                best_placements = list(placements)
                if score[0] <= target_err_floor and polish_deadline is None:
                    now = time.monotonic()
                    polish_deadline = min(deadline, now + min(0.20, max_time_sec * 0.20))
                # Stop early once we have an optimal-topic, richly crossed, balanced grid.
                if score[0] <= target_err_floor and (-score[1]) >= target_count + 1 and score[2] <= 1:
                    return True
            return False

        # Branch-and-bound on topic error if we already have a complete solution.
        if best_score is not None:
            lb_err = _min_possible_topic_error(topic_counts, remaining, topic_targets, target_count)
            if lb_err > best_score[0]:
                return False

        # Quick feasibility check for strict topic mode.
        if strict_topic and topic_targets is not None:
            shortage = sum(max(0, t - topic_counts.get(k, 0)) for k, t in topic_targets.items())
            if shortage > remaining:
                return False

        moves = generate_moves(strict_topic, remaining)
        if not moves:
            return False

        if move_cap is not None and len(moves) > move_cap:
            moves = moves[:move_cap]

        for _, _, w_idx, dir_bit, r, c in moves:
            newly_added = place(w_idx, dir_bit, r, c)
            done = search(depth + 1, strict_topic, node_limit, state, move_cap)
            unplace(w_idx, dir_bit, r, c, newly_added)
            if done:
                return True
            if best_placements is not None and (node_limit is not None and state[0] >= node_limit):
                return True
        return False

    def anchor_order(strict_topic: bool) -> list[int]:
        indices = list(range(n_pool))
        if strict_topic and topic_targets is not None and exact_target_mode:
            indices = [i for i in indices if topic_targets.get(topics[i], 0) > 0]
        scored: list[tuple[float, int]] = []
        for i in indices:
            bonus = 0.0
            if topic_targets is not None and topic_targets.get(topics[i], 0) > 0:
                bonus = 2.0
            scored.append((word_conn_score[i] + bonus + rng.random() * 0.5, i))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [i for _, i in scored]

    def centered_anchors(length: int) -> list[tuple[int, int, int]]:
        mid = size // 2
        start = (size - length) // 2
        pts = [
            (ACROSS_BIT, mid, start),
            (DOWN_BIT, start, mid),
        ]
        if mid - 1 >= 0:
            pts.append((ACROSS_BIT, mid - 1, start))
            pts.append((DOWN_BIT, start, mid - 1))
        return pts

    def all_anchors(length: int) -> list[tuple[int, int, int]]:
        mid = (size - 1) / 2.0
        pts: list[tuple[float, int, int, int]] = []
        for r in range(size):
            for c in range(size - length + 1):
                dist = abs(r - mid) + abs(c + (length - 1) / 2.0 - mid)
                pts.append((dist, ACROSS_BIT, r, c))
        for c in range(size):
            for r in range(size - length + 1):
                dist = abs(c - mid) + abs(r + (length - 1) / 2.0 - mid)
                pts.append((dist, DOWN_BIT, r, c))
        pts.sort(key=lambda x: x[0])
        return [(d, r, c) for _, d, r, c in pts]

    def run_pass(
        strict_topic: bool,
        pass_deadline: float,
        node_limit_per_anchor: int | None,
        move_cap: int | None,
        use_all_anchors: bool,
        max_roots: int | None,
    ) -> None:
        nonlocal deadline
        saved_deadline = deadline
        deadline = min(saved_deadline, pass_deadline)
        try:
            roots = anchor_order(strict_topic)
            if max_roots is not None:
                roots = roots[:max_roots]
            for root_idx in roots:
                if stop_search(time.monotonic()):
                    break
                anchors = all_anchors(len(words[root_idx])) if use_all_anchors else centered_anchors(len(words[root_idx]))
                for dir_bit, r, c in anchors:
                    if stop_search(time.monotonic()):
                        break
                    if can_place(words[root_idx], dir_bit, r, c) < 0:
                        continue
                    newly = place(root_idx, dir_bit, r, c)
                    state = [0]
                    search(1, strict_topic, node_limit_per_anchor, state, move_cap)
                    unplace(root_idx, dir_bit, r, c, newly)
                    if best_score is not None and best_score[0] <= target_err_floor:
                        if polish_deadline is not None and time.monotonic() >= polish_deadline:
                            return
                        if (-best_score[1]) >= target_count + 1 and best_score[2] <= 1:
                            return
        finally:
            deadline = saved_deadline

    exact_feasible = _can_meet_topic_targets_in_pool(topics, topic_targets, target_count)

    # Phase 1: Fast exact-topic search (centered anchors, limited per-anchor budget).
    if topic_targets is not None and exact_feasible:
        p1_end = min(deadline, start_time + min(max_time_sec * 0.45, 2.0))
        run_pass(
            strict_topic=True,
            pass_deadline=p1_end,
            node_limit_per_anchor=600,
            move_cap=24,
            use_all_anchors=False,
            max_roots=12,
        )
        # Phase 1b: Deeper exact-topic search if not yet found.
        if best_placements is None and time.monotonic() < p1_end:
            run_pass(
                strict_topic=True,
                pass_deadline=p1_end,
                node_limit_per_anchor=None,
                move_cap=None,
                use_all_anchors=True,
                max_roots=None,
            )

    # Phase 2: Best-effort search (no strict topic cap) if no solution yet.
    if best_placements is None and time.monotonic() < deadline:
        p2_fast_end = min(deadline, time.monotonic() + min(max_time_sec * 0.35, 1.5))
        run_pass(
            strict_topic=False,
            pass_deadline=p2_fast_end,
            node_limit_per_anchor=600,
            move_cap=24,
            use_all_anchors=False,
            max_roots=12,
        )

    # Phase 2b: Exhaustive fallback across all anchor positions and moves.
    if best_placements is None and time.monotonic() < deadline:
        run_pass(
            strict_topic=False,
            pass_deadline=deadline,
            node_limit_per_anchor=None,
            move_cap=None,
            use_all_anchors=True,
            max_roots=None,
        )

    if best_placements is None:
        raise ValueError(
            f"No valid connected {target_count}-word layout found in {size}x{size} grid "
            f"(pool size {n_pool}, time limit {max_time_sec:.2f}s)"
        )

    grid, numbered = _materialize(best_placements, pool, size)
    errors = verify_grid(grid, numbered, size=size, target_count=target_count)
    if errors:
        raise ValueError(f"Internal grid validation failed: {'; '.join(errors)}")
    return grid, numbered
