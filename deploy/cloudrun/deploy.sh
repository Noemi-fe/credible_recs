#!/bin/sh
# Builds and deploys the site to Google Cloud Run in Noemi's project (deploy/cloudrun/DEPLOY.md), with the daily
# pre-check of the quotes answers show (engine/precheck.py, Noemi's decision of 13 Oct 2026: "check ahead") as a Cloud
# Run job on the same image, and the private bucket the job and the site share through. Since 14 Oct 2026 (the
# free-tier redesign) the job works out what to read and leaves the site a plan there (live_check/plan.json; worked
# out every other day since 30 Nov 2026, kept as it is on the day between);
# the site reads ahead at Cloud Scheduler's keep-warm ping (engine/read_ahead.py) and writes what it read to the
# bucket's bundle (live_check/bundle.json, at most hourly). Since 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks)
# the site neither checks quotes live nor reads ahead, and a deploy applies no reads to the library; the job and its
# plan stay (DEPLOY.md). Run from the repository's root after committing:
#     sh deploy/cloudrun/deploy.sh
# It bundles the current commit with the saved library (deploy/cloudrun/make_context.py), has Cloud Build turn it into
# a private image, and deploys it: public site, one server at most, none when idle (the free tier). A new server gets
# visitors only once its /ready says it has got ready (up to 4 minutes; engine/web.py's warm_up), so a deploy never
# makes visitors wait on one getting ready: they stay with the server before it until then.
# Since 14 Oct 2026 also on-demand reading (Noemi's plan, part 3; deploy/cloudrun/on_demand.sh): its private bucket,
# its reading job on the same image (started by the site, no schedule of its own), and the threads it has read baked
# into the image first (pull-bucket), then let go of by the bucket once the site runs it (forget-baked). It needs the
# Gemini key's secret, gemini-key, which Noemi creates herself (DEPLOY.md): without it on-demand reading stays off.
# Off from 16 Oct 2026 (Noemi's decision 6), on again by default since 25 Oct 2026 (read by Gemini 3.1 Flash-Lite):
# CREDIBLE_RECS_ON_DEMAND=off turns it off for a deploy (on_demand.sh).
# Since 3 Nov 2026 it also releases Firebase Hosting again once the site is deployed (3b), which clears the pages Hosting's
# CDN keeps (the home page and the How page; engine/web.py), so a deploy shows its new pages at once.
# Safe to run again: each step creates what is missing and sets again what is there.
set -eu
PROJECT="${CREDIBLE_RECS_GCP_PROJECT:-credible-picks}"
REGION="${CREDIBLE_RECS_GCP_REGION:-europe-west1}"
SERVICE="${CREDIBLE_RECS_GCP_SERVICE:-credible-recs}"
JOB="${CREDIBLE_RECS_GCP_JOB:-credible-recs-precheck}"
SCHEDULE="${JOB}-daily"
BUCKET="${CREDIBLE_RECS_LIVE_CACHE_BUCKET:-credible-picks-live-checks}"
PRECHECK_MINUTES="${CREDIBLE_RECS_PRECHECK_MINUTES:-30}"
GCLOUD="${GCLOUD:-gcloud}"

NUMBER="$($GCLOUD projects describe "$PROJECT" --format='value(projectNumber)')"
RUNNER="${NUMBER}-compute@developer.gserviceaccount.com"  # the account the site and the job run as (the default)
. deploy/cloudrun/on_demand.sh  # on-demand reading's steps (ON_DEMAND_BUCKET, READER_JOB, READER_JOB_NAME)
on_demand_secret  # ON_DEMAND on or off: on unless CREDIBLE_RECS_ON_DEMAND=off, and off while the Gemini key's secret isn't there
if [ "$ON_DEMAND" = on ]; then
    ON_DEMAND_SITE_VARS=";CREDIBLE_RECS_ON_DEMAND_BUCKET=${ON_DEMAND_BUCKET};CREDIBLE_RECS_ON_DEMAND_JOB=${READER_JOB_NAME}"
    ON_DEMAND_PRECHECK_VARS=",CREDIBLE_RECS_ON_DEMAND_BUCKET=${ON_DEMAND_BUCKET}"
