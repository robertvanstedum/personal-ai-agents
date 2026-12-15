FROM minimoi-staging/handoff-exhibit:20261214
COPY core/ /app/core/
COPY minimoi_portal/ /app/minimoi_portal/
ARG FLOW_SOURCE
ENV MINIMOI_CARD_READS=1 MINIMOI_FLOW_SOURCE=$FLOW_SOURCE
