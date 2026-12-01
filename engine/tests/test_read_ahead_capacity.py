"""The verification budget and reading ahead's capacity (25 Oct 2026, the verify2 builder; docs/verify-bfs-2026-10-25.md,
options (b), (c) and (h); changed on purpose 30 Nov 2026, Noemi's decisions in the 80/20 round).

The review of 25 Oct measured the library (78,102 kept comments): about 2,700 pass their 30 days a day, the site read 9,600
a day against a cap of 11,520, and a week's outage would cost about 2,200 comments, ten days about 10,400. At 4,500
verification reads a day a ten-day outage loses nothing. The answers' last two tiers (the products behind the picks, and
those after them: fallbacks that are rarely shown) need a fresh check only at answer time, so they are read every 5 days
instead of every 40 hours, which frees about 1,260 reads a day.

Since 30 Nov 2026 the plan reads ahead only the quotes answers show (config.READ_AHEAD_TIERS 1, no tier behind them) and
no kept comment for its own sake (config.LIBRARY_VERIFY_READS 0): on the frozen library of 30 Nov about 3,720 reads a
day fall due, where about 10,000 would under the rules of 25 Oct. These tests keep reading ahead's capacity matched to
what falls due, inside Reddit's limits and the visitors' reserve. Nothing here reaches the network.
"""

from engine import config

# The review's numbers: the answers the plan job would check (559 requests): 5,557 shown comments, 1,468 next in line,
# 881 behind the picks, 2,266 after those.
FIRST_TWO_TIERS = 5_557 + 1_468
LAST_TWO_TIERS = 881 + 2_266
# The upkeep audit's of 30 Nov 2026, on the frozen library (559 requests): shown, next in line, behind the picks, after.
TIERS_30_NOV = (6_203, 1_735, 1_055, 2_625)
PINGS_A_DAY = 24 * 12
# The site read 9,600 a day against a cap of 11,520 on 24 Oct 2026: it reaches 83% of what a day of pings could read.
REACHED = 9_600 / 11_520


def reads_due_a_day(tiers=TIERS_30_NOV) -> float:
    """What falls due a day: the first READ_AHEAD_TIERS tiers every READ_AHEAD_AGAIN_HOURS (the shown one since 30 Nov
    2026), those behind them every PLAN_FALLBACK_TIER_DAYS when it is set (never since), and the kept comments the plan
    lists a day (none since)."""
    ahead = sum(tiers[:config.READ_AHEAD_TIERS])
    days = config.PLAN_FALLBACK_TIER_DAYS
    behind = sum(tiers[config.READ_AHEAD_TIERS:]) / days if days else 0
    return ahead * 24 / config.READ_AHEAD_AGAIN_HOURS + behind + config.LIBRARY_VERIFY_READS


def test_the_plan_asks_for_no_kept_comment_a_day():
    # Changed on purpose 30 Nov 2026 (Noemi's decision): no blanket re-read and no trickle, where it asked for 4,500.
    assert config.LIBRARY_VERIFY_READS == 0


def test_only_the_shown_comments_are_read_ahead_every_40_hours():
    # Changed on purpose 30 Nov 2026 (Noemi's decision): only the quotes answers show are read ahead, and any other
    # quote is checked as its answer is made. From 25 Oct the first two tiers were read every 40 hours and the last two
    # every 5 days, which freed the review's "about 1,260 reads a day".
    assert config.READ_AHEAD_TIERS == 1 and config.PLAN_FALLBACK_TIER_DAYS is None
    assert config.READ_AHEAD_AGAIN_HOURS == 40
    old = (FIRST_TWO_TIERS + LAST_TWO_TIERS) * 24 / 40
    then = FIRST_TWO_TIERS * 24 / 40 + LAST_TWO_TIERS / 5
    assert round(old - then, -1) == 1_260  # the review's "about 1,260 reads a day" freed on 25 Oct
    shown, next_in_line, behind, after = TIERS_30_NOV
    rules_of_25_oct = (shown + next_in_line) * 24 / 40 + (behind + after) / 5 + 4_500
    assert round(reads_due_a_day(), -1) == 3_720 and round(rules_of_25_oct, -2) == 10_000


def test_a_day_of_pings_reads_what_falls_due_with_room_to_spare():
    # 14,000 or so a day against about 3,720 (about 9,300 on 25 Oct): even at the 83% the site reaches, a day of pings
    # reads it all and clears a backlog (after an outage) at over 2,000 a day.
    per_ping = config.READ_AHEAD_PER_PING
    assert per_ping * PINGS_A_DAY >= 1.4 * reads_due_a_day()
    assert per_ping * PINGS_A_DAY * REACHED >= 1.2 * reads_due_a_day()


def test_a_ping_reaches_its_reads_in_its_seconds_even_at_the_slowest_read_seen():
    # The live site's logs of 15 to 17 Oct 2026: in batches of 8 a ping read 24 to 32 reads in 5 s, a batch taking 1.25 to
    # 1.67 s, of which the reads' spacing (LIVE_CHECK_MIN_INTERVAL: 0.7 s for 8) was a part: a read took 0.97 s at most.
    # With reads overlapping, a ping starts min(1 / spacing, parallel / read) reads a second.
    spacing, parallel = config.LIVE_CHECK_MIN_INTERVAL, config.READ_AHEAD_PARALLEL
    slowest_read = 1.67 - (8 - 1) * spacing
    rate = min(1 / spacing, parallel / slowest_read)
    assert int(rate * config.READ_AHEAD_SECONDS) >= config.READ_AHEAD_PER_PING
    assert parallel <= config.LIVE_CHECK_PARALLEL  # no more at once than an answer reads


def test_reading_ahead_leaves_visitors_their_reserve_of_reddits_reads():
    # Reddit's embed pages answer about 200 reads in 10 minutes from one address, and the keep-warm ping comes twice in
    # that time: reading ahead takes at most 2 x READ_AHEAD_PER_PING and stops while fewer than READ_AHEAD_KEEP are left.
    # The review (option c) gives visitors 100: two fresh answers of the biggest size (an answer reads 10 to 40 comments)
    # and a margin of 20.
    assert config.READ_AHEAD_PER_PING * 2 + config.READ_AHEAD_KEEP <= 200
    assert config.READ_AHEAD_KEEP >= 100 >= 2 * 40 + 20