else
    ON_DEMAND_SITE_VARS=""
    ON_DEMAND_PRECHECK_VARS=""
fi
HOSTS="${SERVICE}-${NUMBER}.${REGION}.run.app"
# The service's older-style address too, once it exists.
OLD="$($GCLOUD run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" --format='value(status.url)' 2>/dev/null || true)"
if [ -n "$OLD" ]; then HOSTS="$HOSTS,${OLD#https://}"; fi
# The site's own domain and Firebase Hosting's addresses (2 Nov 2026, Noemi bought crediblepicks.com): Hosting passes
# visitors on to the service (deploy/cloudrun/hosting.py) naming the service in the Host header, but the page's Origin,
# which feedback and the blind test's answers are checked by, names the address the visitor opened.
SITE_DOMAINS="${CREDIBLE_RECS_SITE_DOMAINS:-crediblepicks.com,www.crediblepicks.com,credible-picks.web.app,credible-picks.firebaseapp.com}"
HOSTS="$HOSTS,${SITE_DOMAINS}"

# The pre-check's Bright Data key (Noemi, 13 Oct 2026, "Use Bright Data": comments the embed page can't show are
# verified through Bright Data): the Secret Manager secret bright-data-key, which Noemi creates (DEPLOY.md, The Bright
# Data key; there since 14 Oct 2026). This script never makes or reads it. Were it missing, the job would deploy with
# that verification off (PRECHECK_BRIGHT_DATA, which the job reads as CREDIBLE_RECS_PRECHECK_BRIGHT_DATA, and no secret
# given to it), and one line says so: a missing key never stops a deploy (14 Oct 2026, as on-demand reading's Gemini
# key, on_demand_secret).
# Off since 5 Dec 2026 (Noemi's rule of 2 Dec 2026: no re-checks of comments already checked; the integration-1206
# merge): it re-read kept comments only to keep or drop them. Running this script with
# CREDIBLE_RECS_PRECHECK_BRIGHT_DATA=on is the way back, as before.
precheck_secret() {
    if [ "${CREDIBLE_RECS_PRECHECK_BRIGHT_DATA:-off}" != on ]; then
        PRECHECK_BRIGHT_DATA=off
        PRECHECK_SECRETS="--clear-secrets"
        echo "The pre-check's Bright Data verification is off (Noemi's rule of 2 Dec 2026: no re-checks of comments already checked; deploy/cloudrun/DEPLOY.md)." >&2
    elif $GCLOUD secrets describe bright-data-key --project "$PROJECT" >/dev/null 2>&1; then
        PRECHECK_BRIGHT_DATA=on
        PRECHECK_SECRETS="--set-secrets=BRIGHT_DATA_API_KEY=bright-data-key:latest"
    else
        PRECHECK_BRIGHT_DATA=off
        PRECHECK_SECRETS="--clear-secrets"
        echo "The secret bright-data-key isn't there: the pre-check deploys with its Bright Data verification off (deploy/cloudrun/DEPLOY.md, The Bright Data key)." >&2
    fi
}
precheck_secret  # PRECHECK_BRIGHT_DATA on or off, and the job's secrets with it

# 1. The APIs the jobs, the schedule and the Gemini key need (nothing happens when they are on already).
$GCLOUD services enable storage.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com \
    --project "$PROJECT"

# 2. The live checks' bucket: private (uniform access, public access prevented), in the site's region, every object
#    deleted once 2 days old, and nothing kept after a deletion (no soft delete).
if ! $GCLOUD storage buckets describe "gs://$BUCKET" --project "$PROJECT" >/dev/null 2>&1; then
    $GCLOUD storage buckets create "gs://$BUCKET" --project "$PROJECT" --location "$REGION" \
        --uniform-bucket-level-access --public-access-prevention --soft-delete-duration 0 \
        --lifecycle-file deploy/cloudrun/live_cache_lifecycle.json
