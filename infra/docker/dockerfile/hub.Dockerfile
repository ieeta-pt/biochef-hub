# hub.py, as a container, for the commands that only talk to registries, such as
# `mirror` and `sitelist`. The build context is the repository's root:
#
#   docker build -f infra/docker/dockerfile/hub.Dockerfile -t biochef-hub .
#   docker run --rm biochef-hub mirror --help
#
# Building and testing recipes needs compilers, Emscripten and Docker, which are
# not here: those commands run in CI, or on a machine set up as the README says.
FROM python:3.12-slim-bookworm

WORKDIR /hub
COPY hub/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hub/ .

# Not root. /work is where a mounted folder goes, for the files a command reads
# and writes.
RUN useradd --create-home --uid 10001 hub \
 && install -d -o hub -g hub /work
USER hub
WORKDIR /work

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

ENTRYPOINT ["python", "/hub/hub.py"]
