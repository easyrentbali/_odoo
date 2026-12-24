FROM odoo@sha256:bbd1adfd309c51fe0f37bb5393cd7af7daf4b0618abffefea7809659a33d73a0
USER root
COPY requirements-odoo.txt /tmp/accounting-requirements.txt
RUN python3 -m pip install --break-system-packages --no-deps --require-hashes --only-binary=:all: -r /tmp/accounting-requirements.txt && python3 -m pip check
RUN apt-get update -qq && apt-get install -y --no-install-recommends tesseract-ocr=5.3.4-1build5 tesseract-ocr-eng=1:4.1.0-2 && rm -rf /var/lib/apt/lists/*
COPY bank_parser/ /opt/erb-bank-parser/
RUN python3 -m venv --without-pip /opt/erb-bank-python && python3 -m pip --python /opt/erb-bank-python/bin/python install --require-hashes --only-binary=:all: -r /opt/erb-bank-parser/requirements.txt && python3 -m pip --python /opt/erb-bank-python/bin/python check
USER odoo
COPY --chown=odoo:odoo addons/ /opt/accounting-addons/
LABEL org.easyrent.odoomates-revision="8ec8fcac3047d7ee390681d2489537ee330cb919"

ARG EASYRENT_SOURCE_COMMIT
LABEL org.opencontainers.image.source="https://github.com/easyrentbali/_odoo" org.opencontainers.image.revision="$EASYRENT_SOURCE_COMMIT" org.easyrent.migration="zeabur-20261221"
