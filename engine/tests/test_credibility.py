"""Module 5, credibility scoring: voice per comment, evidence per product mention, and the mention's weight.

Every comment, writer and thread here is made up (factories.py). No test reads data/. Thresholds are read from
engine/config.py rather than typed in, so Noemi can change a PROPOSED value without breaking a test.
"""

from datetime import datetime, timedelta

import pytest

from engine import config
from engine.credibility import (
    CommenterHistory, EvidenceScore, VoiceScore, badges, copied_comment_ids, mention_weight, repeated_copies,
    score_evidence, score_voice, with_ai_evidence,
)
from engine.extract import ExtractedAgreement
from engine.models import Comment, Thread
from engine.tests.factories import make_comment, make_thread

COLLECTED = "2026-10-06"
RECENT = "2026-09-01T10:00:00Z"  # a month before the thread was collected
PLAIN = {"name": "test_writer"}  # what Parse gives: a name, no account age, karma or flair
USES_IT = "I've used the CeraVe SA Cleanser every day for a year."  # first-hand use, nothing else
# Made-up text of 25 words, for copied text (Noemi's decision 3, 11 Oct 2026): long enough to be a copy.
COPIED = ("The Fernleaf Barrier Balm rescued my winter skin and nothing else I tried came close, so grab it before the "
          "price goes up next month.")


def years_before(moment: str, years: float) -> str:
    when = datetime.fromisoformat(moment.replace("Z", "+00:00")) - timedelta(days=round(365.25 * years))
    return when.date().isoformat()


def account(created: str | None = None, karma: int | None = None, flair: str | None = None, name: str = "test_writer") -> dict:
    return {"name": name, "account_created_at": created, "karma": karma, "flair": flair}


def make_case(body: str = USES_IT, score: int = 2, author: dict | None = PLAIN, created: str = RECENT,
              others: tuple[int, ...] = (1, 1, 2, 2), category: str = "skincare", replies: tuple[str, ...] = (),
              others_body: str = "Nice thread.") -> tuple[Comment, Thread]:
    """One comment (c1aaaa) in a made-up thread, plus other writers' comments with the given scores (and text), plus
    replies to it."""
    comments = [make_comment("c1aaaa", body=body, score=score, author=author, created_at=created)]
    comments += [make_comment(f"o{i}other", body=others_body, score=s, created_at=created) for i, s in enumerate(others)]
    comments += [make_comment(f"r{i}reply", parent_id="c1aaaa", body=text, created_at=created) for i, text in enumerate(replies)]
    community = "SkincareAddiction" if category == "skincare" else "BuyItForLife"
    thread = Thread.model_validate(make_thread(
        category=category, community=community, created_at=created, collected_at=COLLECTED, comments=comments,
    ))
    return thread.comments[0], thread


def voice_for(agreements=(), history=None, **case) -> VoiceScore:
    comment, thread = make_case(**case)
    return score_voice(comment, thread, agreements=agreements, history=history)


# --- Voice: the guide's rubric ---

def test_an_ordinary_owner_in_a_recent_thread_is_medium():
    # One good sign (recent), no red flag: "an ordinary owner".
    voice = voice_for()
    assert voice.level == "medium"
    assert voice.tags == ("recent",)
    assert voice.red_flags == ()


def test_two_good_signs_and_no_red_flag_is_high():
    # Changed on purpose 11 Oct 2026 (Noemi: "recent" counts for nothing): the two signs are now well upvoted and
    # established member; well upvoted and recent were enough before.
    voice = voice_for(score=9, others=(1, 1, 2, 2, 3), author=account(
        created=years_before(RECENT, config.ESTABLISHED_ACCOUNT_YEARS + 1), karma=config.ESTABLISHED_MIN_KARMA))
    assert voice.level == "high"
    assert {"well upvoted", "established member"} <= set(voice.tags)


def test_being_recent_counts_for_nothing():
    # Noemi's decision of 11 Oct 2026: "recent" fired on all 64 comments she labelled, so it told no one apart, and the
    # rules called 52 voices high where she called 31. It is still recorded as a tag; its weight is 0.
    assert config.VOICE_SIGN_WEIGHTS["recent"] == 0
    voice = voice_for(score=9, others=(1, 1, 2, 2, 3))  # well upvoted for this thread, and recent
    assert set(voice.tags) == {"well upvoted", "recent"} and voice.level == "medium"


def test_any_red_flag_is_low_whatever_the_good_signs():
    voice = voice_for(body=USES_IT + " Use my code GLOW20 for 20% off!", score=9, others=(1, 1, 2))
    assert voice.level == "low"
    assert "salesy language" in voice.tags
    assert "well upvoted" in voice.tags  # the good signs are still recorded, for the breakdown


def test_every_tag_is_one_of_the_voice_tags_or_other():
    voice = voice_for(body="Use my code GLOW20. " + USES_IT, score=-3, author=account(created=years_before(RECENT, 0.01)))
    assert set(voice.tags) <= set(config.VOICE_TAGS) | {config.OTHER_TAG}
    assert len(voice.reasons) == len(voice.signs)


# --- Community standing ---

def test_an_old_account_with_karma_is_an_established_member():
    voice = voice_for(author=account(created=years_before(RECENT, config.ESTABLISHED_ACCOUNT_YEARS + 1),
                                     karma=config.ESTABLISHED_MIN_KARMA))
    assert "established member" in voice.tags
    assert voice.level == "medium"  # established alone: "recent" counts for nothing since 11 Oct 2026 (Noemi)


def test_an_old_account_with_no_sign_of_activity_is_not_established():
    voice = voice_for(author=account(created=years_before(RECENT, 10), karma=None))
    assert "established member" not in voice.tags


def test_a_brand_new_account_is_a_red_flag():
    voice = voice_for(author=account(created=years_before(RECENT, (config.NEW_ACCOUNT_DAYS - 5) / 365.25), karma=50))
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    assert "new account" in voice.tags


def test_account_age_is_measured_when_the_comment_was_written():
    # An account opened a week before an old comment was new then, even if it is years old today.
    voice = voice_for(created="2025-06-01T10:00:00Z", author=account(created="2025-05-25", karma=20000))
    assert "new account" in voice.tags


def test_a_genuine_expert_on_a_new_account_is_medium_and_still_counts():
    # Edge case from the brief. The rubric says any red flag is low; the evidence layer still carries what they know.
    comment, thread = make_case(
        body="Dermatologist here. I've prescribed and used the CeraVe SA Cleanser for 10 years.",
        author=account(created=years_before(RECENT, 0.02), flair="Dermatologist"),
    )
    voice = score_voice(comment, thread)
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    assert {"new account", "expert flair"} <= set(voice.tags)
    evidence = score_evidence(comment, "CeraVe SA Cleanser", "recommend")
    assert evidence.level == "long-term use"
    assert mention_weight(voice, evidence, "recommend") > 0


def test_a_high_karma_account_that_promotes_is_never_high():
    # Edge case from the brief: karma never buys back independence.
    voice = voice_for(body="Full disclosure: I'm the founder. " + USES_IT,
                      author=account(created=years_before(RECENT, 8), karma=250_000))
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    assert "promotes one brand" in voice.tags
    assert "established member" in voice.tags


def test_expert_flair_counts_but_says_it_is_unverified():
    # Edge case from the brief: anyone can write "dermatologist" in a flair, so it is one good sign, worded as a claim.
    voice = voice_for(author=account(flair="Dermatologist"))
    assert "expert flair" in voice.tags
    assert voice.level == "medium"  # expert flair alone: "recent" counts for nothing since 11 Oct 2026 (Noemi)
    reason = next(sign.reason for sign in voice.signs if sign.name == "expert flair")
    assert "Dermatologist" in reason and "not verified" in reason


def test_a_skin_type_flair_is_not_expert_flair():
    assert "expert flair" not in voice_for(author=account(flair="Dry/sensitive, 30s")).tags


def test_an_unverified_expert_flair_cannot_outweigh_salesy_language():
    voice = voice_for(body="DM me for a discount. " + USES_IT, author=account(flair="Dermatologist"))
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"


