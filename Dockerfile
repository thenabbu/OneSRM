FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12.17@sha256:10787c682e4184e4f290de1171fd4703dc63de99221f10fe1c99002ce7fa9acc /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# git: needed by uv to resolve the blobatar git dependency (not present in slim image)
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
# WITH_PLAYWRIGHT=1 ships the archived browser fallback (playwright wheel +
# headless Chromium + its shared libs); the default 0 leaves all three out —
# see README "Playwright fallback (archived)". Declared before uv sync so the
# extra rides the same cache-mounted layer.
ARG WITH_PLAYWRIGHT=0
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$WITH_PLAYWRIGHT" = "1" ]; then \
        uv sync --frozen --no-dev --no-install-project --extra browser; \
    else \
        uv sync --frozen --no-dev --no-install-project; \
    fi

# Drop OpenCV: 153 MB of the 410 MB venv that the captcha path never uses.
# ddddocr pulls opencv-python-headless in, and that wheel is cv2.abi3.so plus a
# .libs dir holding libopenblas and the whole ffmpeg stack. The only call
# OpenSRM makes is DdddOcr(beta=True).classification(), which runs on
# PIL + numpy + onnxruntime; cv2 is touched only by ddddocr's detection and
# slide engines, and neither is ever constructed here. Verified by running the
# same captcha through the full image and through a pruned one: identical read.
# ddddocr imports cv2 eagerly (preprocessing/color_filter.py), so a stub module
# satisfies the import and raises a named ImportError on any real attribute use
# rather than an AttributeError deep inside a submitted coroutine.
# common_det.onnx (20 MB) and common_old.onnx (13 MB) are loaded only by the
# det=True and beta=False engines; beta=True reads common.onnx and nothing else.
# The prune runs in the BUILDER on purpose: deleting these after the runtime
# COPY would leave the bytes in the COPY layer and the image would not shrink.
RUN SP=$(/app/.venv/bin/python -c 'import site; print(site.getsitepackages()[0])') \
 && rm -rf "$SP/cv2" "$SP/opencv_python_headless.libs" "$SP"/opencv_python_headless-*.dist-info \
           "$SP/ddddocr/common_det.onnx" "$SP/ddddocr/common_old.onnx" \
 && printf '%s\n' \
      '"""Stand-in for OpenCV: this image ships ddddocr without it. See Dockerfile."""' \
      '' \
      'def __getattr__(name):' \
      '    raise ImportError(' \
      '        "cv2." + name + " is unavailable: this image ships ddddocr without"' \
      '        " OpenCV, so only classification() is supported.")' \
      > "$SP/cv2.py"

ENV PATH="/app/.venv/bin:$PATH"
# Headless shell only, cache-mounted so uv.lock bumps don't force a 278MB
# re-download. ffmpeg is dropped afterwards: Playwright only uses it for video
# recording, which OpenSRM never does. Empty /ms-playwright (off) still copies
# through so the runtime stage's COPY has a source either way.
RUN --mount=type=cache,target=/root/.cache/ms-playwright,sharing=locked \
    mkdir -p /ms-playwright \
    && if [ "$WITH_PLAYWRIGHT" = "1" ]; then \
        PLAYWRIGHT_BROWSERS_PATH=/root/.cache/ms-playwright playwright install --only-shell chromium \
        && cp -a /root/.cache/ms-playwright/. /ms-playwright/ \
        && rm -rf /ms-playwright/ffmpeg-*; \
    fi

# -- Stage 2: Runtime -- (same verified digest as builder)
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

# Re-declared for the runtime stage: gates the Chromium shared-library stack
# and the chromium symlink below (0 = the shipped default).
ARG WITH_PLAYWRIGHT=0

LABEL org.opencontainers.image.title="OpenSRM" \
      org.opencontainers.image.description="Self-hosted attendance dashboard for the SRM Student Portal" \
      org.opencontainers.image.url="https://github.com/thenabbu/OpenSRM" \
      org.opencontainers.image.source="https://github.com/thenabbu/OpenSRM" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.vendor="thenabbu"

