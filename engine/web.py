"""Module 8, the interface: a search page and a small JSON API, served from this machine only, or since 11 Oct 2026 from
Noemi's Hugging Face Space (public mode).

Someone types a need ("electric kettle that lasts 10+ years") into the page; the page asks the API; the API runs
modules 1 to 7 (engine.pipeline) and sends the answer back as JSON; the page draws it as cards. Nothing here
decides anything: every word of an answer comes from engine/answer.py, and every quote has passed its
word-for-word check there. Before an answer leaves the server it is checked once more (unverified_claims): if
any quote fails, the whole answer is refused (HTTP 500) and nothing from it is shown.

Local only (the default): the server listens on 127.0.0.1, so only this computer can reach it, and it answers only
requests addressed to 127.0.0.1 or localhost (a page on another website can't reach it through a trick called DNS
rebinding). It uses Python's standard library only. The final website (Next.js, with a FastAPI service) is a
later decision; the JSON below is the contract it will use.

Public mode (`--public`, for the Hugging Face Space; Noemi's decision of 11 Oct 2026, deploy/huggingface/DEPLOY.md):
- the server listens on every network interface (0.0.0.0), since the Space's proxy reaches it from outside its
  container, and answers only requests addressed to a host named in CREDIBLE_RECS_ALLOWED_HOSTS (comma-separated,
  such as "noemi-credible-recs.hf.space"). Without that list it refuses to start.
- each visitor may ask for RATE_LIMIT_ANSWERS answers and send RATE_LIMIT_FEEDBACK pieces of feedback in any
  RATE_LIMIT_WINDOW_SECONDS (engine/config.py); more gets 429 and a polite "please wait". A visitor is told apart by
  the last public address in X-Forwarded-For, the one the Space's proxy adds (client_address), held in memory only:
  never stored, never logged. It is a courtesy against casual floods, not a wall.
- it keeps no access log (no addresses, no requests), its pages may be shown inside the Space's own page on
  huggingface.co (a frame), and its error messages speak to visitors rather than to whoever runs the server.
- it is guarded against a rush of visitors (3 Nov 2026, before the Show HN; values in engine/config.py, "A busy site").
  Fresh answers are worked out one at a time, and Firebase Hosting in front of the live site cuts any request at 60 s, so
  a crowd would queue behind the lock, see a generic error, and leave the server working for answers nobody waits for.
  Instead: (1) an answer that isn't remembered and would have to queue is refused at once, 503 "busy" with a Retry-After
  header, when BUSY_MAX_WAITING visitors already wait for their turn, or when its turn doesn't come within
  BUSY_MAX_QUEUE_SECONDS; a remembered answer is never refused, and warming (warm_up, warm_more), which takes the same
  turns, is never refused and still gives way to a waiting visitor; (2) no answer waits for Reddit past
  ANSWER_DEADLINE_SECONDS after the request came in, queue time included: a live check that couldn't be made in time
  counts as not made now. For the comments only "Also worth a look" and the summaries quote, that is the road already
  there for Reddit's allowance (13 Oct 2026): what stands on them is left out and the answer isn't remembered. For the
  comments the picks need there is no honest way to go on (the quote would be shown unchecked, or the picks would change
  without a word), so the visitor is told "busy" and the checks made are kept for their next try. Every quote still needs
  a passing check from the last 48 hours. What the deadline couldn't cut was the engine's own work and a read already
  begun: since 1 Dec 2026 (F1, a visitor's answer of 121.9 s) a read must be back by the deadline too, and (3) a visitor
  is replied to by ANSWER_DEADLINE_SECONDS + ANSWER_REPLY_SLACK_SECONDS whatever the engine does: with the answer, or
  202 "checking" while it goes on being worked out for their next try (the page asks again by itself). An answer whose
  picks couldn't all be checked by the deadline is "checking" too, no longer "busy": its picks' checks go on, up to
  ANSWER_FINISH_SECONDS, while no other visitor waits for a turn; one that ended without them is 503 "checking", asked
  again after BUSY_RETRY_AFTER_SECONDS. A visitor asking for an answer already being worked out (a follower) is held for
  it ANSWER_FOLLOW_SECONDS at most, in one of the queue's BUSY_MAX_WAITING places (never the last: FX1b), then told "checking" (at once, to ask
  again in BUSY_RETRY_AFTER_SECONDS, when every place is taken: FX1, 1 Dec 2026), so followers never hold every one of
  Cloud Run's places.
Local mode is exactly as before: none of this applies to it (one visitor, nothing in front of it to cut a request).

Visit counts (11 Oct 2026, either mode): when CREDIBLE_RECS_GOATCOUNTER holds Noemi's GoatCounter site code (letters,
digits and hyphens only), both pages load GoatCounter's standard script, which sets no cookies, and the search page
counts a few events by fixed names (listed in the page). Unset, nothing is loaded and nothing is counted.

Caching (3 Nov 2026, the launch-load fix; DECISIONS.md): the live site is Firebase Hosting's CDN in front of one Cloud
Run server, and by default nothing is kept anywhere: every response says "Cache-Control: no-store". So every visit to the
home page woke and used the server that also works out answers. Now, in public mode only, the search page (GET /) and the
How page (GET /how) answered 200 say "Cache-Control: public, max-age=60, s-maxage=600" (PAGE_CACHE_CONTROL,
cache_control): the CDN keeps a copy for ten minutes and a browser for one, and most visits never reach this server.
That is safe because both pages are the same bytes for every visitor: nothing in them comes from the request (not a
cookie, an address, a country, a language, a query string or an Origin; the site sets no cookies), and they change only
when a new version is deployed (the templates, the example requests, the makers' image hosts and the evaluation results
the How page shows are all baked into the image; deploy.sh releases Firebase Hosting again after each deploy, which
Firebase's documentation says clears the CDN, though not in so many words for a Cloud Run service's responses, so a
page may be up to 11 minutes old after a deploy; DEPLOY.md). Everything else keeps no-store: /api/*, /test (a visit id of its own), /ready, every error
and every other path (a 404 is never kept, nor a page that fails), and local mode entirely. The server answers only GET
and POST; a HEAD gets Python's own 501, never the pages' public header. A response large enough to be sent gzipped says
"Vary: Accept-Encoding" whether or not this browser took it, so a cache keeps the two copies apart.

Routes:
    GET  /                       the search page (engine/templates/search.html); kept by the CDN in public mode (above)
    GET  /how                    the how-we-score page (engine/how_page.py): how an answer is made and scored, in plain
                                 words, and the latest evaluation results, read from eval/metrics.json each time it is
                                 opened (10 Oct 2026; the file is in the image, so it changes only with a deploy); and
                                 what is collected about visitors (11 Oct 2026); kept by the CDN in public mode (above)
    POST /api/answer             the answer to one request, as JSON; the request in the JSON body, {"request": "..."}
                                 (Noemi's decision 5 of 16 Oct 2026: it was GET /api/answer?q=<request>, and Google
                                 Cloud Run's request log keeps every address it is asked, with the visitor's IP address
                                 and browser, for 30 days; it never keeps a body), and, since 24 Oct 2026, optionally
                                 the visitor's region, {"request": "...", "region": "us"} (see below). GET /api/answer
                                 says how to ask (405). On the public site, 503 busy when it has no room for a fresh
                                 answer just now (see "guarded", above, and the errors below)
    POST /api/feedback           "Was this useful?" or "First time here?" (engine/feedback.py; 11 Oct 2026)
    GET  /test                   the pairwise test (Noemi, 20 Oct 2026; engine/pair_test.py, engine/templates/test.html):
                                 a short blind test for friends, standalone (it never names the site or links to the
                                 rest of it, and nothing else links to it). A new deck of 6 comparisons for each visit
                                 (ours against ChatGPT's or Vetted's answer), made from data/library/blind_test_cards.json;
                                 503 with a plain "closed" page while that file is missing or breaks a rule (the test
                                 closed on 3 Nov 2026, Noemi's yes: the file was moved out of data/library). The
                                 page is told each comparison's two cards and the visit's id, never which tool is the
                                 rival or which side is ours (25 Oct 2026; engine/pair_test.py)
    POST /api/test-response      one answer of that test (engine/feedback.py parse_pair), kept as the kind "blind_pair"
                                 through the same store, with the rival and the side the server works out from the visit's
                                 id; taken like feedback (JSON only, FEEDBACK_MAX_BODY_BYTES, only from this site's own
                                 page) with its own rate limit (RATE_LIMIT_PAIRS); 503 test_closed without cards, 400 for
                                 a question the visit wasn't asked
    anything else                404; a known route asked the wrong way, 405

The JSON for /api/answer (200):
    {
      "region": "us" | "elsewhere",     only when the body asked for a region other than the UK (24 Oct 2026); the UK's
                                        answer has no such field and is exactly as it was
      "query": {"status": "ok" | "clarify" | "out_of_scope",  module 1's outcome
                "category": "skincare" | "kitchen" | "haircare" | "general" | null,
                "product_type": "electric kettle" | null,
                "question": "..." | null,     the one clarifying question, when status is "clarify"
                "message": "..." | null,      the polite no, when status is "out_of_scope"
                "ingredients": [...],         the active ingredients every product shown contains (13 Oct 2026)
                "ingredient_led": bool,       true when the request names ingredients and no product type
                "forms": [...],               the forms an ingredient-led request names ("salicylic acid wash":
                                              ["cleanser"]); [] for any other request (Noemi, 13 Oct 2026)
                "department": "tech" | null,  the general category's department (config.GENERAL_DEPARTMENTS, 14 Oct
                                              2026), which the page shows above the answer; null for the others
                "suggestions": [...]},        for a question, up to 3 kinds the request may mean, for the "did you
                                              mean" buttons (30 Nov 2026), written as the site writes them ("IPL
                                              device", config.PRODUCT_TYPE_SHOWN); only when
                                              config.DID_YOU_MEAN_BUTTONS is on (off until Noemi's yes on their
                                              wording), and only when there are some
      "answer": null when status isn't "ok", else engine.answer.answer_to_dict(...):
                {"category", "product_type",
                 "picks": [{"rank", "product_key", "name", "reason", "support",
                            "quotes": [{"text", "comment_id", "url", "badges": [...]}],   2 or 3, all verified
                                       (and "writer_line": "High-credibility voice. ...", who is speaking, on a pick's
                                       quotes and downsides; null elsewhere: the pick lines, 5 Dec 2026)
                            "description": {"text", "source", "checked_on", "source_note", "note"},   what it is, the
                                       first line of the card (5 Dec 2026, engine/pick_lines.py), or null
                            "why": {"text", "versus"},         why it is ahead of the next pick ("versus" its
                                                               product_key, null on the last), or null
                            "any_model_note": "Any current ...",   under a range that names no model, or null
                            "downsides": [same shape as quotes], "disagreement": "..." | null,
                            "score", "breakdown": {every number behind the score (engine.rank.ScoreBreakdown)},
                            "price": {"text",                  "£120 at <shop>, checked 9 Oct 2026" or
                                                               "Price not checked yet"; for a brand line, its
                                                               from price: "From £25 at <shop>, checked 14 Oct
                                                               2026"
                                      "amount", "currency", "shop", "checked_on",   null when not known
                                      "url",                   the shop's own page, https only, or null
                                      "budget_status",         "within" | "unknown" | "other currency" |
                                                               "out of date", or null without a budget
                                      "budget_note",           the same in words, or null ("From £25, within
                                                               your budget (up to £100)." for a line)
                                      "from_price"},           true when the amount is a brand line's from price
                                                               (Noemi's night decision 1, 14 Oct 2026): the
                                                               cheapest UK price of its products of the type,
                                                               researched in data/brand_lines.json; else false
                            "availability": {"text",           "Sold at <shop>, checked 9 Oct 2026",
                                                               "Sold second-hand only: <shop>, checked
                                                               10 Oct 2026" (10 Oct 2026), or
                                                               "Availability not checked yet" (9 Oct 2026)
                                             "available",      true, or null when not checked
                                             "second_hand",    true when no longer made and sold second-hand
                                                               only (Noemi, 10 Oct 2026), else false
                                             "shop", "checked_on",   null when not checked
                                             "url"},           the shop's own page, https only; null when not
                                                               checked or when the price line links to it
                            "care": [{"tip": "Descale every 6 months.",   "How to take care of it" (9 Oct 2026,
                                      "quote": {same shape}}],            renamed 11 Oct): the pick's own tips, 0 to 2,
                                                               each quote verified
                            "cautions": ["Note: ..."],         product facts that suit the request less well
                                                               (9 Oct 2026); [] when there are none
                            "model": "Victorinox Fibrox...",   a brand pick's most recommended model (10 Oct
                                                               2026); null for other picks
                            "model_price": "£41.50 at ...",    that model's checked price line, or null
                            "line": "Victorinox chef knife line",   a brand-line pick titled by the model its credible
                            "line_note": "The model named most in ...",  writers clearly name most (26 Oct 2026, the
                                                               names builder): "name" is then that model, "line" the
                                                               line's name and "line_note" the plain words saying how
                                                               many credible voices are about the model and how many
                                                               about the line in general (the "voices" and the reason
                                                               are the line's); both null otherwise, and "model" is
                                                               null for such a pick
                            "current_model": {"text",          (26 Oct 2026) the current model of a fast-moving tech
                                              "model",         product whose reviewed model a newer one has replaced,
                                              "link_text",     read on the maker's page (or a big UK shop's) on the day
                                              "url", "shop",   it says: "Current model: Kindle Paperwhite (12th
                                              "checked",       generation, 2024)", "Amazon page", "checked 26 Oct
                                              "checked_on"},   2026"; null otherwise ("worth_a_look" items have it too);
                                                               data/current_models.json, the url https only, never
                                                               Reddit's, never from a comment
                            "downsides_share": "1 of 15 ...",  how many credible voices warned against it (12 Oct
                                                               2026), or null when no downside is shown
                            "summary": {"text": "...",         "In short:" (Noemi's decision 4, 13 Oct 2026): one
                                        "sources": [quotes]}   sentence in our words, never a quote, shown only when
                                                               every check passes (engine/summaries.py); "sources"
                                                               are the verified quotes of the comments it sums up
                                                               (not shown; checked word for word and live like every
                                                               quote); null when the pick has none
                            "voices": {"recommend": n,         the credible voices behind it, as numbers for the page's
                                       "high": n, "medium": n, credibility meter (13 Oct 2026): its credible
                                       "warn": n,              recommendations, of them the high and medium voices, the
                                       "threads": n,           writers who warned (as the share line counts them) and
                                       "twice": n}             the threads with a credible recommendation; "twice" only
                                                               with Noemi's upvote rule on (14 Oct 2026; off), when
                                                               some of those writers counted twice toward the picks bar
                                                               for their upvotes (the reason says which)
                            "prescription": "Prescription-only in the UK: ask a doctor or pharmacist." | null,
                                                               on a product whose checked facts say it is sold in the UK
                                                               only on a prescription (Noemi's decision 5, 14 Oct 2026);
                                                               "worth_a_look" and "skip" items have it too
                            "range": {"text",                  a brand line's link to its maker's page for its products
                                      "url",                   of the type, or an official UK stockist's (Noemi's night
                                      "checked",               decision 1, 14 Oct 2026): "Browse Victorinox chef
                                      "checked_on"}            knives", the entry's range page exactly as
                                                               data/brand_lines.json writes it (https only, one of its
                                                               sources, never Reddit's, never from a comment), and
                                                               "checked 14 Oct 2026" / "2026-10-14", the day its sources
                                                               were read; null for any other pick, and for a line whose
                                                               entry has no range page
                            "link": {"text", "url", "shop",    its own page, its maker's or a big UK shop's (Noemi's
                                     "checked", "checked_on"}  decision 3 of 15 Oct 2026, late afternoon): "See it at
                                                               Apple", the page data/product_pages.json records (https,
                                                               never Reddit's, never a search), "checked 15 Oct 2026";
                                                               null when not researched, or when its price or
                                                               availability line, or its range link, already links
                            "image": {"url", "alt", "page"}    a small image from its maker's own page (her decision
                                                               2): the image's address, its text (the product's name)
                                                               and the maker's page it links to; null without one. The
                                                               page loads it lazily, with no referrer
                            "best_for": {"text", "basis",      a "best for" label (Noemi's decision 3 of 26 Oct 2026;
                                         "kind"}               engine/best_for.py): "Most praised for sensitive skin",
                                                               the numbers it rests on ("4 of its 6 credible voices
                                                               write about sensitive skin; the other picks have 1 and
                                                               0."), and its kind ("topic", "long-term use" or "price");
                                                               null for a pick whose evidence does not clearly support
                                                               one, which most are
                           }],
                 "look_for": [{"kind", "advice", "quote": {same shape}}],
                 "skip": [{"product_key", "name", "reason", "quotes": [...], "prescription", "cautions"}],
                                  "cautions": its product notes ("Note: ..."), as a pick's, and no other caution
                                  (Noemi's decision 1 of 6 Nov 2026); [] when it has none
                 "care_note": [{"tip", "quote"}],   care tips about the kind of product, shown once at the end
                                                    (Noemi, 11 Oct 2026); [] when there are none
                 "worth_a_look": [{"product_key", "name", "reason", "quotes", "downsides", "downsides_share",
                                   "disagreement", "score", "breakdown", "price", "availability", "cautions",
                                   "summary", "voices", "range", "prescription", "meets_bar", "link", "image",
                                   "hair_product"}],
                                  "Also worth a look" (Noemi's decision 2, 13 Oct 2026): up to 3 products, shown apart
                                  after the picks and never among them: first those that meet the picks bar but rank
                                  below the top 3, best first ("meets_bar": true, her decision 4 of 15 Oct 2026; the
                                  page tags them with the wording's "meets_bar"), then those with 2 credible
                                  recommendations across at least 2 threads, best first ("meets_bar": false); a hair
                                  product in a face-makeup answer, never a pick ("hair_product": true, Noemi's decision
                                  2 of 6 Nov 2026), is tagged with the wording's "hair_product" instead; the same
                                  shapes as a pick's fields, with 1 or 2 quotes, and downsides only when credible voices
                                  warn against it; [] when there are none
                 "worth_note": "2 credible voices each: ...",   the words under its heading, or null without items
                 "message": the honest "not enough evidence" message, or null when there are 3 picks,
                 "needs_more_threads", "quotes_dropped",
                 "title": "Top picks: ...",    the answer's title, as shown (13 Oct 2026)
                 "ingredient": "salicylic acid" | null,   the active ingredients asked for, as shown (13 Oct 2026),
                 "ingredient_note": "..." | null,         and the note under the title saying every product has them;
                 each pick, "worth_a_look" item and "skip" item also has "form": "pads" | null, its form in an
                 ingredient-led answer},
      "threads_used": ["thread id", ...],          most relevant first
      "left_out": {"other_type": n,                products of another type, left out,
                   "other_type_names": [...],      and up to LEFT_OUT_NAMES_SHOWN of their names (12 Oct 2026);
                   "loose": n,                     brand or line names that fit several products, left out (a name of
                                                   filler words only, such as "the one", names nothing: since 12 Oct
                                                   2026 it isn't counted),
                   "loose_names": [...],           and up to LEFT_OUT_NAMES_SHOWN of them, most mentioned first;
                   "ranked_as_lines": n,           the brand or line names ranked as the brand's whole line instead
                                                   ("Lodge cast iron skillet line"; 12 Oct 2026). Every count here is
                                                   of names (products), never of mentions or threads,
                   "over_budget": n,               products whose known price is over the request's budget
                   "unavailable": n,               products the price list says are no longer sold (9 Oct 2026),
                   "unavailable_names": [...],     and up to LEFT_OUT_NAMES_SHOWN of them (15 Oct 2026: a pick must be
                                                   on sale in the UK now; a discontinued model is left out and named),
                   "not_suited": n,                products whose checked facts clash with the request (9 Oct 2026),
                   "no_ingredient": n,             products without evidence they contain the active ingredients
                                                   asked for, or whose maker's actives don't (13 Oct 2026),
                   "by_form": n,                   products with them left out of an ingredient-led answer for their
                                                   form: rinse-off, not known to be leave-on, or not the form asked
                                                   for (Noemi's decision 1, 13 Oct 2026),
                   "rinse_off": n},                and how many of those are rinse-off
      "timing": {"total_s": s, "reddit_s": s,      diagnostic, never shown (13 Oct 2026): how long the answer took to
                 "checks": n,                      work out, how long it waited on live checks, how many it made,
                 "put_off": n},                    and the comments put off rather than wait (what they back is left out)
      "reading": {"threads": n,                    how much the answer read (Noemi, 12 Oct 2026): the threads used
                                                   (the most relevant to the request),
                  "threads_saved": n,              the extracted threads saved about the product,
                  "comments": n,                   the comments the AI read in the threads used,
                  "read_more": bool}               and whether the first threads gave too few picks, so more were read
                                                   (13 Oct 2026, for the page's reading strip)
      "on_demand": {"state": "reading" | "waiting" | "late",   only on the live site with on-demand reading
                    "product_type": "teapot",                  (engine/on_demand.py, 14 Oct 2026), for a request about a
                    "about": "teapots",                        product the library has too few threads about, now queued
                    "read_before": bool,                       for reading: whether it is being read, waits for the free
                    "check_back_minutes": n | null,            allowance, or is late; its type and plural; whether some
                    "message": "We haven't read Reddit ..."}   threads were read before; when to check back (reading
                                                               only); and the sentence the page shows. Such an answer
                                                               isn't remembered. Absent for every other answer.
    }

POST /api/answer takes one JSON object (Content-Type: application/json, at most ANSWER_MAX_BODY_BYTES), {"request":
"<the request as typed>"}; other names in it are ignored, and without "request" the request is empty. Since 24 Oct 2026
(Noemi: "the tool should work for visitors anywhere, not just the UK") it may also say where the visitor is, {"region":
"uk" | "us" | "elsewhere"} (any capitals; "uk" when left out or null; anything else is refused, 400 bad_region). A region
changes the words of each pick's "price" and "availability" lines and nothing else: the same products in the same order
(no country preference in ranking, her decision (c) of 19 Oct 2026), the same fields, and the UK's lines exactly as they
were. In the US a UK price reads "£120 in the UK, at <shop>, ..." and a product the price list shows is sold in the US
(a US shop or a USD price) says "Sold in the US at <shop>, ..."; "Not sold in the UK" is shown to nobody outside it;
elsewhere the lines are neutral ("Sold in the UK at ...", "Sold in the US at ..." where known). The page keeps the visitor's
choice in their browser only and sends it with the request, nowhere else. Each region's answer is remembered on its own.
Any caller may ask
(eval/live_latency.py does), but a page on another website can't make a browser send it: JSON can't be posted across
sites without the browser first asking this server for leave, which it never gives.

POST /api/feedback takes one JSON object (Content-Type: application/json, at most FEEDBACK_MAX_BODY_BYTES) in one of
the two shapes engine/feedback.py describes, and answers {"saved": true}. It is taken only from this site's own page:
the Origin header the browser adds (or, when it sends none, its Referer) must name this server's host.

POST /api/reading (E10 read-while-you-wait, 1 Dec 2026; handle_reading) takes the body an answer takes, {"request":
"<the request as typed>"}, from this site's own page only (as feedback), within a rate limit of its own
(RATE_LIMIT_READING). While a visitor waits for an answer being read on demand, the page asks it every
QUICK_READ_POLL_SECONDS how the reading goes (engine.on_demand.SiteReader.follow): the answer's "on_demand" fields, with
a quick first read's "stage" ("starting", "in_line", "searching", "reading", "checking", "loading", "ready", or "none"),
and the threads chosen and read so far; {"state": "unknown"} for a request this server didn't queue; 503 unreachable
(with a Retry-After header) when the queue can't be read just now; 404 not_reading without on-demand reading. At
"ready" the page asks for the answer again, through the same loop as any answer (since the merge of F1, 1 Dec 2026):
the answer's own job reads the library again with the new threads and works it out, replying "checking" while the
first answer of the kind after that takes longer than its reply time.

An error is {"error": "<plain words>", "code": "<one word for programs>"}:
    400 empty_request, request_too_long (over WEB_MAX_REQUEST_CHARS characters); bad_length, bad_json, bad_feedback,
        bad_body (an answer's body that isn't {"request": "<text>"}), bad_region (a "region" that isn't uk, us or
        elsewhere; 24 Oct 2026)
    403 wrong_host        a request not addressed to this server
        cross_site        feedback, or a reading followed, not sent from this site's own page
    404 not_found, not_reading (POST /api/reading on a site without on-demand reading)
    405 method_not_allowed (with an Allow header)
    411 length_required, 413 too_large, 415 not_json   (feedback, and since 16 Oct 2026 answers)
    429 too_many_requests (public mode only, with a Retry-After header in seconds)
    500 quote_not_verified (the answer is refused), engine_failed (details in the server's window, never sent)
    202 checking          POST /api/answer, public mode only (1 Dec 2026): the answer isn't ready by its reply time
                          (ANSWER_DEADLINE_SECONDS + ANSWER_REPLY_SLACK_SECONDS after the request came in) and goes on
                          being worked out; asked again (Retry-After, CHECKING_RETRY_SECONDS), it is there when ready, or
                          the same request waits for it (ANSWER_FOLLOW_SECONDS at most, in one of the queue's places;
                          503 "checking" at once when they are all taken). Not an error, though it has the same shape
    503 checking          POST /api/answer, public mode only (1 Dec 2026): the answer ended without its picks' quotes all
                          checked (another visitor waited for the turn, or Reddit's allowance was spent); the checks made
                          are kept. Or (FX1, 1 Dec 2026) it is being worked out for someone else and every place in the
                          queue is taken. Asked again after its Retry-After (BUSY_RETRY_AFTER_SECONDS), which the page does
    503 busy              POST /api/answer, public mode only (3 Nov 2026): the site has no room for this answer just now,
                          because the queue for fresh answers is full or the visitor's turn didn't come in time (until 1 Dec
                          2026 also when the answer's picks couldn't be checked before its deadline: now "checking"). Always
                          with a Retry-After header, in seconds
                          (BUSY_RETRY_AFTER_SECONDS); never for a remembered answer. No answer is kept, but the live checks
                          already made are, so the next try finds them
        feedback_unavailable (the feedback couldn't be kept just now), test_closed (the pairwise test has no cards),
        unreachable (POST /api/reading: how the reading goes can't be read just now; with a Retry-After header)
The words are for whoever calls the API; the page picks its own words by code (PROPOSED, at the top of the page).

Answers take about 2 seconds, so each one is remembered (for each region on its own, since 24 Oct 2026): asking again is
instant. Since 12 Oct 2026 for
ANSWER_KEEP_HOURS at most, and since 17 Oct 2026 never past the moment its oldest shown quote's check turns 48 hours old
(_keep_seconds: a quote is shown only with a passing check from the last 48 hours, and checks made ahead of time can be
up to 48 hours old when the answer is worked out). A library refresh needs a restart to show.

Getting ready (latency, 12 Oct 2026): as it starts, the server reads the library, the price and facts lists, loads
the open model, and works out (and throws away) one answer per product type without live checks, so what answers keep
between requests is ready (warm_up). Since 24 Oct 2026 (Noemi: fast first answers) the search page's examples and the 62
demo requests she may show at interviews (engine/data/demo_requests.json) are warmed first, within the answers' memory. All in the background: the page is there at once, and the first visitor doesn't
wait for any of it. On the live site (CREDIBLE_RECS_LIVE_CACHE_BUCKET set) it first reads the checks of the last 48
hours from the bucket's one bundle into its folder, and the daily plan of what to read ahead. Since 14 Oct 2026 (the
free-tier redesign; engine/read_ahead.py) the site reads ahead itself, a few comments each time Cloud Scheduler's
keep-warm ping asks /ready (Cloud Run gives a server its processor only while it answers a request), and writes what
it read to the bundle at most once an hour (read_ahead_on_ping).

On-demand reading (Noemi's plan of 14 Oct 2026, part 3; engine/on_demand.py): on the live site, with its own bucket and
job (CREDIBLE_RECS_ON_DEMAND_BUCKET, CREDIBLE_RECS_ON_DEMAND_JOB), a request whose product the library has too few
threads about is queued and the reading job started; the answer says so ("on_demand" above) and isn't remembered. The
threads it reads are taken into the library folder first of all as the server gets ready, then at the keep-warm ping
(every ping while a request it queued waits, at most hourly otherwise; reload_on_demand_if_due), and answers use them
like any other, every quote shown checked live. This server writes the queue (only over the version it read), never
the threads. Since 1 Dec 2026 (F2, library-in-place) threads coming in or going out are applied to the library the
server keeps in memory, and to what it worked out of it, in place (engine.library_cache), and only the remembered
answers the change can alter are forgotten (_forget_answers_after_a_change); before, every answer was forgotten and the
next one read the whole library and made module 4's name index again (about two minutes on the live site).

Command line:
    python -m engine.web [--port N] [--library DIR]    serves the page at http://127.0.0.1:8765/ (Ctrl+C stops it)
    python -m engine.web --public --port 7860           the public site (deploy/huggingface/start.sh runs it)
Feedback goes to data/feedback/feedback.jsonl, or to Noemi's private dataset when CREDIBLE_RECS_FEEDBACK_REPO and
HF_TOKEN are set (engine/feedback.py).
"""