fi
$GCLOUD storage buckets update "gs://$BUCKET" --project "$PROJECT" --public-access-prevention --clear-soft-delete \
    --lifecycle-file deploy/cloudrun/live_cache_lifecycle.json
$GCLOUD storage buckets add-iam-policy-binding "gs://$BUCKET" --project "$PROJECT" \
    --member "serviceAccount:$RUNNER" --role roles/storage.objectUser >/dev/null
#    And on-demand reading's bucket (on_demand.sh): the queue and the threads read on demand, deleted at 37 days.
if [ "$ON_DEMAND" = on ]; then on_demand_bucket; fi

# 3. The site: public, one server at most, none when idle (the free tier).
#    On Cloud Run's second-generation environment (14 Oct 2026, measured: getting ready warmed all 65 requests in 40.9 s
#    there, against 19 of 65 in 122 s on the first generation, whose sandbox makes the engine's many small file reads
#    slow), the same price. Memory (Noemi's "Let's do A", 5 Nov 2026, and 6 Nov 2026 after two reviews): 3 GiB for the
#    first deploy of this code, where it was 4 GiB from 15 Oct 2026 as a stopgap. Step down to 2Gi once Cloud
#    Monitoring's p99 memory stays under about 1.5 GiB across instances at least 2 days old, and come back to 3Gi if the
#    p99 passes 0.8 of the limit in any 5-minute window or the warmed level climbs more than about 0.05 GiB a day.
#    The site's memory is bounded now (engine/tests/test_site_memory.py). On Noemi's computer the review's worst case
#    counted 1,584 MiB, but on Cloud Run the threads taken in from an on-demand bundle are also files on the memory disk,
#    which a Mac's footprint never counts (49 MiB for the 300 largest). So the same worst case on Cloud Run is about
#    1,633 MiB, 79.8% of 2 GiB, 5 MiB under the 80% ceiling of 1,638 MiB (deploy/cloudrun/DEPLOY.md, The site's
#    memory). A second review's own soak peaked at 1,459 MiB (71.3%) and the live old code, once warm, read 88 to 93% of
#    the Mac's figure for the same code. Linux, glibc with MALLOC_ARENA_MAX=2 and several days of creep are not
#    measured, so 2 GiB has no margin yet. First the threads read on demand come into
#    data/library (through gcloud's sign-in), so the image holds them; when that fails they stay in the bucket, where
#    the site finds them as it gets ready.
if [ "$ON_DEMAND" = on ]; then
    CREDIBLE_RECS_ON_DEMAND_BUCKET="$ON_DEMAND_BUCKET" GCLOUD="$GCLOUD" .venv/bin/python -m engine.library pull-bucket \
        || echo "The threads read on demand weren't pulled: the site still loads them from the bucket." >&2
fi
#    Then the library as it is (5 Dec 2026, Noemi's rule of 2 Dec 2026: "as long as a comment was posted, doesn't
#    matter if it was deleted later. it gave a recc when it existed and we should post it regardless"; the
#    integration-1206 merge). From 13 Oct to 1 Dec 2026 this step fetched the pre-check's record of the kept comments'
#    reads and the site's reads of the last 48 hours from the bucket and ran `engine.library apply-checks`, which took
#    the words and the mentions of every comment found deleted, removed, edited or unreadable twice out of the library
#    for good. That block is gone, so no deploy drops more. Main's data/library, which this step bundles, lost 2,633
#    comments' words and 4,156 items on 1 Dec 2026 (its files changed at 15:05 UTC, after that day's backup, which
#    still holds them); `engine.library restore-from-backup` put them back from that backup on 5 Dec 2026, reading
#    nothing on Reddit. A deploy from a checkout without this change (main at 991fc4b, before ae12341) still runs
#    apply-checks here and would take them out again: deploy from main only once this is merged. Never run
#    apply-checks, check-live or restore-words by hand (restore-words reads each comment on Reddit again;
#    deploy/cloudrun/DEPLOY.md).
BUNDLE="$(mktemp -d)/bundle"
.venv/bin/python -m deploy.cloudrun.make_context "$BUNDLE"
#    The weekly re-check of the stored product pages (E1b, 1 Dec 2026): the daily job keeps what it found in the bucket's
#    live_check/page_checks.json, and the bundle (the committed code only) takes the newest copy, so a page found gone,
#    renamed or discontinued is left out of the site's pages at once (engine.product_pages.usable_pages). None yet: every
#    stored page stands.
$GCLOUD storage cp "gs://$BUCKET/live_check/page_checks.json" "$BUNDLE/data/page_checks.json" --project "$PROJECT" --quiet \
    2>/dev/null || echo "No page re-check in gs://$BUCKET yet: every stored product page stands." >&2