# Security patches from the Debian security repo that landed after the pinned
# base image was published. Without this the image keeps apt 3.0.3 forever and
# trivy reports CVE-2026-109518 (fix available: 3.0.4) on every scan. The
# digest pin is still what makes builds reproducible; this brings the patched
# packages the pin cannot know about yet.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

# Chromium's shared-library stack — only for WITH_PLAYWRIGHT=1; the pure-HTTP
# pipeline needs none of it (this layer was 250 MB uncompressed / 81 MB
# compressed on every pull).
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    if [ "$WITH_PLAYWRIGHT" = "1" ]; then \
        apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
        libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 \
        libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libasound2 \
        libatspi2.0-0 libx11-xcb1 fonts-liberation; \
    fi

# Base image's system setuptools 79.0.1 vendors wheel 0.45.1 and
# jaraco.context 5.3.0 — both flagged HIGH by trivy (the app runs from
# /app/.venv and never touches setuptools, but it sits in the scanned
# layer). Bump setuptools+wheel to current.
#
# pip is upgraded too, and that reverses the old note here. The base ships pip
# 26.2.2, whose vendored libs are urllib3 2.7.0 / msgpack 1.1.2 / setuptools
# 70.3.0, and pip ships a bom.cdx.json declaring exactly those versions —
# which trivy reads as 5 HIGH findings even though setuptools on disk is
# 84.2.1 and the app's venv has fixed urllib3. Bumping to pip 26.3 vendors
# urllib3 2.8.0 / msgpack 1.2.4 and regenerates that BOM, so all five clear
# without touching the app's dependencies at all.
# pip 26.3's own bom.cdx.json still declares setuptools 70.3.0 (verified:
# on-disk 84.2.1, BOM 70.3.0), so trivy reports a CVE for a version that is not
# installed. That file is pip's bookkeeping manifest, not a runtime component —
# the app never imports it — so it goes rather than the finding being ignored.
RUN pip install --no-cache-dir -U setuptools wheel \
 && pip install --no-cache-dir -U pip==26.3 \
 && rm -f /usr/local/lib/python3.14/site-packages/pip/_vendor/bom.cdx.json

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /ms-playwright /ms-playwright

RUN if [ "$WITH_PLAYWRIGHT" = "1" ]; then \
        ln -sf "$(find /ms-playwright -name chrome-headless-shell -type f | head -1)" /usr/local/bin/chromium; \
    fi

ENV CHROMIUM_PATH=/usr/local/bin/chromium
ENV PATH="/app/.venv/bin:/usr/local/bin:/usr/bin:/bin"
ENV LOG_LEVEL=INFO
# the process is dropped to opensrm, whose passwd entry has no home dir, so
# HOME would stay /root and gunicorn's arbiter logs
# "Control server error: Permission denied: '/root/.gunicorn'" on every boot.
# /tmp is the tmpfs the hardened compose mounts — writable in both phases.
ENV HOME=/tmp
WORKDIR /app

COPY . .

# Non-root runtime. The old comment here claimed Playwright needs root; it
# does not — app/app.py _get_browser() always passes --no-sandbox, so headless
# Chromium runs fine as an unprivileged user (proved in the built image).
#
# No USER directive: entrypoint.sh must start as ROOT to chown the data volume
# (every existing volume is root-owned from the root-era image), then it drops
# to opensrm with setpriv and execs CMD in place — so PID 1 ends up non-root
# with CapEff cleared, and nothing after that line ever runs as root.
# absolute paths: the runtime ENV PATH above drops /usr/sbin
RUN /usr/sbin/groupadd --gid 10001 opensrm \
    && /usr/sbin/useradd --uid 10001 --gid opensrm --no-create-home opensrm

EXPOSE 8080

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "-w", "1", "--threads", "8", "-t", "120", "--worker-class", "gthread", "-b", "0.0.0.0:8080", "app.app:app"]
