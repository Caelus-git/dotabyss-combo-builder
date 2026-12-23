"""Rotated draws. Draw j -> pattern j%6, end (j//6)%2, seed = window start + j.

Engine vote s covers draws 12*s .. 12*s+11, so engine finals of n votes are exactly draws
0 .. 12n-1 of window T, in the order of engine.final_draws(n)."""

PATTERNS = 6
ENDS = 2
BOUNDS = ('advance', 'hold')  # movement of the adds that end 0 / 1 stands for, checked by the tee
CELLS = PATTERNS * ENDS
WINDOW_SIZE = 2_000_000
WINDOWS = {'T': 0, 'S': 2_000_000, 'J': 4_000_000}  # ship / reference selection / judgement


def _whole(*values):
    if any(type(v) is not int for v in values):
        raise TypeError('draw numbers are plain integers')


def cell(pattern, end):
    """0..11, the position of (pattern, end) inside one row of twelve draws."""
    _whole(pattern, end)
    if not (0 <= pattern < PATTERNS and 0 <= end < ENDS):
        raise ValueError(f'pattern {pattern} / end {end}')
    return PATTERNS * end + pattern


def draw(j, window='T'):
    """Draw number -> (pattern, end, seed)."""
    _whole(j)
    if window not in WINDOWS:
        raise ValueError(f'window {window!r}')
    if not 0 <= j < WINDOW_SIZE:
        raise ValueError(f'draw {j} leaves the window')
    return j % PATTERNS, (j // PATTERNS) % ENDS, WINDOWS[window] + j


def number(pattern, end, seed):
    """(pattern, end, seed) -> (window, j). Rejects a triple the rule never produces."""
    _whole(seed)
    if not 0 <= seed < WINDOW_SIZE * len(WINDOWS):
        raise ValueError(f'seed {seed} is outside every window')
    window = next(k for k, start in WINDOWS.items() if start <= seed < start + WINDOW_SIZE)
    j = seed - WINDOWS[window]
    if j % CELLS != cell(pattern, end):
        raise ValueError(f'seed {seed} does not belong to pattern {pattern}, end {end}')
    return window, j


def rows(start, stop, window='T'):
    """Whole rows (12 draws each) start .. stop-1."""
    _whole(start, stop)
    if window not in WINDOWS or not 0 <= start <= stop <= WINDOW_SIZE // CELLS:
        raise ValueError(f'rows {start}..{stop} of window {window!r}')
    return [draw(j, window) for j in range(CELLS * start, CELLS * stop)]


def vote_seed(pattern, end, vote):
    """Engine vote number -> fight seed."""
    _whole(vote)
    seed = CELLS * vote + cell(pattern, end)
    if not 0 <= vote or seed >= WINDOW_SIZE:
        raise ValueError(f'vote {vote} leaves window T')
    return seed


def vote_of(pattern, end, seed):
    """Fight seed -> engine vote number. Inverse of vote_seed."""
    window, j = number(pattern, end, seed)
    if window != 'T':
        raise ValueError('engine votes live in window T')
    return j // CELLS


def shared_seed(pattern, end, vote):
    """Engine before S7: one seed for all twelve fights of a vote."""
    cell(pattern, end)
    _whole(vote)
    if vote < 0:
        raise ValueError(f'vote {vote}')
    return vote


# Name stored in the ledger -> how an engine draw (pattern, end, vote) becomes the fight seed.
SHARED, ROTATED = 'shared-v1', 'rotated12-v1'
SEED_RULES = {SHARED: shared_seed, ROTATED: vote_seed}
