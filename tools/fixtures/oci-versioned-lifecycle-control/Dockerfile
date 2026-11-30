# Generic public synthetic reference; no private application source.
FROM scratch
ARG VERSION
ARG REVISION
LABEL org.opencontainers.image.title="Foundry OCI lifecycle control" \
      org.opencontainers.image.version=${VERSION} \
      org.opencontainers.image.revision=${REVISION} \
      org.opencontainers.image.source="https://github.com/SemperSupra/truenas-app-foundry" \
      org.opencontainers.image.description="Public synthetic lifecycle qualification only"
COPY --chown=65532:65532 control /control
USER 65532:65532
EXPOSE 8080
HEALTHCHECK --interval=2s --timeout=3s --retries=8 CMD ["/control","health"]
ENTRYPOINT ["/control"]