import gzip
import html
import ipaddress
import json
import math
import os
import random
import re
import signal
import sys
import threading
import time
import traceback
from collections import OrderedDict, deque
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from engine import answer as wording
from engine import feedback, how_page, pair_test
from engine.answer import answer_to_dict, quotes_to_check, unverified_claims
from engine.config import (ANSWER_DEADLINE_SECONDS, ANSWER_FINISH_SECONDS, ANSWER_FOLLOW_SECONDS,
                           ANSWER_REPLY_SLACK_SECONDS, ANSWERS_KEPT_BYTES,
                           ANSWERS_KEPT_TYPES, BRAND_PICK_MODEL,
                           BUSY_MAX_QUEUE_SECONDS, BUSY_MAX_WAITING, BUSY_RETRY_AFTER_SECONDS, CACHE_MAX_AGE_HOURS,
                           CHECKING_RETRY_SECONDS, DEFAULT_REGION, DID_YOU_MEAN_BUTTONS, PRODUCT_TYPE_SHOWN,
                           FEEDBACK_MAX_BODY_BYTES, FEEDBACK_MAX_COMMENT_CHARS,
                           LEFT_OUT_NAMES_SHOWN, PAIR_TEST_MAX_WHY_CHARS,
                           PICKS_SHOWN, QUICK_READ_POLL_SECONDS, RATE_LIMIT_ANSWERS, RATE_LIMIT_FEEDBACK,
                           RATE_LIMIT_PAIRS, RATE_LIMIT_READING, RATE_LIMIT_WINDOW_SECONDS, REGIONS,
                           WEB_MAX_REQUEST_CHARS, WEB_PORT)
from engine.library import DEFAULT_LIBRARY_DIR
from engine.live_check import LiveResult
from engine.metrics import METRICS_FILE
from engine.parse_reddit import REPO_ROOT
from engine import library_cache, memo
from engine.pipeline import PipelineResult, _category_of, answer_request, request_kind
from engine.product_pages import ProductPagesError, image_sources, load_product_pages
from engine.query import FIRST_PRODUCT_TYPES, PRODUCT_TYPES
from engine.sources import relevance, without_unusable_comments

HOST = "127.0.0.1"  # this computer only. Never "0.0.0.0", which would open the server to the whole network.
PUBLIC_HOST = "0.0.0.0"  # public mode only: every network interface, so the Space's proxy can reach the server
PAGE_TEMPLATE = Path(__file__).resolve().parent / "templates" / "search.html"
TEST_TEMPLATE = Path(__file__).resolve().parent / "templates" / "test.html"  # the pairwise test (20 Oct 2026)
# The search page's example requests: since 16 Oct 2026 (Noemi's decision 7) not the blind-test questions
# (eval/blind_test/questions.json), which a tester trying the site first could have recognised.
EXAMPLES_FILE = Path(__file__).resolve().parent / "data" / "example_requests.json"
ALLOWED_HOSTS_VAR = "CREDIBLE_RECS_ALLOWED_HOSTS"  # public mode: the host names the site answers for
GOATCOUNTER_VAR = "CREDIBLE_RECS_GOATCOUNTER"  # Noemi's GoatCounter site code; unset, visits aren't counted
GOATCOUNTER_SCRIPT = "https://gc.zgo.at"  # where GoatCounter's script comes from
HUGGING_FACE = "https://huggingface.co"  # the Space's page there shows the public site in a frame
MAX_TRACKED_CLIENTS = 10_000  # the rate limit remembers at most this many visitors (the least recent are forgotten)
MAX_HOSTS_NAMED = 20  # public mode names at most this many refused hosts in its window, so scanners can't flood it

HTML = "text/html; charset=utf-8"
JSON = "application/json; charset=utf-8"
# Pages and answers are sent gzipped to browsers that say they take it (13 Oct 2026, with the redesigned page: 93 KB
# becomes 27 KB on the way); smaller bodies, such as errors, as they are.
GZIP_MIN_BYTES = 1024

# Sent with every response. The page may load and call nothing but this server: no outside scripts, styles, fonts
# or images, and no requests elsewhere. Its links still open, in a new tab: to Reddit, and to a shop's own page for a
# price or for where a product is sold (https only, from data/prices.json; decision 11 and availability, 9 Oct 2026).
# Exactly what local mode sends; security_headers adds GoatCounter when visits are counted, the Space's page, and
# since 15 Oct 2026 the makers' images answers may show (their hosts only, https only).
# "Cache-Control": "no-store" is what every response starts from: nothing is kept by a browser or a CDN. Since 3 Nov
# 2026 exactly two responses swap it for PAGE_CACHE_CONTROL below (cache_control): the search page and the How page,
# in public mode, when they answer 200. The API's answers, the pairwise test, /ready, every error and everything in
# local mode keep no-store, as they must (they are worked out per visitor, per moment, or are not pages).
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

