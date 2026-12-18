# The hubspot-crm connector at a company's site, behind Knovas Link (connector protocol 2.0, reading only), written by the
# connector kit's generator. Built from the folder that holds KnovasConnectorKit, so the kit is in the context:
#   docker build -f KnovasConnectorKit/examples/hubspot-crm/connector/Dockerfile -t hubspot-crm-connector:0.1.0 .
# No secret is in the image: the source's credential comes from the site's knovas-hubspot-crm.env at run time, the
# component's token from Link's volume. The image is not built when the conformance report is not this package's.
FROM python:3.11-slim

WORKDIR /app
COPY KnovasConnectorKit/examples/hubspot-crm/connector/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY KnovasConnectorKit/ /tmp/knovas-connector-kit/
RUN pip install --no-cache-dir --no-deps --no-build-isolation /tmp/knovas-connector-kit \
    && rm -rf /tmp/knovas-connector-kit \
    && python -c "from knovas_connector_kit import contracts; contracts.schemas()"

COPY KnovasConnectorKit/examples/hubspot-crm/connector/src/ ./src/
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1
RUN printf '#!/bin/sh\nexec python -m knovas_connector_hubspot_crm "$@"\n' > /usr/local/bin/knovas-connector-hubspot-crm \
    && chmod 755 /usr/local/bin/knovas-connector-hubspot-crm \
    && python -c "import sys; from knovas_connector_hubspot_crm.connector import PACKAGE_DIR; from knovas_connector_kit.rest.connector import conformance_stamp; s = conformance_stamp(PACKAGE_DIR); print('conformance', s.report_sha256, s.problem or 'ok'); sys.exit(1 if s.problem else 0)"

RUN useradd --system --uid 10004 --no-create-home connector
USER connector

ENTRYPOINT ["knovas-connector-hubspot-crm"]
CMD ["serve"]
