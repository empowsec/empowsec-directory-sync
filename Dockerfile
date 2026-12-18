# syntax=docker/dockerfile:1
# empowsec-directory-sync container image. Multi-arch: the base image is a manifest list
# (linux/amd64, linux/arm64); build both with `docker buildx build --platform linux/amd64,linux/arm64 .`
#
# The base image is pinned by digest; Dependabot (docker ecosystem) proposes updates.
ARG PYTHON_IMAGE=python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ${PYTHON_IMAGE} AS build
# Until the EmpowSec Python client is on PyPI it comes from its GitHub release;
# afterwards: --build-arg EMPOWSEC_CLIENT="empowsec>=0.1.0,<0.2"
ARG EMPOWSEC_CLIENT="empowsec @ https://github.com/empowsec/empowsec-python/archive/refs/tags/v0.1.0.tar.gz"
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY pyproject.toml README.md LICENSE /src/
COPY src /src/src
RUN /opt/venv/bin/pip install "${EMPOWSEC_CLIENT}" \
 && /opt/venv/bin/pip install "/src[google]"

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="empowsec-directory-sync" \
      org.opencontainers.image.description="Keep EmpowSec users in sync with Microsoft Entra ID or Google Workspace" \
      org.opencontainers.image.vendor="EmpowSec Corporation" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.url="https://empowsec.com" \
      org.opencontainers.image.source="https://github.com/empowsec/empowsec-directory-sync" \
      org.opencontainers.image.version="0.1.0"
RUN groupadd --system --gid 10001 empowsec \
 && useradd --system --uid 10001 --gid empowsec --home-dir /data --no-create-home --shell /usr/sbin/nologin empowsec \
 && mkdir -p /config /data && chown empowsec:empowsec /data
COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EMPOWSEC_SYNC_CONFIG=/config/sync.yaml
USER 10001:10001
WORKDIR /data
VOLUME ["/data"]
ENTRYPOINT ["empowsec-directory-sync"]
CMD ["plan"]