# The two pages Firebase Hosting's CDN may keep (3 Nov 2026, built by Claude; DECISIONS.md, DEPLOY.md: Firebase Hosting
# and the domain). Hosting sends every path to the one Cloud Run server (at most one instance, 8 requests at a time), and
# the home page and the How page were worked out there for every visitor, so a launch spike would have woken and filled
# the server that also works out answers. They are the same bytes for every visitor (nothing in them comes from the
# request: no cookie, address, country, language, query string or Origin; the site sets no cookies) and change only when
# a new version is deployed (the templates, the example requests, the makers' image hosts and eval/metrics.json, which
# /how shows, are all in the image), so they can be kept. Hosting's CDN keeps a dynamic response only if it says
# "public" (otherwise it treats it as private, for the visitor's browser alone) and it keeps it for s-maxage seconds
# (max-age for browsers). 60 seconds in a browser: reloading and going back are quick, and a new version shows within a
# minute of the CDN being cleared. 600 in the CDN: a spike costs the server about one request per CDN location per ten
# minutes, and if a deploy did not clear the CDN (deploy.sh asks Hosting to, DEPLOY.md) a page would be at most 11 minutes
# old. Chosen by Claude, reported to Noemi.
PAGE_CACHE_CONTROL = "public, max-age=60, s-maxage=600"
CACHED_PAGES = ("/", "/how")  # asked with GET, exactly these paths (/how/ is not /how); the query string changes nothing
NO_STORE = HEADERS["Cache-Control"]

# The API's errors: a code for programs, and plain words for whoever calls the API (the page has its own wording).
EMPTY_REQUEST = ("empty_request", "Type what you're looking for: the request is empty.")
TOO_LONG = ("request_too_long", "The request is {n} characters long; the limit is {limit}.")
NOT_FOUND = ("not_found", 'Nothing here. The search page is at /, how we score at /how, and answers come from POST '
                          '/api/answer with the request in a JSON body, {{"request": "..."}}.')
WRONG_HOST = ("wrong_host", "This server only answers requests addressed to 127.0.0.1 or localhost.")
REFUSED = ("quote_not_verified",
           "This answer was not shown: a quote in it could not be checked word for word against its comment.")
ENGINE_FAILED = ("engine_failed", "The engine could not answer this request. The details are in the server's window.")
# Added 11 Oct 2026 (going live).
WRONG_HOST_PUBLIC = ("wrong_host", "This server only answers requests addressed to its own website.")
WRONG_METHOD = ("method_not_allowed", "This address takes {allowed} requests only.")
CROSS_SITE = ("cross_site", "Feedback is taken only from this website's own page.")
NOT_JSON = ("not_json", "Send the feedback as JSON, with the header Content-Type: application/json.")
NO_LENGTH = ("length_required", "Say how long the feedback is, with a Content-Length header.")
BAD_LENGTH = ("bad_length", "The Content-Length header isn't a plain number.")
TOO_LARGE = ("too_large", "Feedback is limited to {limit} bytes.")
BAD_JSON = ("bad_json", "The feedback isn't one valid JSON value (or a name in it appears twice).")
BAD_FEEDBACK = ("bad_feedback", "{reason}")
FEEDBACK_UNAVAILABLE = ("feedback_unavailable", "Feedback can't be kept just now. Please try again later.")
TOO_MANY = ("too_many_requests", "Too many requests in a short time. Please try again in {seconds} seconds.")
# Added 3 Nov 2026 (the load fix before the Show HN): the public site's answer to a visitor it has no room for just now.
BUSY = ("busy", "The site is busy answering other visitors just now. Please try again in {seconds} seconds.")
# The public site's reply when the answer isn't ready by its reply time (1 Dec 2026, F1): it goes on being worked out.
# Words for programs; the page shows its own (PROPOSED). 5 Dec 2026 (no re-checks; PROPOSED): it had said "... and its
# quotes checked on Reddit".
CHECKING = ("checking", "Your answer is still being worked out. Please ask again in {seconds} seconds.")
# The same code with a 503 when the answer ended without its picks all checked (another visitor waited for the turn, or
# Reddit's allowance was spent): nothing goes on for it, so it is asked again later, after BUSY_RETRY_AFTER_SECONDS.
# Words for programs (1 Dec 2026, F1; PROPOSED). 5 Dec 2026 (no re-checks; PROPOSED): it had said "Your answer's
# quotes couldn't all be checked on Reddit in time."
CHECKING_LATER = ("checking", "Your answer couldn’t be finished in time. Please ask again in {seconds} seconds.")
# Asking for an answer (Noemi's decision 5 of 16 Oct 2026): the request comes in a POST's JSON body, never in the address,
# so no log of addresses (Google Cloud Run keeps one for 30 days) holds what people type. The feedback's checks, in
# words about the request. Every message goes through str.format (_error), so a brace that is a word is doubled.
ASK_WITH_POST = ("method_not_allowed", 'Ask for an answer with POST /api/answer, the request in a JSON body, '
                                       '{{"request": "..."}}, and the header Content-Type: application/json. An '
                                       "address is kept in the web host's logs; a body isn't.")
ANSWER_NOT_JSON = ("not_json", 'Send the request as JSON, {{"request": "..."}}, with the header Content-Type: '
                               "application/json.")
ANSWER_NO_LENGTH = ("length_required", "Say how long the body is, with a Content-Length header.")
ANSWER_TOO_LARGE = ("too_large", "The body is limited to {limit} bytes.")
ANSWER_BAD_JSON = ("bad_json", "The body isn't one valid JSON value (or a name in it appears twice).")
BAD_ANSWER_BODY = ("bad_body", 'Send one JSON object with the request as text: {{"request": "..."}}.')
BAD_REGION = ("bad_region", 'The region must be "uk", "us" or "elsewhere" (or left out, which means "uk").')

# The pairwise test (Noemi, 20 Oct 2026): its answers take the feedback's checks, with a code of their own for "no cards".
TEST_CLOSED = ("test_closed", "The test isn't open just now. Please try again later.")
# Following a reading (E10 read-while-you-wait, 1 Dec 2026; handle_reading): the API's words, for whoever calls it.
NOT_READING = ("not_reading", "This site doesn't read Reddit on demand, so there is no reading to follow.")
BAD_READING_BODY = ("bad_body", 'Send one JSON object with the request whose reading you follow, as text: '
                                '{{"request": "..."}}.')
READING_CROSS_SITE = ("cross_site", "A reading is followed only from this website's own page.")
READING_UNREACHABLE = ("unreachable", "How the reading goes can't be read just now. Please look again in a few seconds.")
ANSWER_PATH = "/api/answer"
FEEDBACK_PATH = "/api/feedback"
TEST_PATH = "/test"
TEST_RESPONSE_PATH = "/api/test-response"
READY_PATH = "/ready"  # whether the server has got ready (warm_up): Cloud Run's startup probe asks it
READING_PATH = "/api/reading"  # how the reading of a request goes, while its visitor waits (E10, handle_reading)
# Each route and how it is asked (answers with POST since 16 Oct 2026).
METHODS = {"/": "GET", "/how": "GET", ANSWER_PATH: "POST", READY_PATH: "GET", FEEDBACK_PATH: "POST", TEST_PATH: "GET",
           TEST_RESPONSE_PATH: "POST", READING_PATH: "POST"}
# POST /api/answer's body at most (16 Oct 2026): room for a request of WEB_MAX_REQUEST_CHARS characters however JSON writes
# it (a \u escape is 6 bytes a character, 12 for one outside the Basic Multilingual Plane), with its name and quotes. A
# longer request in a body that fits gets request_too_long, as before.
ANSWER_MAX_BODY_BYTES = 12 * WEB_MAX_REQUEST_CHARS + 64


@dataclass(frozen=True)
class Site:
    """How the server runs. Local (the default): this computer only, as before. Public (the Hugging Face Space): every
    network interface, requests for `hosts` only, rate limits, no access log. `goatcounter`: Noemi's GoatCounter site
    code when visits are counted, else None (either mode)."""

    public: bool = False
    hosts: tuple[str, ...] = ()
    goatcounter: str | None = None


LOCAL = Site()


class RememberedAnswers(dict):
    """The answers already worked out, kept to ANSWERS_KEPT_BYTES of their JSON at most (5 Nov 2026, the site-memory
    builder). They were kept until their time was up and never let go of unless asked again, so a rush of different
    requests (each answer is 20 to 35 KB) only ever added to them. Over its size, the answers whose time is up go first
    and then the oldest made, where an answer made again counts as new. An answer let go of is worked out again when it is
    asked for and is the same answer. Reads (`get`) take no lock, as before. Changes do, to keep the size right."""

    def __init__(self, limit_bytes: int = ANSWERS_KEPT_BYTES):
        super().__init__()
        self.limit_bytes = limit_bytes
        self._bytes = 0
        self._changing = threading.RLock()

    def size(self) -> int:
        return self._bytes

    @staticmethod
    def _size_of(value) -> int:
        return len(value[1][2])

    def __setitem__(self, key, value) -> None:
        with self._changing:
            old = dict.pop(self, key, None)  # an answer made again is the newest
            if old is not None:
                self._bytes -= self._size_of(old)
            dict.__setitem__(self, key, value)
            self._bytes += self._size_of(value)
            if self._bytes > self.limit_bytes:
                self._let_go(key)

    def _let_go(self, newest) -> None:
        """Lets go of answers until the size fits. First those whose time is up, then the oldest, and never `newest`."""
        now = _clock()
        for key in [key for key, (until, _) in dict.items(self) if now >= until and key != newest]:
            self._bytes -= self._size_of(dict.pop(self, key))
        for key in list(dict.keys(self)):
            if self._bytes <= self.limit_bytes or key == newest:
                break
            self._bytes -= self._size_of(dict.pop(self, key))

    def pop(self, key, *default):
        with self._changing:
            if dict.__contains__(self, key):
                return self._forget(key)
            if default:
                return default[0]
            raise KeyError(key)

    def _forget(self, key):
        value = dict.pop(self, key)
        self._bytes -= self._size_of(value)
        return value

    def clear(self) -> None:
        with self._changing:
            dict.clear(self)
            self._bytes = 0

    def forget_if(self, alters: Callable[[tuple, tuple], bool]) -> int:
        """Lets go of the answers for which `alters(key, response)` is true, and of no other: how many. It looks at a copy
        of what is kept, without the lock, since looking may take a while (F2, 1 Dec 2026: the library changed; which
        answers can it alter?); an answer made again meanwhile is another answer, and is left."""
        with self._changing:
            listed = list(dict.items(self))
        gone = [(key, value) for key, value in listed if alters(key, value[1])]
        with self._changing:
            for key, value in gone:
                if dict.get(self, key) is value:
                    self._forget(key)
        return len(gone)


# Answers already worked out, by (request, library folder, region), each until its time is up (_keep_seconds). Per region
# since 24 Oct 2026: the lines of a price and of its availability differ by region, so each region's answer is its own.
_answers = RememberedAnswers()  # key -> (kept until, on _clock, and the answer)
# How long a remembered answer is kept at most before it is worked out again, its quotes checked live once more (12 Oct
# 2026): well within the 48 hours Reddit content may be kept, and short enough that a comment deleted today leaves the
# answers by tomorrow. Chosen by Claude, reported to Noemi. Since 17 Oct 2026 also never past the moment its oldest
# shown quote's check turns CACHE_MAX_AGE_HOURS old (_keep_seconds): kept 24 hours after checks of up to 48, a
# remembered answer could show a check about 72 hours old (the website review of 16 Oct 2026).
ANSWER_KEEP_HOURS = 24
# What answers worked out is kept for at most ANSWERS_KEPT_TYPES product types (15 Oct 2026; engine.memo.TypeWindow):
# every answer worked out here, a visitor's or a warm one, says its type first. With ~1,950 threads the live site had
# run out of memory at 2 GiB, every type's work kept as it warmed ~480 requests.
_window = memo.TypeWindow(ANSWERS_KEPT_TYPES)
_clock = time.monotonic
# Where writers' standing comes from (engine.pipeline's `profiles`): the command line sets the Arctic Shift cache
# (engine.profiles.CachedOnly, never a call); None, as in the tests, leaves writers known by name only.
profiles = None
# The live check of every shown quote (engine.live_check): set by the command line; None in the tests.
live = None
# On-demand reading (Noemi's plan of 14 Oct 2026, part 3; engine/on_demand.py): set by the command line when the live
# site has its bucket and job (CREDIBLE_RECS_ON_DEMAND_BUCKET, CREDIBLE_RECS_ON_DEMAND_JOB); None otherwise and in the
# tests, which give their own.
on_demand = None
# The threads read while a visitor waits (E10, 1 Dec 2026; handle_reading): when threads were last written into the
# library folder for a page following its reading, until a library read can be kept (_take_in_reading).
_reading_due: float | None = None
# Where feedback goes (engine.feedback, 11 Oct 2026): set by the command line; None in the tests, which give their own.
store = None
# Where the pairwise test's visit ids get their randomness: the system's, so no one can guess an id; the tests give a
# seeded one. A visit's deck (its questions, rivals, sides and order) follows from its id and _deck_key.
_deck_random = random.SystemRandom()
# The key that, with a visit's id, decides its deck, so that the rival and side of each answer can be worked out again
# when it comes in and never need to be told to the page (engine/pair_test.py). From the site's own secret, so every
# instance has the same; a random one without it (this computer, the tests: one process).
_deck_key = pair_test.deck_key()
_closed_said = ""  # why the test was last said to be closed (in the server's window, once)
_answers_lock = threading.Lock()
# Visitors waiting for _answers_lock (14 Oct 2026, measured live just after a deploy: a visitor's answer queued 31 s
# behind a warming slice, because Python's lock isn't fair and the slice took it back for its next request before the
# visitor's thread woke). A slice of warming (warm_more) starts no answer while one is waiting.
_visitors_waiting = 0
_visitors_lock = threading.Lock()
# Visitors held for an answer already being worked out for the same request (followers; FX1, 1 Dec 2026): counted with
# _visitors_waiting against BUSY_MAX_WAITING, but apart from it, since they wait for that answer and not for a turn (an
# answer going on past its deadline gives way to a visitor waiting for a turn, never to its own followers). They hold at
# most BUSY_MAX_WAITING - 1 places, so a visitor waiting for a turn can always join and be counted (FX1b, X-1).
_followers_held = 0


def _visitor_waits(change: int) -> None:
    global _visitors_waiting
    with _visitors_lock:
        _visitors_waiting += change


def _join_queue() -> bool:
    """A place in the queue for the answers' turn, counted as waiting (3 Nov 2026, the load fix before the Show HN); False
    when BUSY_MAX_WAITING visitors already wait, followers held included (FX1, 1 Dec 2026). Counted and checked together,
    so two arrivals never both take the last place."""
    global _visitors_waiting
    with _visitors_lock:
        if _visitors_waiting + _followers_held >= BUSY_MAX_WAITING:
            return False
        _visitors_waiting += 1
        return True


def _follow(job: "_AnswerJob", reply_by: float) -> tuple[int, str, bytes]:
    """A visitor asking for the answer `job` is working out for the same request (FX1, 1 Dec 2026): held for it at most
    ANSWER_FOLLOW_SECONDS (and never past their own reply time), in one of the queue's places (BUSY_MAX_WAITING, shared
    with the visitors waiting for a turn, but never the last: followers hold at most BUSY_MAX_WAITING - 1), then told
    "checking" (202: ask again in CHECKING_RETRY_SECONDS). With every place they may take taken, told at once: what the job ended with if it has, else "checking" with a 503 (_checking_with_no_room),
    asked again in BUSY_RETRY_AFTER_SECONDS, so a visitor never held asks about once every 20 s rather than every 5 s,
    and three minutes of the page's asking stay well inside RATE_LIMIT_ANSWERS."""
    global _followers_held
    with _visitors_lock:
        # Never all of the places (FX1b, X-1 of the review of 1 Dec 2026): one stays for a visitor waiting for a turn.
        # Followers in every place refused such a visitor "busy" before it was counted in _visitors_waiting, so an
        # answer going on past its deadline never saw it and never gave way (_gives_way, the finish_by extension and
        # warm_more all key on _visitors_waiting). Counted, that visitor makes the answer give way.
        room = (_followers_held < max(0, BUSY_MAX_WAITING - 1)
                and _visitors_waiting + _followers_held < BUSY_MAX_WAITING)
        if room:
            _followers_held += 1
    if not room:
        if job.done.is_set() and job.response is not None:
            return job.response
        return _checking_with_no_room()
    try:
        return job.reply(min(reply_by, _clock() + ANSWER_FOLLOW_SECONDS))
    finally:
        with _visitors_lock:
            _followers_held -= 1


def _take_the_turn(guarded: bool) -> bool:
    """Takes _answers_lock for a visitor's fresh answer: at once if it is free, else after waiting for it, counted in
    _visitors_waiting meanwhile. A guarded visitor (the public site's) has a limit: refused (False) when the queue is full
    (BUSY_MAX_WAITING) or when their turn doesn't come within BUSY_MAX_QUEUE_SECONDS; the lock is then not taken. Others
    (this computer's own server) wait as long as it takes, as they always did."""
    if _answers_lock.acquire(blocking=False):
        return True
    if guarded:
        if not _join_queue():
            return False
        waits = BUSY_MAX_QUEUE_SECONDS
    else:
        _visitor_waits(+1)
        waits = -1  # for as long as it takes
    try:
        return _answers_lock.acquire(timeout=waits)
    finally:
        _visitor_waits(-1)
