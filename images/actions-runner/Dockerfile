FROM docker.io/docker/compose-bin:v2.40.3@sha256:e39da8206cc48c6e2c99ce371935eef9d7eff7db600a993fd357de8b75621edf AS compose

# Renovate tracks the stock runner tag and digest in FROM.
FROM ghcr.io/actions/actions-runner:2.339.0@sha256:10b27a808cadac719f97ba54e0aad3f97de2809fae33a9d7c0e7173147952359

USER root

# Check against the binary keyring checksum in the GitHub CLI Linux install guide.
ARG GH_KEYRING_SHA256=6084d5d7bd8e288441e0e94fc6275570895da18e6751f70f057485dc2d1a811b
RUN set -eu; \
    key=/usr/share/keyrings/githubcli-archive-keyring.gpg; \
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o "$key"; \
    echo "$GH_KEYRING_SHA256  $key" | sha256sum -c -; \
    chmod 0644 "$key"; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=$key] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list; \
    apt-get update --error-on=any; \
    apt-get install -y --no-install-recommends \
        curl gh jq libxml2-utils make mysql-client postgresql-client \
        python3-pip python3-venv rsync shellcheck sqlite3 unzip wget zip; \
    rm -rf /var/lib/apt/lists/*

COPY --from=compose --chmod=0755 /docker-compose /usr/local/lib/docker/cli-plugins/docker-compose

USER runner