def test_a_deleted_account_has_no_standing_signs_but_is_still_scored():
    voice = voice_for(author=None, score=9, others=(1, 1, 2))
    # Well upvoted, and no red flag: a deleted account is not one. ("Recent" counts for nothing since 11 Oct 2026, so
    # one good sign is medium; it was high.)
    assert voice.level == "medium"
    assert not {"established member", "new account", "expert flair"} & set(voice.tags)
    assert any("deleted" in reason for reason in voice.reasons)


def test_low_karma_for_its_activity_needs_the_commenter_history():
    history = CommenterHistory(contributions=450)
    voice = voice_for(author=account(created=years_before(RECENT, 5), karma=209), history=history)
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    assert "low karma for its activity" in voice.tags
    # Without the history, a small karma alone proves nothing (a quiet reader, not a spammer).
    assert "low karma for its activity" not in voice_for(author=account(created=years_before(RECENT, 5), karma=209)).tags


def test_plenty_of_karma_per_contribution_is_a_well_regarded_account():
    history = CommenterHistory(contributions=100)
    karma = int(config.WELL_REGARDED_KARMA_PER_CONTRIBUTION * 100)
    assert "well-regarded account" in voice_for(author=account(karma=karma), history=history).tags


def test_without_the_history_karma_per_year_of_account_age_stands_in():
    years = 4
    karma = int(config.WELL_REGARDED_KARMA_PER_YEAR * years) + 1
    assert "well-regarded account" in voice_for(author=account(created=years_before(RECENT, years), karma=karma)).tags
    assert "well-regarded account" not in voice_for(author=account(created=years_before(RECENT, years), karma=karma // 10)).tags


def test_negative_karma_is_low_karma_even_without_the_history():
    assert "low karma for its activity" in voice_for(author=account(created=years_before(RECENT, 3), karma=-40)).tags


def test_the_profiles_contributions_show_low_karma_for_its_activity():
    # From Arctic Shift (engine/profiles.py): the writer's own count of comments and posts, no history needed.
    writer = account(created=years_before(RECENT, 5), karma=209) | {"contributions": 450}
    voice = voice_for(author=writer)
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    assert "low karma for its activity" in voice.tags
    assert "209 karma for 450 contributions" in voice.reasons


def test_the_profiles_contributions_show_a_well_regarded_account():
    karma = int(config.WELL_REGARDED_KARMA_PER_CONTRIBUTION * 100)
    assert "well-regarded account" in voice_for(author=account(karma=karma) | {"contributions": 100}).tags


def test_once_contributions_are_known_karma_per_year_no_longer_stands_in():
    # Plenty of karma a year, but only 3 karma per contribution: between the two lines, so neither sign.
    years = 1
    karma = int(config.WELL_REGARDED_KARMA_PER_YEAR * years) * 2
    contributions = int(karma / ((config.LOW_KARMA_PER_CONTRIBUTION + config.WELL_REGARDED_KARMA_PER_CONTRIBUTION) / 2))
    writer = account(created=years_before(RECENT, years), karma=karma)
    assert "well-regarded account" in voice_for(author=writer).tags  # unknown contributions: the fallback
    tags = voice_for(author=writer | {"contributions": contributions}).tags
    assert not {"well-regarded account", "low karma for its activity"} & set(tags)


def test_the_commenter_history_can_show_an_established_member():
    history = CommenterHistory(active_in_topic=True, usually_upvoted=True)
    voice = voice_for(author=account(created=years_before(RECENT, 5)), history=history)
    assert {"established member", "well-regarded account"} <= set(voice.tags)


# --- Independence ---

@pytest.mark.parametrize("pitch", [
    "Link in bio!", "DM me and I'll send you one.", "Use code SKIN15 at checkout.",
    "Here's my affiliate link: https://example.com/p/1", "https://www.amazon.com/dp/B000123?tag=skinfan-20",
])
def test_salesy_language_and_affiliate_links_are_red_flags(pitch):
    voice = voice_for(body=f"{USES_IT} {pitch}")
    assert "salesy language" in voice.tags
    # Changed 9 Oct 2026 (Noemi's voice rubric): paid promotion (a code, an affiliate link) is low on its own; other
    # sales talk is one red flag, so medium.
    paid = any(word in pitch.lower() for word in ("code", "affiliate", "tag="))
    assert voice.level == ("low" if paid else "medium")


def test_an_honest_user_with_a_plain_shop_link_is_not_salesy():
    # Edge case from the brief: a link to a shop, with no affiliate code in it, is just being helpful.
    voice = voice_for(body=f"{USES_IT} I got mine here: https://www.amazon.com/dp/B000123")
    assert "salesy language" not in voice.tags


def test_a_brand_rep_who_discloses_promotes_one_brand():
    voice = voice_for(body="I'm a brand ambassador for them, but honestly " + USES_IT)
    assert "promotes one brand" in voice.tags
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"


# --- Endorsement ---

def test_well_upvoted_is_relative_to_the_thread():
    # 6 points tops a quiet thread, but is nothing in a busy one.
    assert "well upvoted" in voice_for(score=6, others=(1, 1, 2, 2, 3)).tags
    assert "well upvoted" not in voice_for(score=6, others=(40, 85, 120, 2, 300)).tags


def test_the_upvote_badge_never_says_more_than_every_comment():
    # Found on the demo page, 10 Oct 2026: "665 points, more than 100% of this thread's comments". The share is rounded
    # down, and a comment above every other one says so.
    def badge(score, others):
        return next(s.reason for s in voice_for(score=score, others=others).signs if s.tag == "well upvoted")

    assert badge(9, (1, 1, 2, 2, 3)) == "9 points, the top comment in this thread"
    assert badge(9, (1,) * 299 + (12,)) == "9 points, more than 99% of this thread's comments"  # 99.7%, not 100%
    assert badge(6, (1, 1, 2, 2, 3, 3, 7)) == "6 points, more than 85% of this thread's comments"  # 85.7%, not 86%


def test_a_tiny_score_is_not_well_upvoted_even_at_the_top_of_a_tiny_thread():
    assert "well upvoted" not in voice_for(score=config.WELL_UPVOTED_MIN_SCORE - 1, others=(0, 1, 1, 1)).tags


def test_a_downvoted_comment_is_a_red_flag():
    voice = voice_for(score=-4)
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    # Changed on purpose 9 Oct 2026 (Noemi's decision 13): "downvoted" is now a voice tag of its own, not "other".
    assert "downvoted" in voice.tags and config.OTHER_TAG not in voice.tags
    assert any("downvoted" in reason for reason in voice.reasons)


def test_replies_that_agree_are_a_good_sign():
    # Well upvoted, and backed up by a reply: two good signs. (Was recent and backed up; "recent" counts for nothing
    # since 11 Oct 2026, Noemi's decision.)
    comment, thread = make_case(score=9, others=(1, 1, 2, 2, 3), replies=("This! Mine lasted 10 years too.",))
    agreement = ExtractedAgreement(comment_id="r0reply", quote="This!")
    voice = score_voice(comment, thread, agreements=[agreement])
    assert voice.level == "high"
    assert any("1 reply agrees" in reason for reason in voice.reasons)
    # An agreement with some other comment is not about this one.
    assert score_voice(comment, thread, agreements=[ExtractedAgreement(comment_id="o0other", quote="x")]).level == "medium"


def test_replies_that_agree_are_recorded_under_their_own_tag():
    # Noemi's decision 13 (9 Oct 2026): "replies agree" is a voice tag of its own, no longer "other".
    comment, thread = make_case(replies=("This! Mine lasted 10 years too.",))
    voice = score_voice(comment, thread, agreements=[ExtractedAgreement(comment_id="r0reply", quote="This!")])
    assert "replies agree" in voice.tags and config.OTHER_TAG not in voice.tags


def test_the_two_new_voice_tags_come_after_the_others():
    # Changed on purpose 11 Oct 2026 (Noemi's decision 3): "copied text", newer still, comes after them.
    assert config.VOICE_TAGS[-3:] == ("replies agree", "downvoted", "copied text")
    assert len(set(config.VOICE_TAGS)) == len(config.VOICE_TAGS)


# Every red flag the rules can raise, each next to good signs worth more than enough for high: the comment is
# well upvoted, written by an old account with plenty of karma (established, well regarded), and recent.
RED_FLAGS = {
    "new account": {"author": account(created=years_before(RECENT, 0.01), karma=900_000)},
    "low karma for its activity": {"author": account(created=years_before(RECENT, 8), karma=-50)},
    "salesy language": {"body": USES_IT + " Use my code GLOW20 for 20% off!"},
    "promotes one brand": {"body": "I'm the founder, full disclosure. " + USES_IT},
    "downvoted": {"score": -2},
    "copied text": {"body": COPIED, "others_body": COPIED},  # the thread's other writers posted the same words
}


@pytest.mark.parametrize("flag", sorted(RED_FLAGS))
def test_one_red_flag_stops_a_voice_being_high_whatever_the_good_signs(flag):
    # Changed 9 Oct 2026 (Noemi's voice rubric, replacing decision 13's "a red flag means low"): one red flag caps the
    # voice at medium whatever the good signs; paid promotion (the salesy case here is a discount code) is low.
    case = {"score": 9, "others": (1, 1, 2, 2), "author": account(created=years_before(RECENT, 8), karma=250_000)}
    case.update(RED_FLAGS[flag])
    voice = voice_for(**case)
    assert flag in voice.tags
    assert voice.level == ("low" if flag == "salesy language" else "medium")
    assert len(voice.good_signs) >= config.VOICE_HIGH_MIN_GOOD_SIGNS  # it would be high, but for the red flag


def test_without_its_red_flag_the_same_comment_is_high():
    voice = voice_for(score=9, others=(1, 1, 2, 2), author=account(created=years_before(RECENT, 8), karma=250_000))
    assert voice.level == "high" and voice.red_flags == ()


# --- Recency ---

def test_an_old_post_is_tagged_and_not_recent():
    voice = voice_for(created=years_before(COLLECTED + "T00:00:00Z", config.VOICE_RECENT_YEARS + 1))
    assert "old post" in voice.tags
    assert "recent" not in voice.tags


def test_an_old_skincare_post_can_be_at_most_the_capped_level():
    old = years_before(COLLECTED + "T00:00:00Z", config.VOICE_RECENT_YEARS + 2)
    rich = account(created="2010-01-01", karma=500_000, flair="Dermatologist")
    skincare = voice_for(created=old, author=rich, score=9, others=(1, 1, 2))
    kitchen = voice_for(created=old, author=rich, score=9, others=(1, 1, 2), category="kitchen")
    assert skincare.level == config.OLD_SKINCARE_POST_MAX_VOICE
    assert kitchen.level == "high"


def test_an_old_haircare_post_is_capped_like_skincare():
    # Haircare formulas change too (11 Oct 2026): an old comment about a shampoo may describe an older formula.
    old = years_before(COLLECTED + "T00:00:00Z", config.VOICE_RECENT_YEARS + 2)
    rich = account(created="2010-01-01", karma=500_000, flair="Dermatologist")
    haircare = voice_for(created=old, author=rich, score=9, others=(1, 1, 2), category="haircare")
    assert haircare.level == config.OLD_SKINCARE_POST_MAX_VOICE


def test_haircare_vocabulary_shows_an_enthusiast():
    body = "My low porosity hair hates protein, so I use a sulfate-free shampoo and clarify once a month for build-up."
    assert "enthusiast" in voice_for(body=body, category="haircare").tags


# --- The text of the comment ---

def test_no_sign_of_use_is_a_red_flag_only_when_switched_on(monkeypatch):
    # The guide lists "no sign they've used anything" as a red flag; Noemi's labels never applied it, and the evidence
    # layer already scores it, so it is a switch (VOICE_RED_FLAG_NO_USE) for her to decide.
    monkeypatch.setattr(config, "VOICE_RED_FLAG_NO_USE", True)
    voice = voice_for(body="Try the CeraVe SA Cleanser.")
    # Changed 9 Oct 2026 (Noemi's voice rubric): one red flag caps a voice at medium; two, or paid promotion, make it low.
    assert voice.level == "medium"
    assert any("no sign" in reason for reason in voice.reasons)
    monkeypatch.setattr(config, "VOICE_RED_FLAG_NO_USE", False)
    assert voice_for(body="Try the CeraVe SA Cleanser.").level == "medium"


def test_category_vocabulary_shows_an_enthusiast():
    body = "My gyuto in aogami steel takes a scary edge on a 1000 grit whetstone, and I've used it for years."
    assert "enthusiast" in voice_for(body=body, category="kitchen").tags
    assert "enthusiast" not in voice_for(category="kitchen").tags


def test_a_deleted_comment_is_low_with_nothing_to_go_on():
    comment, thread = make_case()
    gone = comment.model_copy(update={"status": "deleted", "body": "[deleted]", "author": None})
    assert score_voice(gone, thread).level == "low"


# --- Tuning: raising one weight moves things the expected way (the brief's weight-tuning test) ---

def test_raising_one_sign_weight_lifts_a_voice_with_that_sign(monkeypatch):
    assert voice_for().level == "medium"  # only "recent"
    monkeypatch.setitem(config.VOICE_SIGN_WEIGHTS, "recent", config.VOICE_HIGH_MIN_GOOD_SIGNS)
    assert voice_for().level == "high"


# --- Evidence: proof of use ---

def evidence_for(body: str, product: str = "Lodge skillet", stance: str = "recommend", others=(), created=RECENT) -> EvidenceScore:
    comment = Comment.model_validate(make_comment("c1aaaa", body=body, created_at=created))
    return score_evidence(comment, product, stance, other_products=others)


@pytest.mark.parametrize("body", [
    "I've had my Lodge skillet for 2 years and use it daily.",
    "Lodge skillet, owned it since 2019.",
    "We've cooked on a Lodge skillet for decades.",
    "My Lodge skillet is still going strong.",
    "Bought a Lodge skillet 12 months ago, no regrets.",
    "My Lodge skillet held up through everything.",
])
def test_long_term_use(body):
    evidence = evidence_for(body)
    assert evidence.level == "long-term use"
    assert "long-term use" in evidence.tags


def test_the_badge_says_how_long():
    assert "2 years of use" in evidence_for("I've had my Lodge skillet for 2 years.").reasons
    assert any("since 2019" in reason for reason in evidence_for("Lodge skillet, owned it since 2019.").reasons)


@pytest.mark.parametrize("body", [
    "Just bought a Lodge skillet, first impressions are good.",
    "I've been using the Lodge skillet for a few weeks.",
    "Had the Lodge skillet 6 months now.",  # under a year is not long-term
    "I use a Lodge skillet.",
    "I love my Lodge skillet.",
])
def test_short_term_use(body):
    evidence = evidence_for(body)
    assert evidence.level == "short-term use"
    assert "short-term use" in evidence.tags


def test_plain_use_with_nothing_concrete_is_vague():
    assert "vague" in evidence_for("I use a Lodge skillet.").tags
    assert "vague" not in evidence_for("I use a 12 inch Lodge skillet.").tags


@pytest.mark.parametrize("body", [
    "I've heard the Lodge skillet is great.",
    "Never tried the Lodge skillet myself.",
    "I haven't used a Lodge skillet, but it looks solid.",
    "Get the Lodge skillet.",
    "Lodge skillet",
])
def test_no_first_hand_use(body):
    assert evidence_for(body).level == "no first-hand use"


def test_someone_elses_experience_is_secondhand():
    evidence = evidence_for("My sister swears by her Lodge skillet.")
    assert evidence.level == "no first-hand use"
    assert "secondhand" in evidence.tags


def test_an_age_is_not_a_duration_of_use():
    assert evidence_for("I'm 35 years old and I like the Lodge skillet.").level == "short-term use"


def test_a_time_no_one_could_use_something_for_is_not_a_duration_of_use():
    # 11 Oct 2026, from the thin-types builder's findings: a teapot note got the badge "400 years of use" from a
    # tradition's age. A person's own use is at most USE_MAX_YEARS.
    evidence = evidence_for("This Lodge skillet style has a 400 year history and I've used mine for 2 years.")
    assert "400 years of use" not in " ".join(evidence.reasons)
    assert evidence_for("Lodge skillet: the design is 150 years old and it works.").level != "long-term use"
    assert evidence_for("I've cooked with my Lodge skillet for 40 years.").level == "long-term use"


def test_since_a_year_counts_from_when_the_comment_was_written():
    # "since 2025" in a comment from early 2026 is months, not years.
    assert evidence_for("Had my Lodge skillet since 2025.", created="2026-02-01T10:00:00Z").level == "short-term use"


def test_each_product_gets_its_own_sentences():
    body = "I've had my Lodge skillet for 10 years. Never tried Staub, but people rave about it."
    assert evidence_for(body, "Lodge skillet", others=("Staub",)).level == "long-term use"
    staub = evidence_for(body, "Staub", stance="neutral", others=("Lodge skillet",))
    assert staub.level == "no first-hand use"


def test_a_sentence_after_the_name_still_talks_about_it():
    body = "Lodge skillet. Mine has lasted 15 years and counting."
    assert evidence_for(body).level == "long-term use"


def test_a_reply_about_the_product_above_reads_the_whole_comment():
    # "had this one 13 years": the product is named in the comment above, not in this one.
    assert evidence_for("Had this one 13 years, still perfect.").level == "long-term use"


def test_a_question_about_it_is_tagged():
    evidence = evidence_for("Is the Lodge skillet any good?", stance="neutral")
    assert evidence.level == "no first-hand use"
    assert "asks about it" in evidence.tags


# --- Evidence: two readers must see the use (13 Oct 2026) ---
# A review of the answers found picks backed by writers who never said they used the product: the rules had read
# a "my" in a phrase of opinion, "for me" or a "mine" that meant the writer's other machine as use. The AI, reading the
# whole comment (extraction instructions v6), had said "no first-hand use" each time, so its reading now has the last
# word when it says so, except over a plain verdict on the product (the guide counts "it's amazing" as use).

@pytest.mark.parametrize("body", [
    "The Acme Glide kettle is the one to buy, in my book.",  # "my" before a word that isn't a thing owned
    "For me the Acme Glide kettle is the one to get.",  # an opinion, not use
    "You could also look at the Acme Glide kettle. Mine broke when we moved somewhere with hard water.",  # another
])
def test_owner_words_the_ai_reads_as_no_use_are_no_use(body):
    rules = evidence_for(body, "Acme Glide kettle")
    assert rules.level == "short-term use"  # what the words alone say
    evidence = with_ai_evidence(rules, "no first-hand use", ["vague"])
    assert evidence.level == "no first-hand use"
    assert not {"short-term use", "long-term use"} & set(evidence.tags)
    medium = VoiceScore("medium", ())
    assert mention_weight(medium, evidence, "recommend") < mention_weight(medium, rules, "recommend")


def test_a_time_that_is_another_products_gives_way_too_and_its_badge_goes():
    rules = evidence_for("You could also look at the Acme Glide kettle, though it is pricey. Mine broke after a year "
                         "of hard water.", "Acme Glide kettle")
    assert rules.level == "long-term use"
    evidence = with_ai_evidence(rules, "no first-hand use", ["mentions flaws"])
    assert evidence.level == "no first-hand use"
    assert "a year of use" not in evidence.badges + evidence.reasons
    assert "mentions flaws" in evidence.tags and "mentions flaws" in evidence.badges  # honesty is still honesty


def test_a_verdict_alone_stays_use_as_the_guide_says():
    # The labelling guide: used without saying for how long ("it's amazing") is short-term use.
    rules = evidence_for("The Acme Glide kettle is fantastic.", "Acme Glide kettle")
    assert with_ai_evidence(rules, "no first-hand use", ["vague"]) == rules


def test_a_verdict_the_ai_reads_as_someone_elses_experience_is_no_use():
    rules = evidence_for("The Acme Glide kettle is fantastic.", "Acme Glide kettle")
    assert with_ai_evidence(rules, "no first-hand use", ["secondhand"]).level == "no first-hand use"


@pytest.mark.parametrize("ai_level", ["short-term use", "long-term use", None])
def test_the_ais_reading_never_adds_use_and_without_one_the_rules_decide(ai_level):
    for body in ("Get the Acme Glide kettle.", "I've had my Acme Glide kettle for 3 years."):
        rules = evidence_for(body, "Acme Glide kettle")
        assert with_ai_evidence(rules, ai_level, []) == rules


# --- Evidence: honesty ---

def test_mentions_flaws():
    evidence = evidence_for("I love my Lodge skillet, but it's really heavy and the handle gets hot.")
    assert "mentions flaws" in evidence.tags


def test_compares_alternatives_counts_the_other_products_named():
    evidence = evidence_for("I've used a Lodge skillet, a Victoria and a Staub.", others=("Victoria skillet", "Staub", "Lodge"))
    assert "compares alternatives" in evidence.tags
    assert "compares 2 alternatives" in evidence.reasons  # "Lodge" is this product again, not an alternative


def test_specific_details():
    for body in ("I use the 12 inch Lodge skillet at 450°F.", "Lodge skillet was $25 and I've used it a while.",
                 "My Lodge skillet cracked down the middle."):
        assert "specific details" in evidence_for(body).tags, body


def test_a_cheaper_alternative_is_tagged():
    assert "cheaper alternative" in evidence_for("The Lodge skillet is a cheaper alternative and I use it.").tags


def test_evidence_tags_are_all_evidence_tags():
    evidence = evidence_for("I love my Lodge skillet, but it's heavy. 12 inch, $25, had it 3 years.", others=("Staub",))
    assert set(evidence.tags) <= set(config.EVIDENCE_TAGS)


# --- The mention's weight: voice x evidence x stance ---

def scores(voice_level: str, evidence_level: str, evidence_tags: tuple[str, ...] = ()) -> tuple[VoiceScore, EvidenceScore]:
    return VoiceScore(level=voice_level, signs=()), EvidenceScore(level=evidence_level, tags=evidence_tags, reasons=())


def test_the_weight_is_voice_times_evidence_times_stance():
    voice, evidence = scores("high", "long-term use")
    expected = config.VOICE_VALUE["high"] * config.EVIDENCE_VALUE["long-term use"]
    assert mention_weight(voice, evidence, "recommend") == pytest.approx(expected)
    assert mention_weight(voice, evidence, "warn") == pytest.approx(-expected)
    assert mention_weight(voice, evidence, "neutral") == 0


def test_better_voice_and_evidence_weigh_more():
    weights = [mention_weight(*scores(v, e), "recommend") for v, e in (
        ("high", "long-term use"), ("medium", "long-term use"), ("medium", "short-term use"), ("low", "no first-hand use"),
    )]
    assert weights == sorted(weights, reverse=True)
    assert weights[-1] > 0  # even the weakest mention counts a little


def test_honesty_adds_a_little_but_never_beats_the_next_evidence_level():
    plain = mention_weight(*scores("high", "short-term use"), "recommend")
    honest = mention_weight(*scores("high", "short-term use", ("mentions flaws", "compares alternatives", "specific details")), "recommend")
    long_term = mention_weight(*scores("high", "long-term use"), "recommend")
    assert plain < honest < long_term


def test_raising_the_honesty_bonus_raises_honest_mentions(monkeypatch):
    voice, evidence = scores("medium", "short-term use", ("mentions flaws",))
    before = mention_weight(voice, evidence, "recommend")
    monkeypatch.setattr(config, "EVIDENCE_HONESTY_BONUS", config.EVIDENCE_HONESTY_BONUS + 0.1)
    assert mention_weight(voice, evidence, "recommend") > before


# --- Phrases that look like a sign but aren't ---

def test_a_frequency_is_not_a_time_of_use():
    assert evidence_for("Apply the Lodge skillet oil twice a day.").level == "no first-hand use"


def test_i_have_heard_is_hearsay_not_use():
    assert evidence_for("I have heard the Lodge skillet is great.").level == "no first-hand use"


def test_sticking_with_one_product_is_not_untried():
    assert evidence_for("Had my Lodge skillet 10 years and never used anything else.").level == "long-term use"


# Found reading b05, 10 Oct 2026: a quote from a writer who hadn't tried the Prequel Gleanser yet was shown as a
# credible recommendation. Two gaps: "about to try" wasn't read as untried, and "cleanser" (a word of its own) was read
# as a one-letter slip of "Gleanser", so another cleanser's sentence (the writer's good results with another one) lent it use.
@pytest.mark.parametrize("body", [
    # Each also says they have it, which alone would count as use: not having tried it yet wins.
    "I can't review it yet, but I have the Lodge skillet and am about to try it.",
    "I just got the Lodge skillet and I'm going to try it tonight.",
    "Got my Lodge skillet yesterday, gonna try it this weekend.",
    "I have yet to try the Lodge skillet.",
    "My Lodge skillet arrived, excited to try it!",
    "I bought the Lodge skillet, can't wait to try it.",
    "I can't review the Lodge skillet yet, I only got it today.",
])
def test_about_to_try_is_not_use(body):
    assert evidence_for(body).level == "no first-hand use"


@pytest.mark.parametrize("body", [
    "I've used the Lodge skillet for 3 years and have yet to get a single scratch.",
    "Had my Lodge skillet 5 years; I'm yet to buy another pan.",
])
def test_yet_to_without_trying_is_not_untried(body):
    # "Yet to" means untried only before "try" or "test": "yet to get a breakout" is a writer who has used it.
    assert evidence_for(body).level == "long-term use"


def test_a_common_word_one_letter_from_a_name_does_not_name_it():
    body = "The Prequel Gleanser is meant to be gentle, I hear. I have good results with my Acme cleanser."
    evidence = evidence_for(body, product="Prequel's Gleanser", others=("Acme cleanser",))
    assert evidence.level == "no first-hand use"
    # A real slip of the name still names it: "Gleaser" for "Gleanser".
    assert evidence_for("I have used the Prequel Gleaser every day for a year.",
                        product="Prequel's Gleanser").level == "long-term use"


@pytest.mark.parametrize("body", [
    "I've used my Lodge skillet a lot, no issues at all.",
    "My Lodge skillet is low maintenance and doesn't rust.",
    "My Lodge skillet is hard to beat.",
])
def test_a_denied_or_positive_flaw_word_is_not_a_flaw(body):
    assert "mentions flaws" not in evidence_for(body).tags


def test_saying_it_is_not_sponsored_is_not_salesy():
    assert "salesy language" not in voice_for(body=USES_IT + " Not sponsored, no affiliate links.").tags


# --- Found on the gold set (9 Oct 2026): general patterns, each written as made-up cases ---

@pytest.mark.parametrize("body", ["The Lodge skillet is amazing!", "Lodge skillet is very nice, and so satisfying."])
def test_a_verdict_on_the_product_itself_is_use(body):
    # The guide: "it's amazing" is use with no time given, so "X is amazing" is too.
    assert evidence_for(body).level == "short-term use"


def test_an_effect_on_the_writer_is_first_hand():
    body = "Paula's Choice BHA. My skin looks glowy every morning, and it never irritates me."
    assert evidence_for(body, "Paula's Choice BHA").level == "short-term use"


def test_a_brand_alone_doesnt_claim_a_sentence_about_its_more_specific_product():
    body = "The Ordinary has great acids. I like the Ordinary weekly peeling solution."
    toner = evidence_for(body, "The Ordinary glycolic toner", others=("The Ordinary weekly peeling solution",))
    peel = evidence_for(body, "The Ordinary weekly peeling solution", others=("The Ordinary glycolic toner",))
    assert toner.level == "no first-hand use"
    assert peel.level == "short-term use"


def test_someone_elses_first_time_is_not_a_fresh_start():
    assert evidence_for("If it's his first time with good pans, get a Lodge skillet.").level == "no first-hand use"
    assert evidence_for("First time using my Lodge skillet today.").level == "short-term use"


def test_a_link_on_its_own_line_belongs_to_the_sentence_before():
    body = "My Miyabi Santoku is a workhorse. For filleting I bought this one:\n\nhttps://example.com/opinel-fillet-knife"
    assert evidence_for(body, "Opinel fillet knife", others=("Miyabi Santoku",)).level == "short-term use"


def test_a_plain_list_of_products_is_not_a_comparison():
    # The guide: "compares alternatives" names what they used before or instead, not just several products in a row.
    listed = evidence_for("Recs: Lodge skillet, Victoria skillet, Staub.", others=("Victoria skillet", "Staub"))
    assert "compares alternatives" not in listed.tags
    for body in ("I switched from Staub to a Lodge skillet.", "My Lodge skillet beats the Staub.",
                 "I prefer the Lodge skillet over Staub."):
        assert "compares alternatives" in evidence_for(body, others=("Staub",)).tags, body


def test_a_size_in_the_products_own_name_is_not_a_detail_the_writer_adds():
    named = evidence_for("Get the Lodge skillet 12 inch.", product="Lodge skillet 12 inch")
    assert "specific details" not in named.tags
    assert "vague" in named.tags
    assert "specific details" in evidence_for("Get the Lodge skillet 12 inch, it holds 450°F.", product="Lodge skillet 12 inch").tags


# --- Badges: "why this voice counts", for the answer (module 7's ScoredMention.badges) ---

def test_badges_say_why_a_voice_counts_and_nothing_against_it():
    comment, thread = make_case(
        body="I've had my Lodge skillet for 3 years, but it's heavy.", author=account(flair="Professional Chef"),
        score=9, others=(1, 1, 2), category="kitchen",
    )
    voice = score_voice(comment, thread)
    evidence = score_evidence(comment, "Lodge skillet", "recommend")
    shown = badges(voice, evidence)
    assert '3 years of use' in shown and "mentions flaws" in shown
    assert any("Professional Chef" in badge for badge in shown)
    assert any("points" in badge for badge in shown)  # well upvoted
    assert not any(badge.startswith("written") for badge in shown)  # every comment is recent: not a reason to show


def test_weak_evidence_and_red_flags_give_no_badges():
    comment, thread = make_case(body="Use my code SAVE10. Get the Lodge skillet.", author=None, category="kitchen")
    assert badges(score_voice(comment, thread), score_evidence(comment, "Lodge skillet", "recommend")) == ()


# --- A claim about how long things last is not the writer's own use (9 Oct 2026, first end-to-end run) ---

def test_how_long_a_kind_can_last_is_not_a_time_of_use():
    # A claim that some materials can last over a century gave the badge "100 years of use".
    body = "Carbon steel, cast iron and copper pans can all last 100+ years if you look after them."
    evidence = evidence_for(body, "carbon steel pan")
    assert evidence.level != "long-term use"
    assert not any("years of use" in b for b in evidence.badges)


def test_how_long_the_writers_own_one_lasted_still_counts():
    assert evidence_for("My carbon steel pan has lasted 10 years.", "carbon steel pan").level == "long-term use"
    assert evidence_for("Our Zojirushi kettle is 8 years old and still going.", "Zojirushi kettle").level == "long-term use"


@pytest.mark.parametrize("body", [
    "You could pick up a Lodge skillet for twenty quid and keep it for 40 years.",
    "Buy the Lodge skillet once and you'll have it for 30 years.",
    # b09, 10 Oct 2026 (night): a writer telling another that they had put up with a poor grinder for three years got
    # the badge "three years of use" for that grinder.
    "Honestly the Lodge skillet is poor, you've put up with it for FOUR years!",
    "You have used that Lodge skillet for 6 years, time for a better one.",
])
def test_how_long_the_reader_could_keep_it_is_not_a_time_of_use(body):
    # Found reading b08, 10 Oct 2026 (night): a writer saying anyone could buy a Lodge cheaply and keep it for decades
    # had the badge "30 years of use" in the blind-test view.
    evidence = evidence_for(body, "Lodge skillet")
    assert not any("of use" in b for b in evidence.badges)


@pytest.mark.parametrize("body", [
    "Had the Lodge skillet a couple of months. If I manage a year from it I'll be content.",
    "Just bought the Lodge skillet, hopefully it lasts 10 years.",
    "Bought the Lodge skillet last week, hoping to get 20 years from it.",
])
def test_a_hoped_for_time_is_not_a_time_of_use(body):
    # Found reading b10, 11 Oct 2026: a writer two months into a pan, content "if I manage a year from it", had the badge
    # "a year of use" and counted as long-term use.
    evidence = evidence_for(body, "Lodge skillet")
    assert not any(("year" in b or "years" in b) and "of use" in b for b in evidence.badges)
    assert evidence.level != "long-term use"


def test_a_time_of_use_near_an_if_still_counts():
    evidence = evidence_for("If you're wondering, I've had my Lodge skillet 10 years.", "Lodge skillet")
    assert "10 years of use" in evidence.badges


def test_the_writers_own_time_after_a_word_to_the_reader_still_counts():
    evidence = evidence_for("If you can, get the Lodge skillet; I've had mine for 6 years.", "Lodge skillet")
    assert "6 years of use" in evidence.badges
    evidence = evidence_for("You can't go wrong with the Lodge skillet, mine is 12 years old.", "Lodge skillet")
    assert "12 years of use" in evidence.badges
    evidence = evidence_for("Thank you, I had the Lodge skillet for 7 years too.", "Lodge skillet")
    assert "7 years of use" in evidence.badges


# --- Review fixes, 9 Oct 2026 ---

@pytest.mark.parametrize("body", [
    "Get the Zojirushi kettle, it comes with a 5 year warranty.",
    "The Zojirushi kettle has a 2-year limited warranty.",
    "Zojirushi kettle: 10 years guarantee on the element.",
])
def test_a_warranty_is_not_a_time_of_use(body):
    # How long the maker promises to fix it says nothing about how long the writer has used it.
    evidence = evidence_for(body, "Zojirushi kettle")
    assert evidence.level != "long-term use"
    assert not any("of use" in b for b in evidence.badges)


def test_a_time_of_use_mentioning_the_warranty_afterwards_still_counts():
    evidence = evidence_for("Had my Zojirushi kettle 6 years, warranty long gone, still perfect.", "Zojirushi kettle")
    assert evidence.level == "long-term use"
    assert "6 years of use" in evidence.badges


@pytest.mark.parametrize("body, product", [
    ("As a 30 year old with oily skin, the CeraVe SA Cleanser is fine.", "CeraVe SA Cleanser"),
    ("I'm a 30 year old with oily skin and the CeraVe SA Cleanser is fine.", "CeraVe SA Cleanser"),
    ("My 6 year old son loves the Zojirushi kettle.", "Zojirushi kettle"),
    ("Our 3-year-old daughter uses the CeraVe SA Cleanser.", "CeraVe SA Cleanser"),
    ("40 year old guy here, the CeraVe SA Cleanser works for me.", "CeraVe SA Cleanser"),
])
def test_a_persons_age_is_not_a_time_of_use(body, product):
    evidence = evidence_for(body, product)
    assert evidence.level != "long-term use"
    assert not any("of use" in b for b in evidence.badges)


def test_the_age_of_the_writers_own_product_is_still_a_time_of_use():
    # "My 20 year old Lodge skillet": the object's age, and it's theirs, so it is how long they've had it.
    evidence = evidence_for("My 20 year old Lodge skillet makes the best eggs.")
    assert evidence.level == "long-term use"
    assert "20 years of use" in evidence.badges


@pytest.mark.parametrize("reply_writer", ["same_writer", "Same_Writer"])
def test_a_reply_by_the_same_writer_is_not_agreement(reply_writer):
    comment, thread = make_case(author={"name": "same_writer"}, replies=("This! Agreed.",))
    reply = thread.comments[-1].model_copy(update={"author": thread.comments[-1].author.model_copy(update={"name": reply_writer})})
    thread = thread.model_copy(update={"comments": thread.comments[:-1] + [reply]})
    voice = score_voice(comment, thread, agreements=[ExtractedAgreement(comment_id=reply.id, quote="This!")])
    assert voice.level == "medium"  # only "recent": agreeing with oneself lifts nothing
    assert "replies agree" not in voice.tags and config.OTHER_TAG not in voice.tags


def test_a_reply_from_a_deleted_account_still_agrees():
    # Only a reply known to be by the same writer is ignored; one from a deleted account can't be told apart.
    # Well upvoted too, so the agreement is the second good sign ("recent" counts for nothing since 11 Oct 2026).
    comment, thread = make_case(author={"name": "same_writer"}, score=9, others=(1, 1, 2, 2, 3), replies=("This! Agreed.",))
    reply = thread.comments[-1].model_copy(update={"author": None})
    thread = thread.model_copy(update={"comments": thread.comments[:-1] + [reply]})
    voice = score_voice(comment, thread, agreements=[ExtractedAgreement(comment_id=reply.id, quote="This!")])
    assert voice.level == "high"


# --- Red flags counted (Noemi, 9 Oct 2026): one caps a voice at medium, two make it low; paid promotion is two ---

def test_one_red_flag_caps_a_voice_at_medium():
    # A new account with two good signs: not high, but not low either: a genuine expert can be new.
    voice = voice_for(body=USES_IT, score=9, others=(1, 1, 2), author=account(created=years_before(RECENT, 0.01), flair="Dermatologist"))
    assert "new account" in voice.tags and voice.level == "medium"


def test_two_red_flags_make_a_voice_low():
    voice = voice_for(body=USES_IT + " DM me for more tips.", author=account(created=years_before(RECENT, 0.01)))
    assert {"new account", "salesy language"} <= set(voice.tags) and voice.level == "low"


def test_sales_talk_alone_caps_at_medium_but_paid_promotion_alone_is_low():
    assert voice_for(body=USES_IT + " DM me if you want the link.").level == "medium"
    assert voice_for(body=USES_IT + " Use my code GLOW20 for 20% off!").level == "low"
    assert voice_for(body=USES_IT + " https://amzn.to/x?tag=mine-20").level == "low"


# --- Copied text (Noemi's decision 3, 11 Oct 2026): another writer's comment, word for word, is a red flag ---
# Found in the library: two accounts posted the same promotional recommendation in one thread, and each counted as an
# independent voice. Both copies get the flag: the order they were posted can't show who copied.

COPIED_REASON = "the same words as another writer's comment in this thread"
# More made-up text, to cut shared phrases of any length from.
LONGER = ("I keep a small jar of the Fernleaf balm by the sink and use a little every night after washing, then a thin "
          "layer of sunscreen in the morning, and my cheeks have stopped flaking since the cold weather started.")


def by(name: str, comment_id: str, body: str = COPIED, **overrides) -> dict:
    """A comment by `name`, an old account with plenty of karma: established, well regarded and recent, so high unless
    a red flag says otherwise."""
    author = account(created=years_before(RECENT, 8), karma=250_000, name=name)
    return make_comment(comment_id, body=body, author=author, created_at=RECENT, **overrides)


def thread_of(*comments: dict) -> Thread:
    return Thread.model_validate(make_thread(created_at=RECENT, collected_at=COLLECTED, comments=list(comments)))


def test_two_writers_with_the_same_words_are_both_capped_at_medium():
    assert len(COPIED.split()) == 25 >= config.COPIED_TEXT_MIN_WORDS
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb"))
    for comment in thread.comments:
        voice = score_voice(comment, thread)
        assert "copied text" in voice.tags and voice.level == "medium"
        assert len(voice.good_signs) >= config.VOICE_HIGH_MIN_GOOD_SIGNS  # it would be high, but for the copy
        assert COPIED_REASON in voice.reasons  # in words, for the evaluation
        assert COPIED_REASON not in voice.badges  # users never see red flags


def test_one_writer_alone_with_those_words_is_still_high():
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb", body=USES_IT))
    assert [score_voice(c, thread).level for c in thread.comments] == ["high", "high"]


def test_a_copy_with_other_punctuation_capitals_or_a_link_is_still_a_copy():
    retyped = ("The **Fernleaf Barrier Balm** rescued my winter skin, and nothing else I tried came close! So grab it "
               "before the price goes up next month: https://example.com/fernleaf-balm")
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb", body=retyped))
    assert copied_comment_ids(thread) == {"c1aaaa", "c2bbbb"}


def test_a_reply_repeating_the_comment_it_answers_is_not_copied_text():
    # Replies often repeat the comment they answer, to agree with it or to argue with it.
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb", body="This, exactly: " + COPIED,
                                                      parent_id="c1aaaa"))
    for comment in thread.comments:
        voice = score_voice(comment, thread)
        assert "copied text" not in voice.tags and voice.level == "high"