# Set once the server has got ready (warm_up). Until then /ready says 503, and Cloud Run sends visitors to the server
# only when it says 200 (13 Oct 2026, the live site's latency): a new server getting ready took turns with its first
# visitors' answers and held them up to 30 s, with the processor Cloud Run gives a server only while it answers
# someone. While it starts, Cloud Run gives it the processor in full, and keeps visitors on the server before it.
ready = threading.Event()
# The site's reads ahead (engine/read_ahead.py, 14 Oct 2026): set by the command line when the live checker has the
# bucket; None otherwise and in the tests, which give their own. Since 17 Oct 2026 each fresh answer tells it the
# comments it showed (ReadAhead.shown), read again first, so the next visitor asking the same finds them checked.
read_ahead = None


# --- Routing: one GET request in, one response out ---

def handle_request(path_and_query: str, library_dir: Path = DEFAULT_LIBRARY_DIR,
                   site: Site = LOCAL) -> tuple[int, str, bytes]:
    """What the server sends back for one GET request: (status code, content type, body).

    A plain function, with no network in it, so the tests can call it directly.
    """
    parts = urlsplit(path_and_query)
    if parts.path == "/":
        return 200, HTML, search_page(site)
    if parts.path == TEST_PATH:
        return test_page_response(library_dir)
    if parts.path == "/how":  # read now: a new evaluation run shows at once
        page = how_page.page(METRICS_FILE, counter=counter_script(site.goatcounter), public=site.public,
                             on_demand=on_demand is not None)
        return 200, HTML, page.encode("utf-8")
    if parts.path == ANSWER_PATH:  # asked with POST since 16 Oct 2026 (handle_answer): an address is logged, a body isn't
        return _error(405, ASK_WITH_POST)
    if parts.path == READY_PATH:
        if ready.is_set():
            read_ahead_on_ping()
            reload_on_demand_if_due()
            warm_more()  # the requests getting ready had no time for, a slice per keep-warm ping (14 Oct 2026)
        return (200 if ready.is_set() else 503), JSON, json.dumps({"ready": ready.is_set()}).encode("utf-8")
    if parts.path in METHODS:  # a route that takes another method: feedback is sent, never fetched
        return _error(405, WRONG_METHOD, allowed=METHODS[parts.path])
    return _error(404, NOT_FOUND)


def answer_response(request: str, library_dir: Path, quiet: bool = False,
                    region: str = DEFAULT_REGION, guarded: bool = False,
                    arrived: float | None = None) -> tuple[int, str, bytes]:
    """The answer to one request as JSON, remembered for next time; or an error. `quiet` (the public site): nothing
    about the request goes to the server's window, not even in a report of a failure. `region` (24 Oct 2026): where the
    visitor is, one of config.REGIONS; each region's answer is remembered on its own.

    `guarded` (3 Nov 2026, the load fix before the Show HN; the public site only, handle_answer): an answer that isn't
    remembered and would have to queue is refused at once, 503 "busy", when BUSY_MAX_WAITING visitors already wait for
    their turn, or when its turn doesn't come within BUSY_MAX_QUEUE_SECONDS (the answer worked out for someone else
    meanwhile is still given); and the answer is worked out to a deadline, ANSWER_DEADLINE_SECONDS after `arrived` (when
    the request came in, on _clock; now when not given), queue time included (_TimedChecker). A remembered answer is
    never refused. Since 1 Dec 2026 (F1) a guarded visitor is also replied to by ANSWER_DEADLINE_SECONDS +
    ANSWER_REPLY_SLACK_SECONDS after `arrived`, whatever the engine and Reddit do (_answer_in_time): with the answer if
    it is ready by then, else 202 "checking", while it goes on being worked out for their next try (503 "checking"
    when it ended without its picks all checked)."""
    arrived = _clock() if arrived is None else arrived
    request = request.strip()
    if not request:
        return _error(400, EMPTY_REQUEST)
    if len(request) > WEB_MAX_REQUEST_CHARS:
        return _error(400, TOO_LONG, n=len(request), limit=WEB_MAX_REQUEST_CHARS)
    key = (request, str(library_dir), region)
    remembered = _answers.get(key)  # read without waiting (11 Oct 2026): a slow new answer never holds up a known one
    if remembered is not None and _clock() < remembered[0]:
        return remembered[1]
    if guarded:
        return _answer_in_time(request, library_dir, quiet, region, key, arrived)
    _take_the_turn(guarded)  # one answer is worked out at a time, so the same request is never worked out twice
    try:  # this computer's own server waits for its turn and its answer as long as they take, as it always did
        response = _work_out(request, library_dir, quiet, region, key)
        return _busy() if response is None else response
    finally:
        _answers_lock.release()


def _work_out(request: str, library_dir: Path, quiet: bool, region: str, key: tuple,
              deadline: float | None = None, finish_by: float | None = None) -> tuple[int, str, bytes] | None:
    """The answer to `request`, by whoever holds the answers' turn (_answers_lock): the one remembered meanwhile, or a
    fresh one, remembered when it is whole. None when its picks couldn't be checked in time (`deadline`, or `finish_by`
    for the picks while nobody else waits: _TimedChecker; AnswerCutShort): nothing of it is shown, and the checks made
    are kept for the next try."""
    remembered = _answers.get(key)
    if remembered is not None and _clock() < remembered[0]:  # worked out for someone else while this one waited
        return remembered[1]
    before = _library_serial(library_dir)
    try:
        _window.answered(request_kind(request))
        # The UK is asked exactly as before (24 Oct 2026): no new argument. And so is an answer without a deadline.
        settings = {} if region == DEFAULT_REGION else {"region": region}
        if deadline is not None:
            settings["deadline"] = deadline
        if finish_by is not None:
            settings["finish_by"] = finish_by
        with _answering():  # reading ahead gives way meanwhile (1 Dec 2026, F1)
            response, keep = _fresh_answer(request, library_dir, quiet, **settings)
    except AnswerCutShort:  # its picks' checks ran out of time (_TimedChecker): nothing of it is shown
        return None
    except Exception:  # a broken library file, say: reported in the server's window, never sent
        _report_failure(quiet)
        return _error(500, ENGINE_FAILED)  # not remembered: fixing the file and asking again works
    if keep <= 0:  # something was left out for Reddit's allowance (13 Oct 2026), or a check's age isn't known
        _answers.pop(key, None)  # (17 Oct 2026): worked out again next time
        return response
    if _library_serial(library_dir) != before:
        # FX1's serial check (the integration of 5 Dec 2026): the site heard of a library change while the answer was
        # worked out (threads read on demand came in, and the answers remembered until then that it can alter were
        # forgotten), so the answer may be the library's before the change: not remembered, worked out again next time
        # on the library as it is now.
        _answers.pop(key, None)
        return response
    _answers[key] = (_clock() + keep, response)
    return response


def _library_serial(library_dir: Path | None) -> int | None:
    """The number of the last change of the folder's kept library (engine.library_cache.serial) the site has dealt with
    (_forget_answers_after_a_change), None when none yet. Not the kept library's own number, which an answer's own read
    moves too when it brings the library up to date (the answer then is the library's as it is: rememberable)."""
    try:
        return _answers_through.get(str((Path(library_dir) / "threads").parent.resolve()))
    except (TypeError, OSError):
        return None


def _answering():
    """While a visitor's answer is worked out, reading ahead starts no read (1 Dec 2026, F1: engine.live_check.
    LiveChecker.answering), so the answer has Reddit's allowance and the processor to itself; a checker without it (a
    test's fake, or none) changes nothing."""
    answering = getattr(live, "answering", None)
    return answering() if answering is not None else nullcontext()


class _AnswerJob:
    """A public-site visitor's fresh answer, worked out on a thread of its own (1 Dec 2026, F1), so the visitor is
    replied to in time whatever it takes: on 1 Dec 2026 a visitor's answer took 121.9 s on the live site, the engine's
    own work for a product type whose work the answers' memory didn't hold, and Hosting gave them its error page at 60 s.
    The job holds the answers' turn from start to end, as a fresh answer always did (one at a time); whoever asks the
    same request meanwhile waits for this one instead of queueing for a turn of their own, for ANSWER_FOLLOW_SECONDS at
    most and in one of the queue's places (_follow; FX1, 1 Dec 2026)."""

    def __init__(self):
        self.done = threading.Event()
        self.response: tuple[int, str, bytes] | None = None  # what it ended with (503 "checking": picks not checked)
        self.finished_at: float | None = None  # on _clock

    def reply(self, reply_by: float) -> tuple[int, str, bytes]:
        """What a visitor is sent: what the job ended with if it ended by `reply_by` (on _clock): the answer, or
        "checking" in 20 s (_checking_later); else "checking" in 5 s: it goes on being worked out, and is remembered
        (when whole) for their next try."""
        self.done.wait(max(0.0, reply_by - _clock()))
        if self.done.is_set() and self.finished_at <= reply_by and self.response is not None:
            return self.response
        return _checking()


_jobs: dict[tuple, _AnswerJob] = {}  # the public site's answer being worked out, by request (one at a time: the turn)
_jobs_lock = threading.Lock()


def _answer_in_time(request: str, library_dir: Path, quiet: bool, region: str, key: tuple,
                    arrived: float) -> tuple[int, str, bytes]:
    """A guarded visitor's fresh answer (1 Dec 2026, F1): the one under way for the same request when there is one
    (followed for a short while only, in one of the queue's places: _follow), else a new one once the visitor has their
    turn (_take_the_turn: refused as busy when the queue is full or the turn doesn't come in time), worked out by an
    _AnswerJob to the deadline; replied to by ANSWER_DEADLINE_SECONDS + ANSWER_REPLY_SLACK_SECONDS after `arrived`, with
    the answer or with "checking"."""
    reply_by = arrived + ANSWER_DEADLINE_SECONDS + ANSWER_REPLY_SLACK_SECONDS
    with _jobs_lock:
        job = _jobs.get(key)
    if job is not None:
        return _follow(job, reply_by)
    if not _take_the_turn(True):
        remembered = _answers.get(key)  # worked out for someone else while this visitor waited?
        if remembered is not None and _clock() < remembered[0]:
            return remembered[1]
        return _busy()
    job = _AnswerJob()
    with _jobs_lock:
        _jobs[key] = job
    work = (job, key, request, library_dir, quiet, region, arrived + ANSWER_DEADLINE_SECONDS,
            arrived + ANSWER_FINISH_SECONDS)
    try:
        threading.Thread(target=_run_job, name="answer", daemon=True, args=work).start()
    except RuntimeError:  # no thread to be had just now: worked out here, as before, so the turn is never left taken
        _run_job(*work)
    return job.reply(reply_by)


def _run_job(job: _AnswerJob, key: tuple, request: str, library_dir: Path, quiet: bool, region: str,
             deadline: float, finish_by: float) -> None:
    """The job's thread: the answer worked out (_work_out), then the turn given back, then the job marked done, so
    whoever it wakes finds the turn free. An answer whose picks couldn't be checked in time ends with "checking" in 20 s
    (_checking_later), never "busy" (1 Dec 2026): its visitor's next try starts afresh, finding the checks made."""
    response = None
    try:
        response = _work_out(request, library_dir, quiet, region, key, deadline, finish_by)
    finally:
        job.response, job.finished_at = response or _checking_later(), _clock()
        with _jobs_lock:
            if _jobs.get(key) is job:
                del _jobs[key]
        _answers_lock.release()
        job.done.set()


def _busy() -> tuple[int, str, bytes]:
    """The refusal of a visitor the public site has no room for just now (3 Nov 2026); the handler adds Retry-After."""
    return _error(503, BUSY, seconds=BUSY_RETRY_AFTER_SECONDS)


def _checking() -> tuple[int, str, bytes]:
    """The reply to a visitor whose answer isn't ready by its reply time (1 Dec 2026, F1): 202, it is still being worked
    out; the handler adds Retry-After (CHECKING_RETRY_SECONDS), when the page asks again."""
    return _error(202, CHECKING, seconds=CHECKING_RETRY_SECONDS)


def _checking_with_no_room() -> tuple[int, str, bytes]:
    """The reply to a visitor whose answer is being worked out for someone else while every place in the queue is taken
    (FX1, 1 Dec 2026; _follow): "checking", as it is, but with a 503, so the handler's Retry-After is
    BUSY_RETRY_AFTER_SECONDS: the page asks again in 20 s, not 5, and finds the answer remembered when it is ready."""
    return _error(503, CHECKING, seconds=BUSY_RETRY_AFTER_SECONDS)


def _checking_later() -> tuple[int, str, bytes]:
    """The reply to a visitor whose answer ended without its picks all checked (1 Dec 2026, F1): "checking" too, so the
    page asks again by itself, but with a 503, so the handler's Retry-After is BUSY_RETRY_AFTER_SECONDS: nothing goes on
    for this answer, and each try works it out again, so tries come 20 s apart, not 5 (Reddit's allowance may be spent)."""
    return _error(503, CHECKING_LATER, seconds=BUSY_RETRY_AFTER_SECONDS)


class AnswerCutShort(Exception):
    """An answer's picks could not all be checked before its deadline (3 Nov 2026): it can't be finished, and was refused
    as busy (since 1 Dec 2026 its visitor is told "checking" and the page asks again; _TimedChecker's finish_by). Showing
    it would mean a quote without its check from the last 48 hours; leaving the quotes' comments out as unreadable would
    change the picks without saying why."""


class _TimedChecker:
    """The live checker, timed for one answer (13 Oct 2026, hill-climbing the live site's latency): how many checks it
    made and how long the answer waited on them, overlapping checks counted once.

    With a `deadline` (3 Nov 2026, the load fix before the Show HN; seconds on _clock, set for a visitor of the public
    site) it also keeps the answer from waiting for Reddit past it. A check already saved from the last 48 hours answers
    as always. Any other is made only if its read can start before the deadline; later, or once the deadline has passed,
    it is not made now ("later": not read, not counted), exactly as for a read asked not to wait. Since 1 Dec 2026 (F1:
    a read already under way had held a visitor's answer as long as Reddit took) a read made must also be back by the
    deadline: one that isn't is "later" too, and goes on by itself, its check kept for the visitor's next try
    (engine.live_check.LiveChecker.check, back_within). For the comments only
    "Also worth a look" and the summaries quote, that is the road already built (engine.pipeline._check_live): what stands
    on them is left out and the answer isn't remembered. For the comments the picks need, the answer can't be finished
    without showing a quote unchecked or changing the picks, so AnswerCutShort ends it ("busy"; "checking" since 1 Dec
    2026). The checks made are kept, so the visitor's next try finds them.

    With `finish_by` too (1 Dec 2026, F1; the public site's answers: ANSWER_FINISH_SECONDS after the request came in),
    the picks' checks go on past the deadline, up to finish_by, while no other visitor waits for a turn: a check starts
    only then, and a read waited for past the deadline gives way at once to a visitor who starts waiting
    (engine.live_check's give_up). So on a quiet site an answer whose picks Reddit was slow to let through is finished
    for its visitor's next try (they are told "checking" by their reply time), and on a busy one it ends at the deadline
    as before (503 "checking", asked again in 20 s). The extras' checks keep the deadline."""

    def __init__(self, checker, deadline: float | None = None, finish_by: float | None = None):
        self._checker = checker
        self._deadline = deadline
        self._finish_by = finish_by
        self._spans: list[tuple[float, float]] = []
        self._lock = threading.Lock()

    def check(self, comment_url: str, quote: str, *args, **kwargs):
        started = time.perf_counter()
        try:
            if self._deadline is None:
                return self._checker.check(comment_url, quote, *args, **kwargs)
            return self._check_by_the_deadline(comment_url, quote, args, kwargs)
        finally:
            with self._lock:
                self._spans.append((started, time.perf_counter()))

    def _check_by_the_deadline(self, comment_url: str, quote: str, args: tuple, kwargs: dict):
        picks = kwargs.get("wait", True)  # a comment the picks need (the pipeline asks it to wait)
        until = self._deadline
        if picks and self._finish_by is not None and not _visitors_waiting:
            until = max(self._deadline, self._finish_by)  # past the deadline only while nobody else waits for a turn
        left = until - _clock()
        if left > 0:
            # Never longer than the checker's own limit on a wait for Reddit's allowance (past it, a read is taken as
            # unreadable and its quote dropped): a longer wait is "later", as it always was within the deadline.
            longest = getattr(self._checker, "max_wait", None)
            waits = left if longest is None else min(left, longest)
            result = self._checker.check(comment_url, quote, *args, wait_at_most=waits, back_within=left,
                                         give_up=self._gives_way, **kwargs)
        else:  # the time is up: only a check already saved can answer, and no read is started
            result = self._checker.saved_check(comment_url, quote)
            if result is None:
                result = LiveResult("later", "not read: the answer's time was up")
        if result.status == "later" and picks:
            raise AnswerCutShort(comment_url)
        return result

    def _gives_way(self) -> bool:
        """Whether a read waited for stops being waited for now: past the deadline, once another visitor waits for a
        turn (before it, the time is this visitor's own)."""
        return _clock() >= self._deadline and _visitors_waiting > 0

    def __getattr__(self, name):  # anything else the pipeline asks the checker goes to the real one
        return getattr(self._checker, name)

    @property
    def checks(self) -> int:
        return len(self._spans)

    def waited(self) -> float:
        """Seconds during which at least one check was running."""
        total, end = 0.0, None
        for start, stop in sorted(self._spans):
            if end is None or start > end:
                total += stop - start
                end = stop
            elif stop > end:
                total += stop - end
                end = stop
        return total


