# The studies registry. One image, two APIs:
#
#   members    the editor's, on 8080, behind the central proxy
#   internal   the coordinator's, on 8081, over mutual TLS, on a network with the
#              coordinator only. It updates the database at start and alone holds
#              the statement key.
#
# The build context is the repository's root:
#
#   docker build -f infra/docker/dockerfile/studies.Dockerfile -t biochef-studies .
#   docker run --rm --env-file .env biochef-studies members
FROM python:3.12-slim-bookworm

WORKDIR /hub
COPY hub/studies/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The site list's code checks the list that node decisions are verified against.
COPY hub/sitelist/ sitelist/
COPY hub/studies/ studies/

RUN useradd --no-create-home --uid 10001 studies
USER studies

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/hub

EXPOSE 8080 8081
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-m", "studies", "health"]
ENTRYPOINT ["python", "-m", "studies"]
CMD ["members"]
