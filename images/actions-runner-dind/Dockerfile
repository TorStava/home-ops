FROM docker:29.10.2-dind-rootless@sha256:e56c5ebc87cf108b571f65b11955793eeeda593c7ef40565e368a222c28f9ad9

USER root
RUN apk add --no-cache passt && pasta --version
USER rootless
