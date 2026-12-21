# A sync component: one deployable connection between a company's source and its Brain (connector protocol v1).
# Build from the repository's root, so that the connector kit (KnovasConnectorKit) is in the context; the mapping runner
# comes from the private knowledge base, read with a build secret that stays in no layer:
#   docker build --secret id=kb_read_token,env=KB_READ_TOKEN -f KnovasPlatform/components/sync_component/Dockerfile \
#     -t sync-component:0.1.0 .
# or with the repository's compose file: docker compose --env-file knovas.env --profile sync-component build sync-component
# Dockerfile.dockerignore beside this file lets only what the image needs into that context.

# kustomize for the runner's kustomize_build extractor (V1-G6). Without it a kustomization is read as files, its
# patches and components are not applied, and a mapping that needs them (a company's `runtime` mapping) is stopped.
# Pinned: the archive must match the SHA-256 the release publishes in its checksums.txt (kustomize/v5.4.3, taken
# 2026-11-06) before anything in it is unpacked or run; never piped from curl into tar. This stage keeps curl out of
# the image. To bump: change the version and both checksums together (tests/test_sync_component_image.py).
FROM python:3.11-slim AS kustomize
ARG KUSTOMIZE_VERSION=5.4.3
ARG KUSTOMIZE_SHA256_AMD64=3669470b454d865c8184d6bce78df05e977c9aea31c30df3c669317d43bcc7a7
ARG KUSTOMIZE_SHA256_ARM64=1b515578b0af12c15d9856720066ce2fe66756d63785b2cbccaf2885beb2381c
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
      amd64) sha="$KUSTOMIZE_SHA256_AMD64" ;; \
      arm64) sha="$KUSTOMIZE_SHA256_ARM64" ;; \
      *) echo "kustomize: no pinned checksum for $arch" >&2; exit 1 ;; \
    esac; \
    tgz=/tmp/kustomize.tar.gz; \
    curl -fsSL -o "$tgz" \
      "https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/kustomize_v${KUSTOMIZE_VERSION}_linux_${arch}.tar.gz"; \
    echo "$sha  $tgz" | sha256sum -c -; \
    tar -xzf "$tgz" -C /usr/local/bin kustomize; \
    rm -f "$tgz"; \
    /usr/local/bin/kustomize version

FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY KnovasPlatform/components/sync_component/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The same release of the runner as the Platform's image (docbridge_integration/Dockerfile). The component needs
# 0.3.2 or later: `affected --source github` for «bei neuen Commits» (KG-2); the build stops on any other version.
# 0.3.3 adds the `records` extractor (J-3) and the runner's 429 handling (KG-2).
# 0.3.5 (17 Dec 2026) adds the SS-1673 speed-ups: four writers, weekly last_seen, a spread provenance refresh.
# 0.3.7 (18 Dec 2026, SS-1717) pulls the company's package from the Brain (`package pull`, SYNC_PACKAGE_FROM_BRAIN);
# 0.3.6 (SS-1706) names the mappings an apply left undone (`retry`), so the others count as synced.
# 0.3.8 (21 Dec 2026, SS-1706) continues a stopped apply (`apply --resume`) and says at once when a long read or apply starts.
ARG BRAIN_RUNNER_VERSION=0.3.8
ARG BRAIN_RUNNER_GIT_REF=6e4cc1f9bb99e2192215a040a96ec878206a3c60
RUN --mount=type=secret,id=kb_read_token,required=true \
    git config --global url."https://x-access-token:$(cat /run/secrets/kb_read_token)@github.com/".insteadOf "https://github.com/" \
    && pip install --no-cache-dir --no-deps \
       "brain-runner @ git+https://github.com/Seifeddini/KnowledgeBase.git@${BRAIN_RUNNER_GIT_REF}#subdirectory=scripts/brain_runner" \
    && git config --global --unset-all url."https://x-access-token:$(cat /run/secrets/kb_read_token)@github.com/".insteadOf \
    && python -c "import brain_runner, os; assert brain_runner.__version__ == os.environ['BRAIN_RUNNER_VERSION'], brain_runner.__version__; print('brain-runner', brain_runner.__version__)"

COPY --from=kustomize /usr/local/bin/kustomize /usr/local/bin/kustomize
RUN kustomize version

# The connector kit, the base of the GitHub connector of protocol 2.0 (src/sync_component/github_v2.py), from its own
# folder. Its dependencies are pinned in requirements.txt above, so it is installed without them, and built with the
# base image's setuptools (nothing more is downloaded). The contracts are checked against their lock here, so an image
# whose contract files changed on the way (CRLF) is not built.
COPY KnovasConnectorKit/ /tmp/knovas-connector-kit/
RUN pip install --no-cache-dir --no-deps --no-build-isolation /tmp/knovas-connector-kit \
    && rm -rf /tmp/knovas-connector-kit \
    && python -c "from importlib.metadata import version; from knovas_connector_kit import connector, contracts; contracts.schemas(); print('kit', version('knovas-connector-kit'))"

COPY KnovasPlatform/components/sync_component/src/ ./src/
# The GitHub connector's declaration names the conformance report committed beside it; the image is not built when the
# report is not this package's (connector protocol 2.0: never a zero hash in a running declaration).
RUN PYTHONPATH=/app/src python -c "import sys; from sync_component import github_v2 as g; s = g.conformance_stamp(); print('conformance', s.report_sha256, s.problem or 'ok'); sys.exit(1 if s.problem else 0)"
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 SYNC_DATA_DIR=/data

RUN useradd --system --uid 10001 component && mkdir -p /data && chown component /data
USER component
VOLUME /data

ENTRYPOINT ["python", "-m", "sync_component"]
