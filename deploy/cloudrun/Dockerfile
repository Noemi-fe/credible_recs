# The credible recs site on Google Cloud Run (Noemi, 12 Oct 2026). deploy/cloudrun/DEPLOY.md explains every step.
#
# Built from the private bundle deploy/cloudrun/make_context.py writes (the code at a commit, and the saved library the
# answers read), inside Noemi's own Google Cloud project, so the image is private to it: the library is Reddit text and
# is never public. No secret is used while building; the Hugging Face token for feedback uploads is given at run time
# from Secret Manager. The same image runs the daily pre-check of the quotes answers show (13 Oct 2026): a Cloud Run
# job whose command is `python -m engine.precheck` instead of the CMD below (deploy.sh).
#
# Module 1's open model isn't in the image since 30 Nov 2026 (the 80/20 round, D4): the site runs with
# CREDIBLE_RECS_QUERY_MODEL=off (deploy.sh), as the jobs always have, and understands requests by its rules alone,
# which is most likely what the live site did already (its logs show the model never loads). Until then this file
# installed llama-cpp-python and downloaded the model (Qwen2.5 1.5B Instruct, a 1.1 GB file, most of the image), each
# step falling back to a warning when it failed, so a build could leave the model out with no more than a line in its
# log. Every step here now fails the build when it fails. To bring the model back, revert this commit and take the
# switch out of deploy.sh.
FROM python:3.12-slim

RUN useradd --create-home --uid 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
# Two malloc arenas at most (5 Nov 2026, the site's memory review): on Linux every thread that allocates gets an arena of
# its own and memory freed in one is seldom given back, and the site runs 8 answers and the ping's reads at once. Not
# measurable on a Mac, so read Cloud Monitoring's memory after the first deploy (DEPLOY.md, The site's memory). The
# daily jobs run this image too and are not slowed by it.
ENV MALLOC_ARENA_MAX=2
# Made by the user itself: a WORKDIR Docker creates belongs to root, and the install below writes into it.
RUN mkdir -p /home/user/app
WORKDIR /home/user/app
COPY --chown=user . .

# The engine and the two packages it needs, with huggingface_hub (the [deploy] extra) for the feedback uploads.
RUN pip install --user -e ".[deploy]"

# Cloud Run tells the server its port in PORT (8080). Public mode answers only CREDIBLE_RECS_ALLOWED_HOSTS.
ENV PORT=8080
CMD ["sh", "-c", "exec python -m engine.web --public --port ${PORT}"]
