FROM docker:29.10.2-dind-rootless@sha256:050be9f76fef6484506bdafa3ff56fe4632d37dbc0c6ae961cf85be06a89da1a

USER root
RUN apk add --no-cache passt && pasta --version
USER rootless