def _fresh_answer(request: str, library_dir: Path, quiet: bool = False, region: str = DEFAULT_REGION,
                  deadline: float | None = None, finish_by: float | None = None) -> tuple[tuple[int, str, bytes], float]:
    """Runs the pipeline, then checks every quote once more; one that fails refuses the whole answer. Also how many
    seconds the answer may be remembered (_keep_seconds, 17 Oct 2026), or 0 when it isn't whole: something in it was
    left out because its live check would have waited (13 Oct 2026), or since 14 Oct 2026 it is an answer on-demand
    reading is about to change (engine/on_demand.py: a request queued for reading, or one whose queue couldn't be
    read): such an answer is worked out again next time. `deadline` (3 Nov 2026): when its live checks must stop waiting
    for Reddit, on _clock (_TimedChecker); a check not made in time is a check that would have waited, so such an answer
    isn't remembered either. Raises AnswerCutShort when its picks could not be checked in time. `finish_by` (1 Dec
    2026): how long the picks' checks may go on past the deadline while nobody else waits (_TimedChecker)."""
    with_profiles = {} if profiles is None else {"profiles": profiles}
    if region != DEFAULT_REGION:  # the UK is asked exactly as before (24 Oct 2026)
        with_profiles["region"] = region
    timed = _TimedChecker(live, deadline, finish_by) if live is not None else None
    if timed is not None:
        with_profiles["live_checker"] = timed
    started = time.perf_counter()
    result = answer_request(request, library_dir, **with_profiles)
    reading = on_demand.after_answer(result) if on_demand is not None else None
    if reading is not None and reading.again:  # threads read on demand have just come in: answered with them
        # (the lock is held here) the answers they can alter are worked out again with them too
        _forget_answers_after_a_change(library_dir)
        result = answer_request(request, library_dir, **with_profiles)
        reading = on_demand.after_answer(result)
    timing = {"total_s": round(time.perf_counter() - started, 2), "reddit_s": round(timed.waited(), 2) if timed else 0.0,
              "checks": timed.checks if timed else 0, "put_off": result.live_put_off}
    if result.skipped_files:  # a broken library file was left out of the answer (11 Oct 2026): say so where it runs
        print(f"Library files left out ({len(result.skipped_files)} problem(s)); first: {result.skipped_files[0]}",
              file=sys.stderr)
    if result.answer is not None:
        problems = unverified_claims(result.answer, result.bodies)
        if problems:  # the problems name comments, never the failed quote's words
            asked = "a request" if quiet else repr(request)
            print(f"Refused the answer to {asked}:", *problems, sep="\n  - ", file=sys.stderr)
            return _error(500, REFUSED), ANSWER_KEEP_HOURS * 3600.0
        if read_ahead is not None:  # its comments read again first (17 Oct 2026): links only, in memory only
            read_ahead.shown(quote.url for quote in quotes_to_check(result.answer))
    extra = {"on_demand": reading.state} if reading is not None and reading.state is not None else {}
    whole = result.live_put_off == 0 and (reading is None or reading.remember)
    return (200, JSON, _json_bytes(answer_json(result, region) | {"timing": timing} | extra)), (_keep_seconds(result) if whole
                                                                                         else 0.0)


def _keep_seconds(result: PipelineResult) -> float:
    """How long an answer may be remembered, in seconds (17 Oct 2026, the converge round): ANSWER_KEEP_HOURS at most,
    and never past the moment its oldest shown quote's check turns CACHE_MAX_AGE_HOURS old, since a quote is shown only
    with a passing live check from the last 48 hours and the checks an answer finds may have been made up to 48 hours
    before it, ahead of time (engine/read_ahead.py). Every quote the live check had to pass counts (engine.answer.
    quotes_to_check: a summary's cited comments too). 0 when one of their checks can't be found any more: nothing then
    says how old it is, so the answer is worked out again next time. Without a live checker (this computer's own
    server, the tests) nothing is checked live: ANSWER_KEEP_HOURS, as before."""
    keep = ANSWER_KEEP_HOURS * 3600.0
    if live is None or result.answer is None:
        return keep
    now, lasts = live.now(), timedelta(hours=CACHE_MAX_AGE_HOURS)
    for url in dict.fromkeys(quote.url for quote in quotes_to_check(result.answer)):
        checked = live.checked_at(url)
        if checked is None:
            return 0.0
        keep = min(keep, (checked + lasts - now).total_seconds())
    return max(keep, 0.0)


def _report_failure(quiet: bool) -> None:
    """An engine failure, in the server's window: the whole traceback locally; on the public site only where it happened
    and what kind of error it was, since an error's own message can quote the request."""
    if not quiet:
        traceback.print_exc()
        return
    kind, _, trace = sys.exc_info()
    frames = traceback.extract_tb(trace) if trace else []
    where = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    print(f"The engine failed on a request ({kind.__name__ if kind else 'unknown error'}{where}).", file=sys.stderr)


def answer_json(result: PipelineResult, region: str = DEFAULT_REGION) -> dict:
    """The pipeline's result in the shape the page (and the later website) reads: see the top of this file. For a region
    other than the UK (24 Oct 2026) the answer also says which: "region" (the UK's answer is exactly as it was)."""
    query = result.query
    brand_names = result.brand_or_line_names_left_out
    return ({"region": region} if region != DEFAULT_REGION else {}) | {
        "query": {"status": query.status, "category": query.category, "product_type": query.product_type,
                  "question": query.question, "message": query.message,
                  "ingredients": list(query.constraints.ingredients), "ingredient_led": query.ingredient_led,
                  "forms": list(query.constraints.forms), "department": query.department}
                 | ({"suggestions": [PRODUCT_TYPE_SHOWN.get(kind, kind) for kind in query.suggestions]}
                    if DID_YOU_MEAN_BUTTONS and query.suggestions else {}),
        "answer": answer_to_dict(result.answer) if result.answer is not None else None,
        "threads_used": list(result.threads_used),
        # Names, a few of them for the page's footnote to give as examples (Noemi asked what its numbers count, 12 Oct
        # 2026): products of another type, brand or line names left out, and brand or line names ranked as lines.
        "left_out": {"other_type": len(result.left_out_as_other_type),
                     "other_type_names": result.left_out_as_other_type[:LEFT_OUT_NAMES_SHOWN],
                     "loose": len(brand_names), "loose_names": brand_names[:LEFT_OUT_NAMES_SHOWN],
                     "ranked_as_lines": len(result.ranked_as_lines),
                     "over_budget": len(result.left_out_over_budget),
                     "unavailable": len(result.left_out_unavailable),
                     # Named (Noemi, 15 Oct 2026: a discontinued model is left out and named), a few of them.
                     "unavailable_names": list(dict.fromkeys(result.left_out_unavailable))[:LEFT_OUT_NAMES_SHOWN],
                     "not_suited": len(result.left_out_not_suited),
                     "no_ingredient": len(result.left_out_no_ingredient),
                     "by_form": len(result.left_out_by_form),
                     "rinse_off": sum(item.rinse_off for item in result.left_out_by_form)},
        # How much the answer read (Noemi, 12 Oct 2026): the threads used, the extracted threads saved about the product,
        # and the comments the AI read in the threads used; and since 13 Oct 2026 (Noemi's testing: the page's line
        # about it confused her) whether the first threads gave too few picks, so more were read.
        "reading": {"threads": len(result.threads_used), "threads_saved": result.threads_available,
                    "comments": result.comments_read, "read_more": result.read_more},
    }


def clear_answer_cache() -> None:
    """Forgets every remembered answer (the tests use it; restarting the server does the same)."""
    with _answers_lock:
        _answers.clear()
    _answers_through.clear()
    _footprints.clear()


# --- The library changed: which remembered answers can it alter? (F2, library-in-place, 1 Dec 2026) ---
# Threads read on demand coming into the library, or going out of it, used to make the site forget every remembered answer
# (and read its library again, and make its name index again). Now the library is brought up to date in place
# (engine.library_cache), told what changed (changes_since), and the site forgets only the answers the change can alter.
# An answer, as the site worked it out, is a function of its request's module 1 reading (not of the library), of the
# threads retrieval offers it, of those threads' own extractions, and, through what the library names of each brand's
# products (module 4's LibraryRanges, kept by category), of the names the library holds in the categories the answer's
# mentions are in. So a remembered answer is kept only when, for every thread whose files came or went:
#  1. the answer didn't use the thread;
#  2. the thread isn't one retrieval could offer the request: not in the request's category, or, in it, the thread's
#     title, post and comments name nothing of the request's product type (sources.relevance is 0: the same test that
#     decides which threads are candidates; an ingredient-led request, or one without a type, takes any thread of its
#     category, and so, since FX1 of 1 Dec 2026, does a request naming active ingredients, since retrieval also offers it
#     a thread of its category that talks about them, whatever type the thread names);
#  3. none of the thread's mentions (the extraction that came or went) is in a category (pipeline._category_of) that a
#     mention of the answer's own threads is in.
# Rule 3 is the coarse one: the library's ranges are asked by name, and whether a name is generic or a brand's range can
# turn on a name the answer never shows (a maker written alone elsewhere), so the sure rule is by category. An answer
# that is not a clear request's (module 1 asked a question or said no) never reads the library: kept. Anything that can't
# be told (an answer that isn't JSON, a change that isn't known, a library read in full since) is forgotten, as it was.

# Where each folder's remembered answers are right for the library: the number of the last change of its kept library
# (engine.library_cache.serial) that has been dealt with.
_answers_through: dict[str, int] = {}
# What an answer says that decides whether a change can alter it, kept for the answers still remembered, by their key:
# (the answer's length, its hash, (category, product type, ingredient led, the active ingredients asked for, the ids of
# the threads it used)). Not the answer itself: an answer let go of for its size must not be held here.
_footprints: dict[tuple, tuple[int, int, tuple]] = {}


def _footprint(key: tuple, body: bytes) -> tuple | None:
    """What the answer in `body`, remembered under `key`, depends on, or None when it can't be told. ("none",) for an
    answer that never read the library (module 1 asked a question or said no)."""
    found = _footprints.get(key)
    if found is not None and found[:2] == (len(body), hash(body)):
        return found[2]
    try:
        data = json.loads(body)
        query = data["query"]
        if query["status"] != "ok":
            footprint: tuple | None = ("none",)
        else:
            footprint = (query["category"], query["product_type"], bool(query["ingredient_led"]),
                         tuple(query["ingredients"] or ()), frozenset(data.get("threads_used") or ()))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    _footprints[key] = (len(body), hash(body), footprint)
    return footprint


@dataclass
class _WhatChanged:
    """What the changes since the answers were last right (library_cache.changes_since) come to, for answers to be asked
    against: the ids of the threads whose files came or went, those threads (the new object, or the old one of a thread
    that went), and the categories of every mention in the extractions that came or went."""

    folder: str
    ids: frozenset
    threads: list
    categories: frozenset
    kept: object  # the library as it is now
    relevant: dict  # (thread id, product type) -> whether retrieval could offer the thread to a request for the type
    categories_of_thread: dict  # thread id -> the categories of its mentions in the library now
    readable_of: dict  # thread id -> the changed thread without its unusable comments, made once (FX1, 1 Dec 2026)

    @classmethod
    def of(cls, folder: str, changes: list, kept) -> "_WhatChanged":
        threads = {thread.id: thread for change in changes for thread in change.threads}
        categories = frozenset(_category_of(m) for change in changes for results in (change.checked_in, change.checked_out)
                               for result in results.values() for m in result.kept)
        return cls(folder, frozenset().union(*(change.ids for change in changes)), list(threads.values()), categories, kept,
                   {}, {}, {})

    def readable(self, thread):
        """The changed thread as retrieval reads it (sources.without_unusable_comments: a copy), made once for every
        type asked, not once per type (FX1, 1 Dec 2026)."""
        found = self.readable_of.get(thread.id)
        if found is None:
            found = self.readable_of[thread.id] = without_unusable_comments(thread)
        return found

    def categories_in(self, thread_id: str) -> frozenset:
        found = self.categories_of_thread.get(thread_id)
        if found is None:
            result = self.kept.checked.get(thread_id)
            found = self.categories_of_thread[thread_id] = frozenset(
                _category_of(m) for m in result.kept) if result is not None else frozenset()
        return found


def _library_change_alters(key: tuple, response: tuple, changed: _WhatChanged) -> bool:
    """Whether an answer remembered under `key` can differ after the changes (the notes above). The cheap rules first,
    3 and then 1, set lookups that decide most answers; rule 2, which reads the changed threads, last (FX1, 1 Dec 2026:
    it had taken seconds on the ping and inside a visitor's answer for answers rule 3 decides at once)."""
    if not _is_in_folder(key, changed.folder):
        return False  # another library's answer
    status, _, body = response
    footprint = _footprint(key, body) if status == 200 else None
    if footprint is None:
        return True
    if footprint == ("none",):
        return False
    category, product_type, ingredient_led, ingredients, used = footprint
    if any(not changed.categories.isdisjoint(changed.categories_in(thread_id)) for thread_id in used):  # rule 3
        return True
    if used & changed.ids:  # rule 1
        return True
    for thread in changed.threads:  # rule 2
        if thread.category != category:
            continue
        if ingredient_led or ingredients or not product_type:  # retrieval may offer it on the ingredient (FX1)
            return True
        asked = (thread.id, product_type)
        if asked not in changed.relevant:
            changed.relevant[asked] = relevance(changed.readable(thread), product_type) > 0
        if changed.relevant[asked]:
            return True
    return False


def _forget_answers_after_a_change(library_dir: Path | None) -> int | None:
    """Threads read on demand came into the library folder or went out of it (or may have): the kept library is brought
    up to date in place and the remembered answers its change can alter are forgotten, and no others (the notes above);
    how many. Every answer of the folder when the change can't be told (the library would be read in full, a change was let
    go of, a kept library isn't there to ask), and every answer when the folder isn't known (None): what was always
    done. Never reads the library in full: that is left to the next answer, which finds the files changed."""
    if library_dir is None:
        _answers.clear()
        return None
    threads = Path(library_dir) / "threads"
    folder = str(threads.parent.resolve())
    try:
        kept = library_cache.refresh(threads)
        now = library_cache.serial(threads)
        through = _answers_through.get(folder, 0)
        changes = library_cache.changes_since(threads, through) if kept is not None and through <= now else None
        if changes is None:
            _answers_through[folder] = now
            return _answers.forget_if(lambda key, response: _is_in_folder(key, folder))
        _answers_through[folder] = max([through] + [change.serial for change in changes])
        if not changes:
            return 0
        changed = _WhatChanged.of(folder, changes, kept)
        gone = _answers.forget_if(lambda key, response: _library_change_alters(key, response, changed))
        library_cache.release(threads, _answers_through[folder])  # the changes' threads are let go of
        # A footprint is kept only while its answer is. Looked at as a copy, taken at once, and let go of only if still
        # there (FX1, 1 Dec 2026): another look (the ping, a page following its reading, an answer's) may add or let go
        # of one meanwhile, and a look that failed for it forgot every answer.
        for key in [key for key in list(_footprints) if key not in _answers]:
            _footprints.pop(key, None)
        return gone
    except Exception:  # whatever went wrong, nothing is trusted: every answer is forgotten, as before
        _answers.clear()
        return None


def _is_in_folder(key: tuple, folder: str) -> bool:
    try:
        return Path(key[1]).resolve() == Path(folder)
    except OSError:
        return True


def _error(status: int, error: tuple[str, str], **details) -> tuple[int, str, bytes]:
    """An error response: {"error": its words, with any details filled in, "code": its code}."""
    code, message = error
    return status, JSON, _json_bytes({"error": message.format(**details), "code": code})


def _json_bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


# --- Feedback: one POST request in, one response out (11 Oct 2026) ---

def handle_feedback(content_type: str | None, content_length: str | None, read) -> tuple[int, str, bytes]:
    """POST /api/feedback, once the request is known to come from this site's own page: the record, checked
    (engine.feedback.parse_record) and kept in `store`; or an error. `read(n)` reads the body, and is called only once
    the body is known to be JSON of a sensible size, so an oversized one is never read.

    Only JSON is taken: a form on another website can send nothing else without the browser first asking this server
    for leave, which it never gives.
    """
    data, refused = _json_body(content_type, content_length, read, FEEDBACK_MAX_BODY_BYTES, _FEEDBACK_BODY)
    if refused is not None:
        return refused
    try:
        record = feedback.parse_record(data)
    except feedback.FeedbackError as error:
        return _error(400, BAD_FEEDBACK, reason=str(error))
    if store is None:
        return _error(503, FEEDBACK_UNAVAILABLE)
    try:
        store.add(record)
    except Exception as error:  # too much waiting to be uploaded, or a full disk: the record's words are never logged
        print(f"Feedback not kept ({type(error).__name__}).", file=sys.stderr)
        return _error(503, FEEDBACK_UNAVAILABLE)
    return 200, JSON, _json_bytes({"saved": True})


# --- The pairwise test: its page and its answers (Noemi, 20 Oct 2026) ---