#    The site runs with the open model off (CREDIBLE_RECS_QUERY_MODEL=off; 30 Nov 2026, the 80/20 round, D4): it matches
#    what most likely runs now, since the live site's logs show the model never loads, so it understands requests by
#    its rules alone (engine/query.py), as the plan job always has. Inferred from the logs, not confirmed. Since the
#    same day the image holds no model either (the Dockerfile: no llama-cpp-python, no model file, and no step that
#    ends in a warning when it fails).
#    The site runs on 2 vCPUs for the Show HN week only (7 to 14 Dec 2026, Claude's call; revert the commit that set it,
#    which puts back --cpu 1). Cloud Run's adaptive concurrency tuning lowers an instance's concurrency limit by 1 each
#    second its CPU is over 90% (https://cloud.google.com/run/docs/about-instance-autoscaling, read 5 Dec 2026), and one
#    answer or warm_more slice keeps 1 vCPU at 100%: in the five long answers of 22 Nov to 5 Dec 2026 the instance had 1
#    to 3 requests in flight of its 8 while 1 to 3 more waited outside the app, 15 to 77 s on average (Cloud
#    Monitoring), and Hosting cut those past 60 s. The answers are single-threaded Python (one core at most, measured),
#    so on 2 vCPUs the instance stays near 50% and keeps its 8 places. It bills twice the CPU while it answers; the
#    free-tier guard counts that from Cloud Monitoring's allocation (engine/free_tier.py).
$GCLOUD run deploy "$SERVICE" --project "$PROJECT" --region "$REGION" --source "$BUNDLE" \
    --allow-unauthenticated --memory 3Gi --cpu 2 --cpu-boost --max-instances 1 --min-instances 0 \
    --execution-environment gen2 \
    --concurrency 8 --timeout 300 \
    --startup-probe "httpGet.path=/ready,httpGet.port=8080,periodSeconds=3,timeoutSeconds=2,failureThreshold=80" \
    --set-env-vars "^;^CREDIBLE_RECS_ALLOWED_HOSTS=${HOSTS};CREDIBLE_RECS_GOATCOUNTER=noemix;CREDIBLE_RECS_FEEDBACK_REPO=Noemix/credible-recs-feedback;CREDIBLE_RECS_LIVE_CACHE_BUCKET=${BUCKET};CREDIBLE_RECS_QUERY_MODEL=off${ON_DEMAND_SITE_VARS}" \
    --set-secrets "HF_TOKEN=hf-token:latest" --quiet
rm -rf "$(dirname "$BUNDLE")"

# 3b. Firebase Hosting's cache (3 Nov 2026, the launch-load fix): Hosting's CDN keeps the home page and the How page for
#     up to 10 minutes (engine/web.py, PAGE_CACHE_CONTROL), so most visits never reach the site. A deploy has to show its
#     new pages at once, so Hosting is released again now that the new revision serves (`gcloud run deploy` waits for
#     that): Firebase's docs say a redeploy clears all of a site's cached content across the CDN until the next request
#     (they don't say it separately of a Cloud Run service's responses, so the 10 minutes were chosen to be harmless if
#     it didn't; deploy/cloudrun/DEPLOY.md, Firebase Hosting and the domain). The release is the same one every time (every
#     path to the service, deploy/cloudrun/hosting.py: a new version of that config, nothing else touched), so it is safe
#     to run on every deploy. It comes before the steps below, which may stop the script. A failure never stops a deploy
#     (the site is live): the old pages then age out of the CDN within 11 minutes, and one line says so.
.venv/bin/python -m deploy.cloudrun.hosting release \
    || echo "Firebase Hosting wasn't released: the site's pages may show their old version for up to 11 minutes (deploy/cloudrun/DEPLOY.md, Firebase Hosting and the domain)." >&2