def test_the_same_writer_posting_twice_is_not_copied_text():
    thread = thread_of(by("writer_one", "c1aaaa"), by("Writer_One", "c2bbbb"))  # a name in other capitals is the same
    assert copied_comment_ids(thread) == frozenset()
    assert [score_voice(c, thread).level for c in thread.comments] == ["high", "high"]


def test_a_short_shared_phrase_is_not_copied_text():
    words = LONGER.split()
    assert len(words) > config.COPIED_TEXT_MIN_WORDS

    def two_writers_sharing(n: int) -> Thread:
        shared = " ".join(words[:n])
        return thread_of(by("writer_one", "c1aaaa", body=f"{shared} for me"),
                         by("writer_two", "c2bbbb", body=f"{shared} too"))

    short = two_writers_sharing(config.COPIED_TEXT_MIN_WORDS - 1)
    assert copied_comment_ids(short) == frozenset()
    assert [score_voice(c, short).level for c in short.comments] == ["high", "high"]
    assert copied_comment_ids(two_writers_sharing(config.COPIED_TEXT_MIN_WORDS)) == {"c1aaaa", "c2bbbb"}


def test_copied_text_and_another_red_flag_make_a_voice_low():
    newcomer = account(created=years_before(RECENT, 0.01), name="writer_two")
    thread = thread_of(by("writer_one", "c1aaaa"), make_comment("c2bbbb", body=COPIED, author=newcomer, created_at=RECENT))
    voice = score_voice(thread.comments[1], thread)
    assert {"copied text", "new account"} <= set(voice.tags) and voice.level == "low"
    assert score_voice(thread.comments[0], thread).level == "medium"  # one red flag: capped, not low