def test_page_response(library_dir: Path) -> tuple[int, str, bytes]:
    """GET /test: the page with a new deck for this visit, or, while the cards are missing or break a rule, the same page
    saying the test has closed (503). The server's window says why, once; a visitor is never told."""
    global _closed_said
    cards = pair_test.cards_in(library_dir)
    if cards is None:
        why = pair_test.why_closed(library_dir)
        if why != _closed_said:
            _closed_said = why
            print(f"The pairwise test (/test) is closed: {why}", file=sys.stderr, flush=True)
        return 503, HTML, test_page(None)
    visit = pair_test.new_visit(cards, _deck_random)
    return 200, HTML, test_page(pair_test.public_deck(pair_test.deck_for(cards, visit, _deck_key)), visit)


def test_page(deck: list[dict] | None, visit: str | None = None) -> bytes:
    """The pairwise test's page (engine/templates/test.html) with this visit's deck (pair_test.public_deck: no rival, no
    side) and its id in it; `deck` None: the page that says the test has closed. The same page for the local and the
    public site: it counts nobody and loads nothing."""
    settings = {"deck": deck or [], "session": visit, "whyMax": PAIR_TEST_MAX_WHY_CHARS, "closed": deck is None}
    template = TEST_TEMPLATE.read_text(encoding="utf-8")
    return template.replace("{{SETTINGS}}", _script_json(settings)).encode("utf-8")


def handle_test_response(content_type: str | None, content_length: str | None, read,
                         library_dir: Path = DEFAULT_LIBRARY_DIR) -> tuple[int, str, bytes]:
    """POST /api/test-response, once the request is known to come from this site's own page: one answer of the pairwise
    test, checked as feedback is (the same JSON-only, size and wording rules; engine.feedback.parse_pair), for a question
    the visit was asked, and kept in `store` as the kind "blind_pair" with the rival and the side the server works out
    from the visit's id (pair_test.sides_of); or an error. Only {"saved": true} comes back: nothing of the answer, least
    of all which side was ours."""
    data, refused = _json_body(content_type, content_length, read, FEEDBACK_MAX_BODY_BYTES, _FEEDBACK_BODY)
    if refused is not None:
        return refused
    cards = pair_test.cards_in(library_dir)
    if cards is None:
        return _error(503, TEST_CLOSED)
    try:
        record = feedback.parse_pair(data, lambda visit, question: pair_test.sides_of(cards, visit, question, _deck_key))
    except feedback.FeedbackError as error:
        return _error(400, BAD_FEEDBACK, reason=str(error))
    if store is None:
        return _error(503, FEEDBACK_UNAVAILABLE)
    try:
        store.add(record)
    except Exception as error:  # too much waiting to be uploaded, or a full disk: the record's words are never logged
        print(f"Test answer not kept ({type(error).__name__}).", file=sys.stderr)
        return _error(503, FEEDBACK_UNAVAILABLE)
    return 200, JSON, _json_bytes({"saved": True})


# The words of each POST route's refusals of a body (16 Oct 2026: the answer's route takes a body too).
_FEEDBACK_BODY = {"not_json": NOT_JSON, "length_required": NO_LENGTH, "too_large": TOO_LARGE, "bad_json": BAD_JSON}
_ANSWER_BODY = {"not_json": ANSWER_NOT_JSON, "length_required": ANSWER_NO_LENGTH, "too_large": ANSWER_TOO_LARGE,
                "bad_json": ANSWER_BAD_JSON}


def _json_body(content_type: str | None, content_length: str | None, read, limit: int,
               words: dict[str, tuple[str, str]]) -> tuple[object, tuple[int, str, bytes] | None]:
    """A POST's body as one JSON value, and None; or None and the error to send (in the route's `words`). The body is
    read (`read(n)`) only once it is known to be JSON of at most `limit` bytes, so an oversized one is never read."""
    if (content_type or "").split(";")[0].strip().lower() != "application/json":
        return None, _error(415, words["not_json"])
    if content_length is None:
        return None, _error(411, words["length_required"])
    if not re.fullmatch(r"[0-9]{1,9}", content_length.strip()):
        return None, _error(400, BAD_LENGTH)
    size = int(content_length)
    if size > limit:
        return None, _error(413, words["too_large"], limit=limit)
    try:
        return json.loads(read(size).decode("utf-8"), object_pairs_hook=_no_repeated_names), None
    except (ValueError, RecursionError):  # not UTF-8, not JSON, a name given twice, or nested too deep to read
        return None, _error(400, words["bad_json"])


# --- Asking for an answer: one POST request in, one response out (16 Oct 2026) ---

def handle_answer(content_type: str | None, content_length: str | None, read, library_dir: Path = DEFAULT_LIBRARY_DIR,
                  site: Site = LOCAL) -> tuple[int, str, bytes]:
    """POST /api/answer (Noemi's decision 5 of 16 Oct 2026): the answer to the request in the JSON body, {"request":
    "..."}, exactly as GET /api/answer?q=<request> gave it until then; or an error. The request travels in the body
    because Google Cloud Run's request log keeps every address the site is asked (with the visitor's IP address and
    browser, for 30 days) and never a body: what people type is in no log. `read(n)` reads the body, and is called only
    once it is known to be JSON of a sensible size. Other names in the object are ignored, and a body without "request"
    is an empty request (as an address without q= was)."""
    arrived = _clock()  # the deadline counts from here (3 Nov 2026)
    data, refused = _json_body(content_type, content_length, read, ANSWER_MAX_BODY_BYTES, _ANSWER_BODY)
    if refused is not None:
        return refused
    request = data.get("request", "") if isinstance(data, dict) else None
    if not isinstance(request, str):
        return _error(400, BAD_ANSWER_BODY)
    region = _region_in(data)
    if region is None:
        return _error(400, BAD_REGION)
    # The public site is guarded against a rush (3 Nov 2026): the cap on its queue and the deadline. Local mode, one
    # visitor with no Hosting in front, waits as it always did.
    return answer_response(request, Path(library_dir), quiet=site.public, region=region, guarded=site.public,
                           arrived=arrived)


def handle_reading(content_type: str | None, content_length: str | None, read,
                   library_dir: Path = DEFAULT_LIBRARY_DIR) -> tuple[int, str, bytes]:
    """POST /api/reading (E10 read-while-you-wait, 1 Dec 2026): how the reading of a request goes, for the page while
    its visitor waits. The body is an answer's, {"request": "..."}, the request as the answer was asked (never in the
    address, as answers since 16 Oct 2026; other names are ignored). The reply is engine.on_demand.SiteReader.follow's:
    the reading's state and sentence and, for a quick first read, its stage. At "ready" the page asks for the answer
    again; when threads have just come into the library folder, the stage says "loading" until the answer can read them
    (_take_in_reading). 404 not_reading without on-demand reading."""
    if on_demand is None:
        return _error(404, NOT_READING)
    data, refused = _json_body(content_type, content_length, read, ANSWER_MAX_BODY_BYTES, _ANSWER_BODY)
    if refused is not None:
        return refused
    request = data.get("request") if isinstance(data, dict) else None
    if not isinstance(request, str) or not request.strip():
        return _error(400, BAD_READING_BODY)
    from engine.on_demand import quick_progress

    state = dict(on_demand.follow(request))
    if state.get("state") == "unreachable":  # the queue can't be read just now: a moment without a reply, as busy
        return _error(503, READING_UNREACHABLE)
    written = state.pop("written", 0) or 0  # for this server only: never sent
    if state.get("stage") == "ready" and not _take_in_reading(written):
        state.update(stage="loading", **quick_progress("loading"))
    return 200, JSON, _json_bytes(state)


def _take_in_reading(written: int) -> bool:
    """Whether the page may ask for its answer now that threads read on demand are in the library folder (E10, 1 Dec
    2026). Threads written just now (`written`): every remembered answer is forgotten (as reload_on_demand_if_due forgets
    them), and not yet: the page is told "loading", so it shows its answer being drawn, and looks again. A look within
    RECENT_SECONDS of the write is told the same, since a library read so soon after a write isn't kept (engine.
    library_cache) and the answer would read it twice. Then it may: the answer the page asks for is worked out by the
    answer's own job (_answer_in_time: one at a time, replied to by its reply time with the answer or "checking", the
    page asking again by itself), which reads the library again with the threads. The first answer of a kind after that
    is the slow one (its category's retrieval and module 4's name index are made again: F1 measured about two minutes
    on the live site), so it is worked out there, never here: following a reading never reads the library or takes the
    answers' turn, and a page hears how its reading goes at once, whoever is being answered."""
    global _reading_due
    from engine import library_cache

    if written:
        _reading_due = _clock()
        _forget_answers_after_a_change(getattr(on_demand, "library_dir", None))
        return False
    if _reading_due is not None and _clock() - _reading_due < library_cache.RECENT_SECONDS + 0.5:
        return False
    _reading_due = None
    return True


def _region_in(body: dict) -> str | None:
    """The region a body asks for (24 Oct 2026): "uk", "us" or "elsewhere" in any capitals and spaces; the UK when it has
    none (no "region", or null); None for anything else."""
    region = body.get("region")
    if region is None:
        return DEFAULT_REGION
    region = region.strip().lower() if isinstance(region, str) else None
    return region if region in REGIONS else None


def _no_repeated_names(pairs: list[tuple[str, object]]) -> dict:
    """A JSON object as a dict, refusing one that gives the same name twice (which of the two would count?)."""
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError("a name appears twice")
    return dict(pairs)


def from_this_site(origin: str | None, referer: str | None, accepts) -> bool:
    """Whether a POST comes from this site's own page: the Origin header the browser adds (or, when it sends none, the
    Referer) names a host this server takes requests for (`accepts(host)`, the same test as for the Host header). A page
    on another website can't make a browser send ours; a request that names no page at all is refused too."""
    source = origin if origin is not None else referer
    if not source or source == "null":
        return False
    return accepts(urlsplit(source).netloc)


# --- Public mode: hosts, visitors and rate limits (11 Oct 2026) ---

_HOST_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*")


def host_name(value: str) -> str:
    """The host name in a Host header or in an address: lowercased, without its port or a final dot."""
    value = value.strip().lower()
    if value.startswith("["):  # an IPv6 address, "[::1]:7860"
        return value.split("]")[0] + "]"
    if value.count(":") == 1:
        value = value.split(":")[0]
    return value.rstrip(".")


def allowed_hosts(value: str) -> tuple[str, ...]:
    """The host names in CREDIBLE_RECS_ALLOWED_HOSTS, read kindly: lowercased, without a port, and taken from a whole
    address if one is pasted in ("https://noemi-credible-recs.hf.space/"). Raises ValueError for an entry that names no
    host, such as "*" or "*.hf.space": every host must be named."""
    hosts = []
    for entry in value.split(","):
        entry = entry.strip()
        if not entry:
            continue
        name = host_name(urlsplit(entry).netloc if "//" in entry else entry)
        if not _HOST_NAME.fullmatch(name):
            raise ValueError(f"{entry!r} isn't a host name (such as noemi-credible-recs.hf.space).")
        hosts.append(name)
    return tuple(dict.fromkeys(hosts))


# Google's own front ends (2 Nov 2026): the addresses Firebase Hosting reaches Cloud Run from, written last in
# X-Forwarded-For after the visitor's own (seen from 74.125.0.0/16, 66.102.0.0/20 and 192.178.0.0/15). Google's
# long-standing blocks for its own services, from its published list (www.gstatic.com/ipranges/goog.json, less the
# Google Cloud customers' ranges in cloud.json, 2 Nov 2026): nobody can rent a server at one of them.
GOOGLE_FRONT_ENDS = tuple(ipaddress.ip_network(block) for block in (
    "64.233.160.0/19", "66.102.0.0/20", "66.249.64.0/19", "72.14.192.0/18", "74.125.0.0/16", "108.177.0.0/17",
    "142.250.0.0/15", "172.217.0.0/16", "172.253.0.0/16", "173.194.0.0/16", "192.178.0.0/15", "209.85.128.0/17",
    "216.58.192.0/19", "216.239.32.0/19", "2001:4860::/32", "2404:6800::/32", "2607:f8b0::/32", "2800:3f0::/32",
    "2a00:1450::/32", "2c0f:fb50::/32"))


def client_address(forwarded_for: str | None, socket_address: str) -> str:
    """Who a request comes from, for the rate limit only (public mode): the last public address in X-Forwarded-For,
    the one the Space's proxy, or Cloud Run's front end, adds (a visitor can write made-up addresses into the header,
    but only in front of it, so the first one could change on every request and get round the limit); proxies' own
    private addresses are skipped. Since 2 Nov 2026 the site's own domain reaches Cloud Run through Firebase Hosting,
    which writes the visitor's address and is then named last itself, from one of Google's own front ends
    (GOOGLE_FRONT_ENDS): that one hop is skipped too, never more, and only when a public address comes before it.
    Hosting drops whatever X-Forwarded-For a visitor sends, and one reaching Cloud Run directly is named last by
    Cloud Run's front end, so neither can pass for Hosting. With no public address, the first entry, else the
    connection's own address. Cut to 100 characters, so a made-up header can't fill memory. Held in memory only:
    never stored, never logged."""
    entries = [entry.strip()[:100] for entry in (forwarded_for or "")[:2000].split(",")]
    public = []
    for entry in reversed(entries):
        try:
            address = ipaddress.ip_address(entry)
        except ValueError:
            continue
        if address.is_global:
            public.append((entry, address))
            if len(public) == 2:
                break
    if public:
        (last, address), before = public[0], public[1:]
        if before and any(address in block for block in GOOGLE_FRONT_ENDS):
            return before[0][0]
        return last
    return next((entry for entry in entries if entry), "") or socket_address

class RateLimiter:
    """At most `limit` requests from each visitor in any `window` seconds (a sliding window). Kept in memory only, and
    only for the `max_clients` visitors seen most recently, so a flood of made-up addresses can't fill memory."""

    def __init__(self, limit: int, window: float, clock=time.monotonic, max_clients: int = MAX_TRACKED_CLIENTS):
        self.limit = limit
        self.window = window
        self._clock = clock
        self._max_clients = max_clients
        self._seen: OrderedDict[str, deque[float]] = OrderedDict()  # visitor: their requests' times, least recent first
        self._lock = threading.Lock()

    def wait(self, client: str) -> int:
        """0 when this request may go ahead (it is counted); otherwise the whole seconds until it may (it isn't)."""
        now = self._clock()
        with self._lock:
            times = self._seen.get(client)
            if times is None:
                times = self._seen[client] = deque()
                if len(self._seen) > self._max_clients:
                    self._seen.popitem(last=False)  # forget the visitor seen least recently
            else:
                self._seen.move_to_end(client)
            while times and now - times[0] >= self.window:
                times.popleft()
            if len(times) >= self.limit:
                return max(1, math.ceil(self.window - (now - times[0])))
            times.append(now)
            return 0

    def __len__(self) -> int:
        return len(self._seen)


def site_from_env(environ, public: bool) -> tuple[Site | None, list[str]]:
    """The site the command line asks for, from the environment, and any problems in plain words. A public site with no
    usable CREDIBLE_RECS_ALLOWED_HOSTS is None: it must not start. A CREDIBLE_RECS_GOATCOUNTER that isn't a code leaves
    visit counting off, with a warning (the site is more use running than not)."""
    problems = []
    hosts: tuple[str, ...] = ()
    if public:
        try:
            hosts = allowed_hosts(environ.get(ALLOWED_HOSTS_VAR, ""))
        except ValueError as error:
            problems.append(f"Not starting: {ALLOWED_HOSTS_VAR} has {error}")
        if not hosts and not problems:
            problems.append(f"Not starting: the public site needs {ALLOWED_HOSTS_VAR}, the host names it answers for, "
                            "comma-separated (such as noemi-credible-recs.hf.space).")
    setting = environ.get(GOATCOUNTER_VAR, "")
    code = goatcounter_code(setting)
    if setting.strip() and code is None:
        problems.append(f"{GOATCOUNTER_VAR} isn't a GoatCounter code (letters, digits and hyphens only, such as "
                        "credible-recs), so visits aren't counted.")
    if public and not hosts:
        return None, problems
    return Site(public=public, hosts=hosts, goatcounter=code), problems


# --- Visit counts: GoatCounter (11 Oct 2026) ---

_GOATCOUNTER_CODE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def goatcounter_code(value: str | None) -> str | None:
    """Noemi's GoatCounter site code ("credible-recs" counts at credible-recs.goatcounter.com), if `value` is one:
    letters, digits and hyphens only. It goes into the page's script address, so nothing else may get in. None when
    unset or not a code."""
    code = (value or "").strip().lower()
    return code if _GOATCOUNTER_CODE.fullmatch(code) else None


def counter_script(code: str | None) -> str:
    """GoatCounter's standard script for the site `code`, or "" when visits aren't counted. Two small changes to the
    snippet GoatCounter suggests: the script's address says https (GoatCounter's own "//gc.zgo.at/count.js" would be
    fetched over plain http on an http page, which the security policy refuses), and its one setting, allow_frame, lets
    it count visits made through the Space's page on huggingface.co, which shows the site in a frame (GoatCounter skips
    framed pages otherwise)."""
    code = goatcounter_code(code)
    if code is None:
        return ""
    return (f'<script data-goatcounter="https://{html.escape(code)}.goatcounter.com/count" '
            f"""data-goatcounter-settings='{{"allow_frame": true}}' async src="{GOATCOUNTER_SCRIPT}/count.js"></script>""")


