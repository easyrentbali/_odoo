FROM odoo@sha256:bbd1adfd309c51fe0f37bb5393cd7af7daf4b0618abffefea7809659a33d73a0
USER root
COPY requirements-odoo.txt /tmp/accounting-requirements.txt
RUN python3 -m pip install --break-system-packages --no-deps --require-hashes --only-binary=:all: -r /tmp/accounting-requirements.txt && python3 -m pip check
USER odoo
COPY --chown=odoo:odoo addons/ /opt/accounting-addons/
LABEL org.easyrent.odoomates-revision="8ec8fcac3047d7ee390681d2489537ee330cb919"

ARG EASYRENT_SOURCE_COMMIT
LABEL org.opencontainers.image.source="https://github.com/easyrentbali/odoo" org.opencontainers.image.revision="$EASYRENT_SOURCE_COMMIT" org.easyrent.migration="zeabur-20261221"