def test_a_deleted_or_removed_comment_is_neither_flagged_nor_a_copy():
    # An archive may still hold the text of a comment removed on Reddit: it never counts.
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb", status="removed"))
    assert copied_comment_ids(thread) == frozenset()
    assert score_voice(thread.comments[0], thread).level == "high"
    assert "copied text" not in score_voice(thread.comments[1], thread).tags


def test_two_deleted_accounts_cannot_be_told_apart_so_they_are_not_flagged():
    # The benefit of the doubt, as for a writer posting twice. A deleted account and a named one are two accounts.
    gone = [make_comment(f"c{i}gone", body=COPIED, author=None, created_at=RECENT) for i in (1, 2)]
    assert copied_comment_ids(thread_of(*gone)) == frozenset()
    assert copied_comment_ids(thread_of(gone[0], by("writer_two", "c2bbbb"))) == {"c1gone", "c2bbbb"}


def test_words_quoted_from_another_comment_are_not_the_writers_own():
    # Lines starting with ">" quote someone else (_own_words), here a comment that isn't the one being answered.
    quoting = by("writer_three", "c3cccc", body=f"> {COPIED}\n\nI tried it after reading that and it stung, sadly.",
                 parent_id="c2bbbb")
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb", body="Any other ideas?"), quoting)
    assert copied_comment_ids(thread) == frozenset()