def security_headers(site: Site = LOCAL, page: bool = True) -> dict[str, str]:
    """The headers sent with every response: exactly HEADERS in local mode without visit counts and without makers'
    images. Counting lets in GoatCounter's script and its counting address, and nothing else; the public site may also
    be shown inside the Space's page on huggingface.co. Since 15 Oct 2026 (Noemi's decision 2 of the late afternoon:
    a small image from each pick's maker's page) a page's images may come from the hosts of the images
    data/product_pages.json lists, over https, and from nowhere else: no other host, no data: or other scheme
    (makers_image_sources). `page`: False for a response that isn't a page (the API's JSON), which loads no image, so
    the list of hosts, a few kilobytes as research grows, isn't sent with it."""
    makers = makers_image_sources() if page else ()
    if not site.public and site.goatcounter is None and not makers:
        return dict(HEADERS)
    scripts, connections, images = "'unsafe-inline'", "'self'", list(makers)
    if site.goatcounter is not None:
        counter = f"https://{site.goatcounter}.goatcounter.com"
        scripts += f" {GOATCOUNTER_SCRIPT}"
        connections += f" {counter}"
        images.insert(0, counter)  # GoatCounter's fallback when a browser won't send its count another way
    images = f"img-src {' '.join(images)}; " if images else ""
    frames = HUGGING_FACE if site.public else "'none'"
    policy = (f"default-src 'none'; script-src {scripts}; style-src 'unsafe-inline'; {images}connect-src {connections}; "
              f"form-action 'self'; base-uri 'none'; frame-ancestors {frames}")
    return {**HEADERS, "Content-Security-Policy": policy}


def makers_image_sources() -> tuple[str, ...]:
    """The origins of the makers' images answers may show (engine.product_pages.image_sources): "https://<host>" each.
    None when the list can't be read: answers can't show its images then either, and the page still works."""
    try:
        return image_sources(load_product_pages())
    except ProductPagesError:
        return ()


def cache_control(site: Site, path: str, status: int) -> str:
    """The Cache-Control header of one GET response (3 Nov 2026): PAGE_CACHE_CONTROL for the search page and the How page,
    answered 200 by the public site; no-store for everything else, including those two when they fail and in local
    mode. The one place that decides what a browser or a CDN may keep."""
    if site.public and status == 200 and path in CACHED_PAGES:
        return PAGE_CACHE_CONTROL
    return NO_STORE


# --- The page ---

def search_page(site: Site = LOCAL) -> bytes:
    """The search page: the template, with the answer's own headings, the example requests, the length limits and the
    site's settings filled in, and GoatCounter's script when visits are counted."""
    settings = {"wording": answer_wording(), "examples": example_requests(), "maxChars": WEB_MAX_REQUEST_CHARS,
                "maxCommentChars": FEEDBACK_MAX_COMMENT_CHARS, "counting": site.goatcounter is not None,
                "public": site.public,
                "picksShown": PICKS_SHOWN,  # the reading strip's "why not all?" (13 Oct 2026)
                "regions": list(REGIONS),  # the region control's choices, UK first (24 Oct 2026)
                "readingPollSeconds": QUICK_READ_POLL_SECONDS}  # how often a page follows a reading (E10, 1 Dec 2026)
    template = PAGE_TEMPLATE.read_text(encoding="utf-8")
    page = template.replace("{{COUNTER}}", counter_script(site.goatcounter))  # first: the settings could hold any text
    return page.replace("{{SETTINGS}}", _script_json(settings)).encode("utf-8")


def answer_wording() -> dict[str, str]:
    """The answer's headings and fixed sentences (engine/answer.py), so the page uses exactly the same words."""
    return {
        "title": wording.TITLE,  # "Top picks: {product_type}"
        "title_any": wording.TITLE_ANY,
        "support_label": wording.SUPPORT_LABEL,
        "quotes_heading": wording.QUOTES_HEADING,
        "downsides_heading": wording.DOWNSIDES_HEADING,
        "no_downsides": wording.NO_DOWNSIDES,
        "breakdown_heading": wording.BREAKDOWN_HEADING,
        "look_for_heading": wording.LOOK_FOR_HEADING,
        # The two kinds of advice under it (13 Oct 2026, the redesign marks each with its own sign): "Look for", "Avoid".
        "look_for_advice": wording.LOOK_FOR,
        "avoid_advice": wording.AVOID,
        "skip_heading": wording.SKIP_HEADING,
        "link_text": wording.LINK_TEXT,
        "price_label": wording.PRICE_LABEL,  # "Price"
        "price_link_text": wording.PRICE_LINK_TEXT,
        "care_heading": wording.CARE_HEADING,  # "How to take care of it" (care tips; renamed by Noemi on 11 Oct 2026)
        # The note at the end with the tips about the kind of product (Noemi, 11 Oct 2026), and its wording without one.
        "care_note_heading": wording.CARE_NOTE_HEADING,
        "care_note_heading_any": wording.CARE_NOTE_HEADING_ANY,
        "brand_model": BRAND_PICK_MODEL,  # "Most named model: {model}" (brand picks, 10 Oct 2026)
        # The breakdown's line about the request's needs (9 Oct 2026), with {recommends} and {warnings} for the page.
        "breakdown_needs": wording.breakdown_needs_line("{recommends}", "{warnings}"),
        # Swear words the page masks on display (Noemi, 12 Oct 2026): the same list as the text answer's.
        "masked_words": list(wording.MASKED_WORDS),
        # "Also worth a look" (Noemi, 13 Oct 2026); the note under it comes with each answer ("worth_note").
        "worth_heading": wording.WORTH_HEADING,
        # The tag of an item there that meets the picks bar but ranks below the top 3 (Noemi's decision 4, 15 Oct 2026).
        "meets_bar": wording.MEETS_BAR,
        # Its tag instead when it is a hair product in a face-makeup answer, never a pick (6 Nov 2026).
        "hair_product": wording.HAIR_PRODUCT_TAG,
        # One-line summaries (Noemi, 13 Oct 2026): "In short:" and the note saying it is ours, not a quote.
        "summary_label": wording.SUMMARY_LABEL,
        "summary_about_label": wording.SUMMARY_ABOUT_LABEL,  # a model-titled pick's, about its line (26 Oct 2026)
        "summary_note": wording.SUMMARY_NOTE,
        # Active ingredients (13 Oct 2026): the label of each product's form in an ingredient-led answer.
        "form_label": wording.FORM_LABEL,
        # Brand lines (14 Oct 2026): a line's from price as an amount alone ("From £25"), in "At a glance" and its row.
        "price_from_amount": wording.PRICE_FROM_AMOUNT,
        # Prescription-only products (Noemi's decision 5, 14 Oct 2026): the tag on a row under the picks before it is
        # opened, and on a pick's row "At a glance"; the note itself comes with each product ("prescription").
        "prescription_tag": wording.PRESCRIPTION_TAG,
    }


def example_requests(path: Path | None = None) -> list[dict[str, str]]:
    """The search page's example requests (EXAMPLES_FILE): [{"text", "category"}]. None if the file isn't there."""
    path = Path(path or EXAMPLES_FILE)
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [{"text": item["text"], "category": item["category"]} for item in data.get("examples", data.get("questions", []))]


def _script_json(data: dict) -> str:
    """JSON that is safe inside a <script> block: "</script>" in a text could otherwise end the block early."""
    text = json.dumps(data, ensure_ascii=False)
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


# --- The server ---

class _Handler(BaseHTTPRequestHandler):
    """Turns each request into a call to handle_request (GET), or handle_answer or handle_feedback (POST), and its result
    into an HTTP response. This is local mode; _PublicHandler changes what the public site needs."""

    server_version = "credible-recs-demo"
    _wrong_host = WRONG_HOST

    def do_GET(self):
        path = urlsplit(self.path).path
        if path != READY_PATH and not self._addressed_here():  # Cloud Run's probe names no site: it learns only this
            return self._send(*_error(403, self._wrong_host))
        response = handle_request(self.path, self.server.library_dir, self.server.site)
        self._send(*response, path=path, cache=cache_control(self.server.site, path, response[0]))

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self._addressed_here():
            return self._send(*_error(403, self._wrong_host))
        if path == ANSWER_PATH:  # since 16 Oct 2026 (Noemi's decision 5): the request in the body, never in the address
            if self._held_back("answers"):
                return
            response = handle_answer(self.headers.get("Content-Type"), self.headers.get("Content-Length"),
                                     self.rfile.read, self.server.library_dir, self.server.site)
            # An answer's 503 is "busy" (3 Nov 2026): when to try again, for programs (the page asks for a minute), or
            # since 1 Dec 2026 "checking", ended without its picks checked; its only 202 is "checking", still being
            # worked out. The page asks again by itself after a "checking" (F1).
            retry = {503: BUSY_RETRY_AFTER_SECONDS, 202: CHECKING_RETRY_SECONDS}.get(response[0])
            return self._send(*response, extra={"Retry-After": str(retry)} if retry is not None else None)
        if path == READING_PATH:  # E10: the page follows its request's reading; its own page only, its own limit
            if not from_this_site(self.headers.get("Origin"), self.headers.get("Referer"), self._accepts):
                return self._send(*_error(403, READING_CROSS_SITE))
            if self._held_back("reading"):
                return
            response = handle_reading(self.headers.get("Content-Type"), self.headers.get("Content-Length"),
                                      self.rfile.read, self.server.library_dir)
            return self._send(*response, extra={"Retry-After": str(QUICK_READ_POLL_SECONDS)} if response[0] == 503
                              else None)
        if path not in (FEEDBACK_PATH, TEST_RESPONSE_PATH):
            refused = _error(405, WRONG_METHOD, allowed=METHODS[path]) if path in METHODS else _error(404, NOT_FOUND)
            return self._send(*refused, path=path)
        if not from_this_site(self.headers.get("Origin"), self.headers.get("Referer"), self._accepts):
            return self._send(*_error(403, CROSS_SITE))
        if path == TEST_RESPONSE_PATH:  # the pairwise test's answers: the feedback's checks, a limit of their own
            if self._held_back("pairs"):
                return
            return self._send(*handle_test_response(self.headers.get("Content-Type"), self.headers.get("Content-Length"),
                                                    self.rfile.read, self.server.library_dir))
        if self._held_back("feedback"):
            return
        self._send(*handle_feedback(self.headers.get("Content-Type"), self.headers.get("Content-Length"),
                                    self.rfile.read))

    def _addressed_here(self) -> bool:
        return self._accepts(self.headers.get("Host", ""))

    def _accepts(self, host: str) -> bool:
        """Whether a request for `host` is for this server: here, this computer's own addresses, exactly as written."""
        return host in _local_names(self.server.server_address[1])

    def _held_back(self, limit: str) -> bool:
        """Whether a rate limit stops this request, which has then been answered (429). Never in local mode."""
        return False

    def _send(self, status: int, content_type: str, body: bytes, path: str | None = None,
              extra: dict[str, str] | None = None, cache: str = NO_STORE) -> None:
        if len(body) >= GZIP_MIN_BYTES:
            # Whether a body this size is sent gzipped depends on the browser's Accept-Encoding, so the response says
            # so either way (3 Nov 2026): a cache holding the plain copy must not hand it to everyone, nor the gzipped
            # copy to a browser that can't read it. A small body is the same for everyone and says nothing.
            extra = {**(extra or {}), "Vary": "Accept-Encoding"}
            if takes_gzip(self.headers.get("Accept-Encoding")):
                body = gzip.compress(body, compresslevel=6)
                extra["Content-Encoding"] = "gzip"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        headers = security_headers(self.server.site, page=content_type.startswith("text/html"))
        headers["Cache-Control"] = cache  # no-store unless cache_control said this page may be kept
        for name, value in headers.items():
            self.send_header(name, value)
        if status == 405 and path in METHODS:
            self.send_header("Allow", METHODS[path])
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


class _PublicHandler(_Handler):
    """The public site's differences: its own host names, rate limits, no access log, and no waiting forever on a
    visitor's connection that has gone quiet."""

    timeout = 30  # seconds a connection may stay silent in the middle of a request before it is closed
    _wrong_host = WRONG_HOST_PUBLIC

    def _addressed_here(self) -> bool:
        host = self.headers.get("Host", "")
        if self._accepts(host):
            return True
        self._name_refused_host(host[:100])
        return False

    def _accepts(self, host: str) -> bool:
        return host_name(host) in self.server.site.hosts

    def _name_refused_host(self, host: str) -> None:
        """Names a refused host once in the server's window (never who sent the request): if Hugging Face's proxy
        addresses the site in a way nobody expected, the Space's logs say what to add to the list."""
        named = self.server.refused_hosts
        with self.server.refused_lock:
            if host in named or len(named) >= MAX_HOSTS_NAMED:
                return
            named.add(host)
        print(f"Refused a request addressed to {host!r}. If that is this site's own address, add it to "
              f"{ALLOWED_HOSTS_VAR}.", file=sys.stderr, flush=True)

    def _held_back(self, limit: str) -> bool:
        visitor = client_address(self.headers.get("X-Forwarded-For"), self.client_address[0])
        seconds = self.server.limits[limit].wait(visitor)
        if seconds:
            self._send(*_error(429, TOO_MANY, seconds=seconds), extra={"Retry-After": str(seconds)})
        return bool(seconds)

    def log_message(self, format, *args):
        """No access log on the public site: no visitors' addresses, no requests (Noemi, 11 Oct 2026)."""


def takes_gzip(accept_encoding: str | None) -> bool:
    """Whether a browser's Accept-Encoding header takes gzip ("gzip", "*", "gzip;q=0.8"), and not with q=0."""
    for entry in (accept_encoding or "").lower().split(","):
        name, _, params = entry.strip().partition(";")
        if name.strip() not in ("gzip", "*"):
            continue
        quality = params.strip().removeprefix("q=").strip() if params.strip().startswith("q=") else "1"
        try:
            return float(quality) > 0
        except ValueError:
            return False
    return False


def _local_names(port: int) -> tuple[str, ...]:
    """The addresses a request to this server may carry: this computer's, never another website's."""
    return f"{HOST}:{port}", f"localhost:{port}"


def listen_address(site: Site) -> str:
    """Where the server listens: this computer only, or every network interface for the public site."""
    return PUBLIC_HOST if site.public else HOST


def make_server(port: int = WEB_PORT, library_dir: Path = DEFAULT_LIBRARY_DIR, site: Site = LOCAL) -> ThreadingHTTPServer:
    """A server for `site` (port 0 picks any free port): on this computer only, unless the site is public. Start it with
    serve_forever()."""
    if site.public and not site.hosts:
        raise ValueError(f"a public site needs the host names it answers for ({ALLOWED_HOSTS_VAR})")
    server = ThreadingHTTPServer((listen_address(site), port), _PublicHandler if site.public else _Handler)
    server.library_dir = Path(library_dir)
    server.site = site
    server.limits = {"answers": RateLimiter(RATE_LIMIT_ANSWERS, RATE_LIMIT_WINDOW_SECONDS),
                     "feedback": RateLimiter(RATE_LIMIT_FEEDBACK, RATE_LIMIT_WINDOW_SECONDS),
                     "pairs": RateLimiter(RATE_LIMIT_PAIRS, RATE_LIMIT_WINDOW_SECONDS),
                     "reading": RateLimiter(RATE_LIMIT_READING, RATE_LIMIT_WINDOW_SECONDS)}  # E10: a page following
    server.refused_hosts, server.refused_lock = set(), threading.Lock()  # public mode: refused hosts already named
    return server


PRIMING_REQUEST = "best toaster for a small kitchen"  # one of the open model's own examples (engine.query_model)


def warm_up(library_dir: Path = DEFAULT_LIBRARY_DIR) -> None:
    """Everything answers keep in memory, made ready before the first request needs it (latency, 12 Oct 2026): the
    library read and checked (engine.library_cache), the price and facts lists, and the open model loaded (a few
    seconds each). A problem is reported in the server's window and never stops it: the answer that needs the missing
    piece reports it as before. On the live site, first of all, the checks of the last 48 hours, read from the bucket's
    bundle into this server's folder (engine.live_check.LiveChecker.load_bundle; 13 Oct 2026), and the daily plan of
    what to read ahead (engine/read_ahead.py; 14 Oct 2026)."""
    from engine.library_cache import loaded
    from engine.prices import load_prices
    from engine.product_facts import load_product_facts
    from engine.query_model import default_query_model

    def load_model():
        model = default_query_model()
        if model is not None and hasattr(model, "load"):
            model.load()
            # One reading of an example request, so the model has read its instructions (which every request repeats)
            # and the first visitor's request reads only its own words: seconds the first time, then a second or two.
            model.read(PRIMING_REQUEST)

    started = time.perf_counter()
    threads = Path(library_dir) / "threads"
    steps = [("the open model", load_model), ("the price list", load_prices), ("the facts list", load_product_facts)]
    if live is not None and getattr(live, "bucket", None) is not None:  # first, and quick: the first answers find them
        steps.insert(0, ("the pre-check's checks", _read_checks))
    if threads.is_dir():
        steps.insert(0, ("the library", lambda: loaded(threads)))
    if on_demand is not None:  # first of all (14 Oct 2026): the library is then read once, with them
        steps.insert(0, ("the threads read on demand", on_demand.warm_up))
    for name, step in steps:
        step_started = time.perf_counter()
        _step(name, step)
        # Each step's time, in the server's window (14 Oct 2026: on Cloud Run getting ready warmed far fewer requests
        # than on this Mac in its time; this shows which step takes it).
        print(f"Getting ready: {name} took {time.perf_counter() - step_started:.1f} s.", flush=True)
    left = []
    for request in warm_requests() if threads.is_dir() else ():
        if time.perf_counter() - started >= WARM_UP_ANSWERS_SECONDS:
            left.append(request)  # warmed later, a slice per keep-warm ping (warm_more), or by its first visitor
            continue
        _step(f"{WARM_ANSWER_STEP} {request}", lambda request=request: warm_answer(request, library_dir))
    if left:
        print(f"Getting ready: left {len(left)} requests for their first visitors (time up after "
              f"{WARM_UP_ANSWERS_SECONDS} s).", flush=True)
    with _warming:
        _left_to_warm[:] = left
        _left_in[:] = [library_dir]
    ready.set()
    print(f"Ready for visitors: got ready in {time.perf_counter() - started:.1f} s.", flush=True)