# 4. The pre-check: a Cloud Run job on the image just deployed, `python -m engine.precheck --plan` (14 Oct 2026): it
#    reads nothing on Reddit's embed page itself, works out the plan the site reads ahead from, and verifies through
#    Bright Data the comments the embed page can't show, starting nothing PRECHECK_MINUTES after it started; 55 minutes
#    at most a run (one Bright Data job in flight may be waited for 20 minutes), never retried the same day. Billed for its whole run, so it gets the least that works: 1 vCPU (a
#    job's minimum) and 3 GiB with the open model off (15 Oct 2026: it ran out of memory at 1.5 and at 2 GiB with
#    ~2,000 threads; working out the 486 requests peaked at 2.97 GB with the model, 2.25 GB without, on Noemi's computer;
#    the rules place 484 of them, so the model isn't loaded). 2 GiB again since 5 Nov 2026 (the site-memory builder,
#    Noemi's "Let's do A"): the library's objects take about a third less memory now, so the plan run for 559 requests over
#    2,748 threads peaked at 913 MB on Noemi's computer (1,410 MB before the change). The job's own peak on Cloud Run
#    was 1.47 GiB of its 3 at most since 16 Oct 2026 (1.35 GiB on 4 Nov), which is 73.5% of 2 GiB before the saving, so
#    2 GiB is inside the 80% ceiling (deploy/cloudrun/DEPLOY.md, The site's memory). Its GiB-seconds fall by a third.
#    Its one secret is the Bright Data key, which the account it runs as may read (when the secret is there). Since
#    5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks) its Bright Data step is off (precheck_secret) and the job gets
#    no secret; the job still runs daily: it lists thin answers for backfill and re-checks product pages weekly (E1b).
if [ "$PRECHECK_BRIGHT_DATA" = on ]; then
    $GCLOUD secrets add-iam-policy-binding bright-data-key --project "$PROJECT" \
        --member "serviceAccount:$RUNNER" --role roles/secretmanager.secretAccessor >/dev/null
fi
IMAGE="$($GCLOUD run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" --format='value(spec.template.spec.containers[0].image)')"
#    Since 30 Nov 2026 (Claude's call, the 80/20 round) the job works the plan out every other day (config.
#    READ_AHEAD_PLAN_DAYS), and on the day between keeps it as it is, writing it back with the verification record so
#    the bucket's 2-day rule never removes them; its Bright Data step, when on (off since 5 Dec 2026), runs every day
#    (engine/precheck.py, plan_due and keep_plan_run). A plan written before this deploy is worked out again at the
#    next run, since the library and the code may have changed: the job is told when it was deployed
#    (CREDIBLE_RECS_DEPLOYED_AT, in UTC).
DEPLOYED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
$GCLOUD run jobs deploy "$JOB" --project "$PROJECT" --region "$REGION" --image "$IMAGE" \
    --command python --args=-m,engine.precheck,--plan,--minutes,${PRECHECK_MINUTES} \
    --tasks 1 --max-retries 0 --task-timeout 55m --memory 2Gi --cpu 1 \
    --set-env-vars "CREDIBLE_RECS_LIVE_CACHE_BUCKET=${BUCKET}${ON_DEMAND_PRECHECK_VARS},CREDIBLE_RECS_PRECHECK_BRIGHT_DATA=${PRECHECK_BRIGHT_DATA},CREDIBLE_RECS_QUERY_MODEL=off,CREDIBLE_RECS_PAGE_RECHECK=on,CREDIBLE_RECS_DEPLOYED_AT=${DEPLOYED_AT}" \
    "$PRECHECK_SECRETS" --quiet
$GCLOUD run jobs add-iam-policy-binding "$JOB" --project "$PROJECT" --region "$REGION" \
    --member "serviceAccount:$RUNNER" --role roles/run.invoker >/dev/null