def test_the_copied_comments_are_worked_out_once_and_passed_in():
    # A thread can have hundreds of comments: callers scoring many of them work this out once per thread.
    thread = thread_of(by("writer_one", "c1aaaa"), by("writer_two", "c2bbbb"), by("writer_three", "c3cccc", body=USES_IT))
    copied = copied_comment_ids(thread)
    assert copied == {"c1aaaa", "c2bbbb"}
    for comment in thread.comments:
        assert score_voice(comment, thread, copied=copied) == score_voice(comment, thread)
    assert "copied text" not in score_voice(thread.comments[0], thread, copied=frozenset()).tags  # what it's given


def test_copies_count_once_the_first_posted_stays():
    # Noemi's decision of 11 Oct 2026: copies count once. Of comments that copy one another, the first posted counts;
    # the later ones are repeats, which the pipeline leaves out (their red flag stays on the one that counts).
    comments = [make_comment("c1aaaa", body=COPIED, created_at="2025-03-02T10:00:00Z", author=account(name="ann")),
                make_comment("c2bbbb", body=COPIED, created_at="2025-01-01T10:00:00Z", author=account(name="bo")),
                make_comment("c3cccc", body=COPIED, created_at="2025-05-01T10:00:00Z", author=account(name="cy")),
                make_comment("c4dddd", body="Something else entirely, about another cream.", author=account(name="di"))]
    thread = Thread.model_validate(make_thread(comments=comments))
    assert repeated_copies(thread) == {"c1aaaa", "c3cccc"}  # c2bbbb was posted first
    assert copied_comment_ids(thread) == {"c1aaaa", "c2bbbb", "c3cccc"}


