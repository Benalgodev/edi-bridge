FROM python:3.12-slim
RUN apt-get update -qq && apt-get install -yqq --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src src
RUN pip install -q --no-cache-dir .
COPY demo demo
# Règles officielles téléchargées à la construction : le hub démarre ensuite sans Internet.
ENV EINVOICE_RULES_DIR=/rules
RUN python -c "from einvoice_core.schematron import _rules_file; _rules_file('ubl')" \
    && useradd --system hub
USER hub
CMD ["erp-hub", "run"]
