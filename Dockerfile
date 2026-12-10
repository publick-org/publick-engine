# syntax=docker/dockerfile:1
# The engine as a container image, in two flavors, chosen by the FLAVOR build argument:
#
#   recordings (the default)  the steps that find and transcribe a town's meeting recordings
#                             (pipeline.fetch_recordings): what requirements.txt and requirements-recordings.txt lock
#                             by hash, ffmpeg, git, and Whisper's model.
#   daily                     a town's whole run (pipeline.network run: fetch, build, checks, publish): what
#                             requirements-dev.txt locks by hash (requirements.txt's, with pytest and Playwright for the
#                             site's checks), Playwright's headless Chromium with the system packages and fonts it
#                             needs (its share cards and the site's browser checks), git, and Tesseract and pdftoppm
#                             (pipeline.document_archive reads scanned documents with them). No Whisper or ffmpeg.
#
#   git checkout v1.126.0
#   docker build --build-arg ENGINE_VERSION=v1.126.0 -t publick-engine:v1.126.0 .
#   docker build --build-arg ENGINE_VERSION=v1.126.0 --build-arg FLAVOR=daily -t publick-engine:v1.126.0-daily .
#   docker run --rm -v "$PWD/network:/network" -e PUBLICK_TOWN_DIR=/network/towns/lowell-ma \
#     publick-engine:v1.126.0 python -m pipeline.fetch_recordings --town lowell --hours 4
#
# Build it from a release tag, so the image is what that release tested, with BuildKit (the default builder), which
# builds only the stages the flavor needs. A network's folder is mounted whole, so its defaults/ are read with the
# town's config; it must be writable by the image's user (uid 10001), or run with --user. Nothing needs the image: a
# town runs the same from a checkout (docs/stand-alone.md). The model is read from the image, never downloaded when a
# job runs (HF_HUB_OFFLINE). A job given a share of a larger machine's cores sets WHISPER_THREADS (recordings) or
# PYTEST_XDIST_AUTO_NUM_WORKERS (daily: the site's checks) to them.

ARG FLAVOR=recordings

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/huggingface

# git checks out a network's town folders, in folders owned by whoever mounted them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

WORKDIR /engine

FROM base AS recordings-dependencies

# ffmpeg reads recordings' audio (pipeline/transcribe.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-recordings.txt ./
RUN pip install --require-hashes -r requirements.txt -r requirements-recordings.txt

# Whisper's model at the revision pipeline/transcribe.py pins (MODEL_REPO, MODEL_REVISION), with the files
# faster-whisper reads.
COPY pipeline/transcribe.py /tmp/transcribe.py
RUN python - <<'PY' && chmod -R a+rX "$HF_HOME" && rm /tmp/transcribe.py
import importlib.util
from huggingface_hub import snapshot_download
spec = importlib.util.spec_from_file_location("transcribe", "/tmp/transcribe.py")
transcribe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transcribe)
snapshot_download(transcribe.MODEL_REPO, revision=transcribe.MODEL_REVISION,
                  allow_patterns=["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"])
PY
ENV HF_HUB_OFFLINE=1

FROM base AS daily-dependencies

# requirements-dev.txt locks requirements.txt's packages too, at the same versions, by hash.
COPY requirements-dev.txt ./
RUN pip install --require-hashes -r requirements-dev.txt

# Chromium's headless shell at the build Playwright's version pins (every launch is headless: the full browser isn't
# used), where every user can read it, with its system packages and the fonts of other alphabets (Playwright's
# --with-deps, as the engine's CI installs them). Playwright's own Node needs libatomic, which the slim image lacks.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH"

# Tesseract (English) and pdftoppm (poppler-utils) read a scanned document's pages (pipeline/document_archive.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng poppler-utils \
    && rm -rf /var/lib/apt/lists/*

FROM ${FLAVOR}-dependencies AS engine

COPY . .
RUN python -m compileall -q pipeline

ARG ENGINE_VERSION=unreleased
ARG FLAVOR
# The engine's modules importable from any folder: a job runs its town's steps from the town's folder.
ENV PUBLICK_ENGINE_VERSION=${ENGINE_VERSION} \
    PUBLICK_IMAGE_FLAVOR=${FLAVOR} \
    PYTHONPATH=/engine
LABEL org.opencontainers.image.title="publick-engine" \
      org.opencontainers.image.version="${ENGINE_VERSION}" \
      org.opencontainers.image.source="https://github.com/publick-org/publick-engine" \
      org.opencontainers.image.licenses="MIT"

RUN useradd --create-home --uid 10001 publick
USER publick