def test_haircare_and_appliance_words_dont_pick_out_a_product():
    # 11 Oct 2026 (haircare, and the open model's kitchen types): "shampoo", "dandruff" or "air fryer" in a sentence name
    # no product in particular, so they can't tie a sentence to one product's name.
    from engine.credibility import _name_words

    assert _name_words("Head & Shoulders Classic Clean Anti-Dandruff Shampoo") == {"head", "shoulders"}
    assert _name_words("Olaplex No. 4 Bond Maintenance Shampoo") == {"olaplex", "maintenance"}
    assert _name_words("Ninja Air Fryer Max") == {"ninja", "max"}
    assert _name_words("Zojirushi Neuro Fuzzy Rice Cooker") == {"zojirushi", "neuro", "fuzzy"}
    assert _name_words("Cantu Leave-In Conditioning Repair Cream") == {"cantu"}


# --- What a comment's words show, worked out once (latency, 12 Oct 2026) ---

def test_a_comments_own_signs_are_worked_out_once(monkeypatch):
    from engine import credibility

    calls = []
    real = credibility._first_phrase
    monkeypatch.setattr(credibility, "_first_phrase", lambda text, phrases: calls.append(1) or real(text, phrases))
    body = "Use my code SAVE10 for this cleanser, I've had it two years."
    first = voice_for(body=body)
    asked = len(calls)
    assert asked and voice_for(body=body) == first
    assert len(calls) == asked  # the second time, nothing was worked out again
    assert voice_for(body="I've had this cleanser two years.") != first  # other words: worked out for themselves