def _step(name: str, step) -> None:
    """One step of getting ready; a problem is reported where the server runs, and never stops it: answers report it
    again when they need it."""
    try:
        step()
    except Exception as error:
        print(f"Getting ready: {name} couldn't be loaded ({type(error).__name__}: {error}).", file=sys.stderr,
              flush=True)


def warm_more() -> None:
    """The next of the requests getting ready had no time for (warm_up), warmed while the keep-warm ping asks /ready
    (14 Oct 2026, the coordinator's request: on Cloud Run's one processor getting ready warmed 13 of 65 requests in its
    time, and a request whose threads weren't warmed took ~8 s; Cloud Run gives a server its processor only while it
    answers someone, so a thread warming in the background would barely run). Each ping warms the next ones for up to
    WARM_MORE_SECONDS (an answer begun then ends), each taking its turn with visitors' answers as getting ready's do
    (warm_answer), until none are left; one slice at a time (a ping arriving meanwhile only says it is ready). A slice
    starts no answer while a visitor is waiting for their turn (_visitors_waiting): the next ping carries on."""
    if not _left_to_warm or not _warming.acquire(blocking=False):
        return
    try:
        started, warmed, gave_way = time.perf_counter(), 0, False
        while _left_to_warm and time.perf_counter() - started < WARM_MORE_SECONDS:
            if _visitors_waiting:
                gave_way = True
                break
            request = _left_to_warm.pop(0)
            _step(f"{WARM_ANSWER_STEP} {request}", lambda: warm_answer(request, _left_in[0]))
            warmed += 1
        way = "; a visitor's answer came first" if gave_way else ""
        print(f"Getting ready: warmed {warmed} more, {len(_left_to_warm)} left{way}.", flush=True)
    finally:
        _warming.release()


def _read_checks() -> None:
    """The bucket's bundle read into this server's folder (engine.live_check.LiveChecker.load_bundle), then the daily
    plan of what to read ahead, with its checks through Bright Data (engine.read_ahead.ReadAhead.reload_plan_if_due)."""
    live.load_bundle()
    if read_ahead is not None:
        read_ahead.reload_plan_if_due()


def read_ahead_on_ping() -> None:
    """On the live site (a live checker with the bucket), Cloud Scheduler's keep-warm ping reads ahead (engine/
    read_ahead.py, 14 Oct 2026): a new plan when due (asked at most hourly), the comments due read within the ping's
    limits, and what was read written to the bundle at most hourly. Since then the site no longer reads the bundle again
    each hour: it writes it, and reads another writer's version only before writing over it. A problem is reported and
    never stops the ping."""
    if read_ahead is None:
        return
    try:
        read_ahead.on_ping()
    except Exception as error:  # reported where the server runs; answers go on reading what they need
        print(f"Reading ahead failed ({type(error).__name__}: {error}).", file=sys.stderr, flush=True)


def reload_on_demand_if_due() -> None:
    """On the live site with on-demand reading (engine/on_demand.py, 14 Oct 2026), at Cloud Scheduler's keep-warm ping:
    the threads read on demand looked for (at every ping while a request this server queued waits, at most hourly
    otherwise; one small question about the bundle's version, a download only when it changed) and the reading job
    started again when it should run and doesn't. When threads come in or go, every remembered answer is forgotten,
    without waiting for an answer being worked out (a dict emptied at once). A problem is reported and never stops
    the ping."""
    if on_demand is None:
        return
    try:
        if on_demand.on_ping():
            _forget_answers_after_a_change(getattr(on_demand, "library_dir", None))
    except Exception as error:  # reported where the server runs; answers go on with the library they have
        print(f"The threads read on demand couldn't be looked for ({type(error).__name__}: {error}).",
              file=sys.stderr, flush=True)


def warm_answer(request: str, library_dir: Path) -> None:
    """One answer to a request (warm_requests), worked out and thrown away while the server gets ready (latency, 12
    Oct 2026), so what answers keep between requests is ready for the first visitors: retrieval's reading of each
    thread, what each comment's words show, the name matching, the price and facts lookups (engine.memo). Nothing is
    shown and Reddit is never asked: no live check, and every thread read as answers checked live read them
    (live_check_required=False). The answers themselves are never kept. It takes its turn with visitors' answers
    (_answers_lock), so a visitor arriving meanwhile waits for one of these at most, rather than sharing the processor
    with all of them."""
    with _answers_lock:
        _window.answered(request_kind(request))
        answer_request(request, library_dir, profiles=profiles, live_check_required=False)


def warm_requests() -> list[str]:
    """The requests answered while getting ready (14 Oct 2026, the coordinator's requests after the live site's getting
    ready reached 7, then 13, of its requests in its time), each once, in the order that takes the most cold work away
    soonest (measured on this Mac: eval/LATENCY.md):

    - the search page's example requests, word for word (what a visitor clicks), and then the demo requests, the 62 Noemi
      may show at interviews (the first two of WARM_FIRST_FILES; 24 Oct 2026: "fast first answers");
    - then one request for each product type not asked yet (WARM_PRODUCT_TYPES' order), its likeliest: the first of the
      latency requests that module 1's rules place as that type, else the type's own name. A type's first answer reads
      every thread of its category for it, the biggest part of a cold answer, which every later request of that type
      then finds done, however it is worded;
    - then the rest of the latency requests and the types' names: the threads their needs lead to;
    - then the requests module 1 asks the open model about ("serum", "something nice for my mum"): a reading of
      seconds, which warms that very request only.
    Not the taxonomy's types by their names (WARM_TAXONOMY_TYPES), warmed last from 14 Oct 2026 until 15 Oct 2026 (the
    coordinator: warm only what pays): they have almost no threads yet, so their answers warm little, the latency set's
    general request already does the general category's own work (its readable threads, each thread's comments read),
    and the answers' memory keeps ANSWERS_KEPT_TYPES types' work (_window), fewer than their 398: warming them had
    filled the memory (the live site ran out of it at 2 GiB). Each is worked out for its first visitor.
    What getting ready has no time for (WARM_UP_ANSWERS_SECONDS) is warmed a slice per keep-warm ping (warm_more). Since
    24 Oct 2026 the list holds requests of at most ANSWERS_KEPT_TYPES product types (_within_the_memory): the demo
    requests alone span 60, so the memory is as it was and the last requests of the others are left to their first
    visitors."""
    first = list(dict.fromkeys(text for path in WARM_FIRST_FILES[:2] for text in _requests_in(path)))
    likely = [text for path in WARM_FIRST_FILES for text in _requests_in(path)]
    every = list(dict.fromkeys(likely + list(WARM_PRODUCT_TYPES)))
    placed = {text: _placed_by_rules(text) for text in every}
    per_type = [text for product_type in WARM_PRODUCT_TYPES
                if (text := next((t for t in every if placed[t] == (product_type, False)), None)) is not None]
    lead = list(dict.fromkeys(first + per_type))
    rest = [text for text in every if text not in lead]
    ordered = lead + [t for t in rest if not placed[t][1]] + [t for t in rest if placed[t][1]]
    return _within_the_memory(ordered, placed)


def _within_the_memory(requests: list[str], placed: dict[str, tuple[str | None, bool]]) -> list[str]:
    """The requests, in their order, left to those whose product types the answers' memory can keep (24 Oct 2026, with the
    demo requests warmed first): once answers have asked about more than ANSWERS_KEPT_TYPES types, what they worked out
    is forgotten (engine.memo.TypeWindow), so a longer list would throw away the first requests' warm work as it warmed
    the last. A request of a type past the limit is left to its first visitor, as the taxonomy's types are. A request that
    asks the open model has a type of its own until the model has read it (which only makes the limit safer)."""
    kept, kinds = [], set()
    for text in requests:
        kind = ("asks the open model", text) if placed[text][1] else _kind_by_rules(text)
        if kind not in kinds and len(kinds) >= ANSWERS_KEPT_TYPES:
            continue
        kinds.add(kind)
        kept.append(text)
    return kept


def _read_by_rules(text: str):
    """(module 1's reading of a request, whether it would ask the open model about it): module 1 run with a stand-in that
    only notes being asked, so its rules alone decide."""
    from engine.query import parse_query

    class _Noting:
        asked = False

        def read(self, text: str):
            self.asked = True
            return None

    noting = _Noting()
    return parse_query(text, model=noting), noting.asked


def _placed_by_rules(text: str) -> tuple[str | None, bool]:
    """The product type module 1 places a request as (None for a question or a polite no), and whether it would ask the
    open model about it: module 1 run with a stand-in that only notes being asked, so its rules alone decide."""
    query, asked = _read_by_rules(text)
    return (query.product_type if query.status == "ok" else None), asked


def _kind_by_rules(text: str) -> tuple:
    """What the answers' memory keeps a request's work under (engine.pipeline.request_kind), by module 1's rules alone."""
    query, _ = _read_by_rules(text)
    return (query.category, query.product_type, query.ingredient_led) if query.status == "ok" else (query.status,)


def _requests_in(path: Path) -> list[str]:
    """The requests of a file of requests: the search page's examples ("examples"), the blind-test questions
    ("questions"), the latency requests ("queries") or the demo requests ("demo"); none when there is no such file."""
    if not Path(path).is_file():
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [item["text"] if isinstance(item, dict) else item
            for item in data.get("examples", data.get("questions", data.get("queries", data.get("demo", []))))]


# The requests answered first while getting ready (warm_requests): the search page's examples, then the latency
# requests (each type's likeliest first).
LATENCY_FILE = REPO_ROOT / "eval" / "edge_cases" / "latency_queries.json"
# Since 24 Oct 2026 (Noemi: fast first answers): the search page's examples and then the demo requests, the 62 she may
# show at interviews (the committed copy of docs/bfs-2026-10-17/demo-requests.txt: docs/ is private and not in the site's
# image), are warmed before anything else; then the latency requests and the types, as before.
DEMO_FILE = Path(__file__).resolve().parent / "data" / "demo_requests.json"
WARM_FIRST_FILES = (EXAMPLES_FILE, DEMO_FILE, LATENCY_FILE)
# Then the product types: module 1's own first 43 (engine.query.FIRST_PRODUCT_TYPES). The rules route each by its name
# (only "serum", placed by a clue word, also gets the open model's view, as any request would).
WARM_PRODUCT_TYPES = tuple(p.name for p in FIRST_PRODUCT_TYPES)
# And after every other request, the 351 types of the taxonomy (engine/data/product_types.json, 14 Oct 2026; the
# general category's, and a few kitchen and haircare ones), each by its name: the rules route each so.
WARM_TAXONOMY_TYPES = tuple(p.name for p in PRODUCT_TYPES[len(FIRST_PRODUCT_TYPES):])
WARM_ANSWER_STEP = "the answers' memory for"
# Getting ready starts no more warm answers once this many seconds have passed (13 Oct 2026): Cloud Run's startup probe
# waits 4 minutes for /ready (deploy/cloudrun/deploy.sh), and the warm answers alone had grown past that, so a deploy
# failed (the server before it kept serving). The requests left are warmed later, a slice per keep-warm ping
# (warm_more), unless a visitor asks one first. 90 since 15 Oct 2026: counted from the start of getting ready (the
# library's reading included), the answer under way when the time is up still ends, and with the library grown to
# ~1,950 threads a server got ready in 168.5 s with 120; 90 keeps the probe's 4 minutes far off, and the pings (which
# give way to visitors) warm the rest.
WARM_UP_ANSWERS_SECONDS = 90
# How long each keep-warm ping warms the requests left (warm_more, 14 Oct 2026): well inside the ping's attempt deadline
# (180 s, deploy/cloudrun/deploy.sh), and short enough that a visitor waits at most one warm answer behind it.
WARM_MORE_SECONDS = 40
# The requests left (warm_more) and the library they are answered from, kept by warm_up; one slice at a time.
_left_to_warm: list[str] = []
_left_in: list[Path] = []
_warming = threading.Lock()


def serve(port: int = WEB_PORT, library_dir: Path = DEFAULT_LIBRARY_DIR, site: Site = LOCAL) -> None:
    """Serves the page until Ctrl+C (on the Space, until it is stopped); then hands over any feedback still waiting.
    The server gets ready for answers in the background as it starts (warm_up)."""
    server = make_server(port, library_dir, site)
    threading.Thread(target=warm_up, args=(library_dir,), name="warm-up", daemon=True).start()
    if site.public:
        signal.signal(signal.SIGTERM, _stop)  # how a Space stops its container: wind down as for Ctrl+C
        print(f"Serving the public site for {', '.join(site.hosts)} on port {server.server_address[1]} (answers from "
              f"{library_dir}).", flush=True)
    else:
        print(f"Open http://{HOST}:{server.server_address[1]}/ in your browser (answers from {library_dir}). Ctrl+C stops it.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if store is not None:
            store.close()


def _stop(signum, frame):
    raise KeyboardInterrupt


def _options(argv: list[str]) -> tuple[int, Path] | None:
    """--port N and --library DIR, in any order; None if anything else is given."""
    port, library_dir = WEB_PORT, DEFAULT_LIBRARY_DIR
    pairs = list(zip(argv[::2], argv[1::2]))
    if len(argv) % 2 or any(name not in ("--port", "--library") for name, _ in pairs):
        return None
    for name, value in pairs:
        if name == "--port":
            if not value.isdigit():
                return None
            port = int(value)
        else:
            library_dir = Path(value)
    return port, library_dir


def site_live_checker(public: bool, environ=os.environ):
    """The live checker the server uses (5 Nov 2026). On the public site with a live checks' bucket, which is the site on
    Cloud Run, the saved checks are kept in memory: the disk there is memory and a file takes a 4 KiB page for about 300
    bytes of words (engine/live_check.py, _MemoryChecks). Everywhere else, Noemi's computer included, they are files in
    this machine's folder, as always."""
    from engine.live_check import BUCKET_VAR
    from engine.pipeline import live_checker

    on_cloud = public and bool((environ.get(BUCKET_VAR) or "").strip())
    return live_checker(in_memory=True) if on_cloud else live_checker()


def main(argv: list[str]) -> int:
    global profiles, live, store, on_demand, read_ahead
    public = "--public" in argv
    options = _options([arg for arg in argv if arg != "--public"])
    if options is None:
        print(__doc__)
        return 2
    port, library_dir = options
    site, problems = site_from_env(os.environ, public)
    for problem in problems:
        print(problem, file=sys.stderr, flush=True)
    if site is None:
        return 2
    try:
        store = feedback.store_from_env()
    except RuntimeError as error:  # feedback set to go to the dataset, without huggingface_hub installed
        print(error, file=sys.stderr)
        return 2
    if public:
        kept = "" if isinstance(store, feedback.HubStore) else (
            " A Space's disk is wiped at every restart: set CREDIBLE_RECS_FEEDBACK_REPO and HF_TOKEN to keep it.")
        print(f"Feedback is {store.describe()}.{kept}", flush=True)
        print(f"Visit counts: {'GoatCounter, ' + site.goatcounter if site.goatcounter else 'off'}.", flush=True)
    from engine.pipeline import cached_profiles

    profiles = cached_profiles()
    # No live checker since 5 Dec 2026 (Noemi's rule of 2 Dec 2026: "as long as a comment was posted, doesn't matter if
    # it was deleted later ... stop with these useless checks about things we already checked"; the integration-1206
    # merge): `live` stays None, which every use of it guards on. So no quote is read again on Reddit before it is
    # shown, no answer waits for such a read (no _TimedChecker, no "checking" reply for checks), nothing is read ahead
    # (no ReadAhead, no bundle loaded as the server gets ready), and answers are remembered whole for the flat
    # ANSWER_KEEP_HOURS. config.LIVE_CHECK_REQUIRED is False with it, so no thread waits for a check either.
    # site_live_checker and engine/read_ahead.py stay, unreachable, for the clean-up after Show HN.
    live = None
    from engine.on_demand import site_reader_from_env

    try:
        on_demand = site_reader_from_env(os.environ, library_dir)
    except ValueError as error:  # a job name that isn't one: the site runs without on-demand reading
        print(f"On-demand reading is off: {error}", file=sys.stderr, flush=True)
    if on_demand is not None:
        print(f"On-demand reading: on (queue and threads in {on_demand.bucket.name}).", flush=True)
    if not (library_dir / "threads").is_dir():
        print(f"Warning: no library at {library_dir} (no threads/ folder), so every answer will fail. "
              "Pass --library DIR to use another one.")
    serve(port, library_dir, site)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