#    And on-demand reading's job on the same image (on_demand.sh), which the site may start.
#    6 Nov 2026 (Noemi's doubling of on-demand reading, option A): before a backfill read, and before any reading past
#    visitors' first 15,000 seconds of the month (50,000 until 30 Nov 2026, config.ON_DEMAND_GUARD_FREE_SECONDS), the
#    reading job asks Cloud Monitoring what Cloud Run has used this month (engine/free_tier.py), with its own service
#    account, so that account may read Cloud Monitoring (read only). Adding a binding that is there already changes
#    nothing; --condition=None keeps it unconditional. Without it the guard can't read and says no: visitors' first
#    15,000 seconds still read, nothing past them and no backfill.
if [ "$ON_DEMAND" = on ]; then
    $GCLOUD projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$RUNNER" \
        --role roles/monitoring.viewer --condition=None >/dev/null
fi
if [ "$ON_DEMAND" = on ]; then on_demand_job; fi

# 5. Once a day at 4 am UK time, when the site is quietest, Cloud Scheduler starts the job. It still starts every day
#    since 30 Nov 2026, when the plan began to be worked out every other day: the day between takes the site's reads of
#    the last 48 hours into the verification record, writes the plan back, so the bucket's 2-day rule never removes it,
#    and runs the Bright Data step; and a calendar's "every other day" would run two days running at the end of each
#    odd-length month.
if $GCLOUD scheduler jobs describe "$SCHEDULE" --project "$PROJECT" --location "$REGION" >/dev/null 2>&1; then
    VERB=update
else
    VERB=create
fi
$GCLOUD scheduler jobs "$VERB" http "$SCHEDULE" --project "$PROJECT" --location "$REGION" \
    --schedule "0 4 * * *" --time-zone "Europe/London" --http-method POST \
    --uri "https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT}/jobs/${JOB}:run" \
    --oauth-service-account-email "$RUNNER" --quiet

# 6. The site runs the new image: the bucket lets go of the threads read on demand that it now holds.
if [ "$ON_DEMAND" = on ]; then
    CREDIBLE_RECS_ON_DEMAND_BUCKET="$ON_DEMAND_BUCKET" GCLOUD="$GCLOUD" .venv/bin/python -m engine.library forget-baked \
        || echo "The bucket kept the threads read on demand: the next deploy lets them go." >&2
fi

# 7. Every job runs the site's image (16 Oct 2026: revision 60's deploy stopped before the jobs step, and the cleanup
#    policy then deleted the image the jobs still ran, so the plan job and the reader failed with "Image not found"
#    for a day). A job left on another image is moved to the site's, before the policy below is applied.
for J in "$JOB" $( [ "$ON_DEMAND" = on ] && echo "$READER_JOB" ); do
    JOB_IMAGE="$($GCLOUD run jobs describe "$J" --region "$REGION" --project "$PROJECT" \
        --format='value(spec.template.spec.template.spec.containers[0].image)')"
    if [ "$JOB_IMAGE" != "$IMAGE" ]; then
        echo "The job $J ran $JOB_IMAGE, not the site's image: moved to $IMAGE." >&2
        $GCLOUD run jobs update "$J" --region "$REGION" --project "$PROJECT" --image "$IMAGE" --quiet >/dev/null
    fi
done

# 8. Only the newest site image is kept (Noemi, 14 Oct 2026, "Keep only the newest 1"): each image was about 1.15 GB,
#    most of it the open model, until the model left the image on 30 Nov 2026 (an estimate: well under Artifact
#    Registry's free 0.5 GB without it; the next build's size says). The policy (image_cleanup_policy.json) is
#    applied last, once every job runs the new image (step 7), since the first deploy is what creates the repository;
#    Google runs it about once a day.
$GCLOUD artifacts repositories set-cleanup-policies cloud-run-source-deploy --project "$PROJECT" --location "$REGION" \
    --policy deploy/cloudrun/image_cleanup_policy.json --no-dry-run --quiet >/dev/null

$GCLOUD run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" --format='value(status.url)'