def test_a_mentions_evidence_is_worked_out_once(monkeypatch):
    from engine import credibility

    calls = []
    real = credibility._proof_of_use
    # 17 Oct 2026 (ws-ranking, item 3): _proof_of_use also takes the clauses where the writer's own use and times are
    # read, so the stand-in passes on whatever it is given; what this test checks (worked out once) is unchanged.
    monkeypatch.setattr(credibility, "_proof_of_use", lambda *args: calls.append(1) or real(*args))
    first = evidence_for("I've had my Lodge skillet for 2 years and use it daily.")
    asked = len(calls)
    assert evidence_for("I've had my Lodge skillet for 2 years and use it daily.") == first
    assert len(calls) == asked
    assert evidence_for("I've had my Lodge skillet for 2 years and use it daily.", stance="warn") is not None
    assert evidence_for("Had my Lodge skillet a week.").level != first.level


def test_copies_are_looked_for_once_per_thread_as_it_is(monkeypatch):
    from engine import credibility
    from engine.credibility import copy_groups

    calls = []
    real = credibility._copy_groups
    monkeypatch.setattr(credibility, "_copy_groups", lambda thread: calls.append(thread.id) or real(thread))
    text = ("My Acme kettle has lasted nine years of daily use and still boils fast, so I would buy the same one again "
            "without thinking twice about it.")
    thread = Thread.model_validate(make_thread(comments=[make_comment("c1aaaa", body=text),
                                                         make_comment("c2bbbb", body=text)]))
    assert copy_groups(thread) == copy_groups(thread) == [frozenset({"c1aaaa", "c2bbbb"})]
    assert calls == ["1fake01"]
    changed = thread.model_copy(update={"comments": [thread.comments[0]]})
    assert copy_groups(changed) == []  # the thread now holds other comments: looked at afresh


