# syntax=docker/dockerfile:1
# check=skip=InvalidDefaultArgInFrom
# (Parser directives only count above any other comment. The skip is for BASE_IMAGE, which has no default on
# purpose: see below.)

# The Home Assistant add-on image: the published hassette image plus the add-on glue
# (design/specs/129-ha-addon-v01/design.md, D3). Build from the repo root:
#   docker build -f docker/addon/Dockerfile --build-arg BASE_IMAGE=<hassette image> --build-arg VERSION=<v> .
# Required: no default, so a build that forgets it fails instead of extending the wrong image.
ARG BASE_IMAGE
ARG TARGETARCH

# Supervisor names arm64 "aarch64"; one stage per platform adds its io.hass.arch label, and the final stage
# picks the one for the platform being built.
FROM ${BASE_IMAGE} AS base-amd64
LABEL io.hass.arch=amd64

FROM ${BASE_IMAGE} AS base-arm64
LABEL io.hass.arch=aarch64

FROM base-${TARGETARCH}

ARG VERSION
LABEL io.hass.type=app \
      io.hass.version=${VERSION}

# The base image runs as uid 1000, but Supervisor mounts the add-on's folders root-owned and run.sh writes
# to /config (D5).
USER root

COPY docker/addon/ /app/docker/addon/

# hassette's owned state (hassette-state.db, hassette-auth.db and each app's store) lives in the add-on config folder, which users
# reach through Samba or the editor add-ons, so a refused file can be fixed by hand; /data is private to the add-on
# (design/specs/167-addon-state-in-config/design.md, D1, D3). An ENV here, unlike an export in run.sh, also reaches
# backup_pre.sh, which Supervisor runs with `docker exec`. run.sh and backup_pre.sh read the variable, never a
# literal path.
ENV HASSETTE__DATA_DIR=/config/data

# The start period must outlast the slowest start: every uv step timing out online and again offline, then
# hassette's own startup. tests/unit/test_addon_image.py fails when the uv timeouts outgrow it. 8126 is the
# port run.sh pins. A passing check
# ends the start period early, so a long one only delays noticing a start that never finishes (D14).
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=35m \
    CMD curl -fsS http://127.0.0.1:8126/api/health/live || exit 1

ENTRYPOINT ["tini", "--", "/app/docker/addon/run.sh"]
