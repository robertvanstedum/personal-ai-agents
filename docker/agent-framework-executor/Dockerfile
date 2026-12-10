# Retained local base must already contain Python 3.12, git and runtime dependencies.
# No registry access, package installation or credential material in this build.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER 0
COPY core /opt/executor/core
COPY services /opt/executor/services
COPY vendor/claude /opt/claude/claude
RUN test -x /usr/local/bin/python && test -x /usr/bin/git && test -x /opt/claude/claude && mkdir -p /home/executor /work /state && chown 65531:65531 /home/executor /work /state
ENV HOME=/home/executor PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/executor
WORKDIR /opt/executor
USER 65531:65531
ENTRYPOINT ["/usr/local/bin/python", "-m", "core.mc_delegation_runner.cli"]
CMD ["run", "--host-config", "/config/host.json", "--subscription-research", "--executor-token-file", "/run/executor/door-token"]