# --- Which of a product's name words a sentence holds, found by looking them up (latency, 13 Oct 2026) ---

import random  # noqa: E402

from engine import credibility  # noqa: E402
from engine.text import one_edit_apart  # noqa: E402


def found_one_by_one(words: list[str], name_words: set[str]) -> frozenset[str]:
    """The name words found among `words` as module 5 first worked it out, every word against every name word: the
    reference the quicker one must always equal."""
    def same(word: str, name_word: str) -> bool:
        if word == name_word or word in (name_word + "s", name_word.removesuffix("s")):
            return True
        return len(name_word) >= 5 and word not in credibility.GENERIC_NAME_WORDS and one_edit_apart(word, name_word)

    return frozenset(name_word for name_word in name_words if any(same(word, name_word) for word in words))


def test_name_words_found_by_lookup_are_those_found_one_by_one():
    rng = random.Random(13)
    stems = ["lodge", "lodges", "lodg", "lodgee", "cerave", "ceraves", "cerav", "ceravee", "kettle", "kettles", "kettel",
             "stagg", "staggs", "stag", "fellow", "fellows", "felow", "cleanser", "gleanser", "cleansers", "pan", "pans",
             "s", "ss", "bha", "bhas", "ordinary", "ordinarys", "ordinry", "creuset", "creseut", "creusets", "a", "it"]
    for _ in range(3000):
        words = [rng.choice(stems) for _ in range(rng.randint(0, 12))]
        name_words = {rng.choice(stems) for _ in range(rng.randint(0, 4))}
        assert credibility._found_name_words(words, name_words) == found_one_by_one(words, name_words), (
            words, name_words)


# --- Each sentence's name words worked out once per sentence and name (latency, 14 Oct 2026) ---

def test_a_sentences_name_words_are_looked_up_once_for_every_product_of_its_comment(monkeypatch):
    # Evidence scoring asks which name words each sentence of a comment holds, for each product the comment names (its
    # own and the others'), and every answer reading the comment asks again. A made-up comment naming three pans.
    from engine.match_products import normalize_name

    looked_up = []
    lookup = credibility._found_name_words
    monkeypatch.setattr(credibility, "_found_name_words",
                        lambda words, name_words: looked_up.append(tuple(words)) or lookup(words, name_words))
    text = credibility._own_words("Had my Lodge for ten years. The Staub is nicer. Never tried a Le Creuset.")
    products = ["Lodge", "Staub", "Le Creuset"]
    contexts = [credibility._product_context(text, p, [o for o in products if o != p]) for p in products]
    assert contexts == [["had my lodge for ten years."], ["the staub is nicer."], ["never tried a le creuset."]]
    assert len(looked_up) == 3 * 3  # each sentence once for each product's name words
    assert [credibility._product_context(text, p, [o for o in products if o != p]) for p in products] == contexts
    assert len(looked_up) == 9  # the next answer finds them all
    assert set(looked_up) == {tuple(normalize_name(s)) for s in credibility._sentences(text)}


def test_a_sentences_name_words_found_once_are_those_found_one_by_one():
    rng = random.Random(14)
    stems = ["lodge", "lodges", "lodg", "cerave", "cerav", "kettle", "kettel", "stagg", "stag", "fellow", "felow",
             "cleanser", "gleanser", "pan", "pans", "bha", "ordinary", "ordinry", "creuset", "creseut", "a", "it",
             "Lodge's", "CeraVe", "KETTLES", "café", "the", "&amp;"]
    for _ in range(2000):
        sentence = " ".join(rng.choice(stems) for _ in range(rng.randint(0, 10)))
        name = " ".join(rng.choice(stems) for _ in range(rng.randint(1, 3)))
        name_words = credibility._name_words(name)
        from engine.match_products import normalize_name

        assert credibility._found_in_sentence(sentence, name_words) == found_one_by_one(
            normalize_name(sentence), name_words), (sentence, name)
        assert credibility._name_words(name) is name_words  # worked out once


# --- Copies looked for only among comments that could share a run of words (latency, 14 Oct 2026) ---

def copy_groups_run_by_run(thread: Thread) -> set[frozenset[str]]:
    """_copy_groups as first written: every run of COPIED_TEXT_MIN_WORDS words of every comment listed. The reference."""
    from itertools import combinations

    size = config.COPIED_TEXT_MIN_WORDS
    readable = {c.id: c for c in thread.comments if c.status == "ok"}
    found_in: dict[tuple[str, ...], list[str]] = {}
    for comment in readable.values():
        words = credibility._WORD.findall(credibility._LINK.sub(" ", credibility._own_words(comment.body)))
        for run in {tuple(words[start:start + size]) for start in range(len(words) - size + 1)}:
            found_in.setdefault(run, []).append(comment.id)
    pairs = {(a, b) for ids in found_in.values() for a, b in combinations(ids, 2)
             if credibility._two_writers_copies(readable[a], readable[b])}
    groups: list[set[str]] = []
    for a, b in pairs:
        joining = [g for g in groups if a in g or b in g]
        merged = {a, b}.union(*joining)
        groups = [g for g in groups if g not in joining] + [merged]
    return {frozenset(g) for g in groups}


def test_only_comments_holding_another_comments_run_of_words_are_read_run_by_run():
    # A run of COPIED_TEXT_MIN_WORDS words two comments share holds, in each, a run of half as many starting at a
    # multiple of that half: a comment holding none of another's such runs can't share one with it.
    half = config.COPIED_TEXT_MIN_WORDS // 2
    words = [f"w{i}" for i in range(3 * half)]
    words_of = {"a": words, "b": ["x"] + words[3:3 + 2 * half], "c": [f"z{i}" for i in range(3 * half)],
                "d": words[:half - 1] + ["y"] + words[half:2 * half - 1]}
    assert credibility._could_share_a_run(words_of) == {"a", "b"}


def test_copies_found_among_the_comments_that_could_share_a_run_are_those_found_run_by_run():
    rng = random.Random(14)
    vocabulary = [f"word{i}" for i in range(30)] + ["the", "a", "and", "it's", "kettle", "pan"]
    for n in range(300):
        passages = [" ".join(rng.choice(vocabulary) for _ in range(rng.randint(15, 45))) for _ in range(3)]
        comments = []
        for i in range(rng.randint(2, 8)):
            passage = rng.choice(passages).split()
            start = rng.randint(0, 10)
            body = " ".join(rng.choice(vocabulary) for _ in range(rng.randint(0, 8))) + " " + " ".join(
                passage[start:start + rng.randint(10, 40)])
            author = rng.choice([None, "writer_one", "writer_two", "Writer_One", "writer_three"])
            comments.append(make_comment(
                f"c{i}x{n}", body=body.strip() or "ok", created_at=RECENT,
                author=None if author is None else account(created=years_before(RECENT, 8), karma=1000, name=author),
                parent_id=rng.choice([None, None, f"c{max(0, i - 1)}x{n}"]), status=rng.choice(["ok"] * 5 + ["removed"])))
        thread = thread_of(*comments)
        assert set(credibility._copy_groups(thread)) == copy_groups_run_by_run(thread), n
