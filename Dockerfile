FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 subforge \
    && install -d -o subforge -g subforge /var/lib/subforge

WORKDIR /opt/subforge
COPY pyproject.toml README.md ./
COPY subforge ./subforge
RUN pip install --no-cache-dir .

ENV SUBFORGE_DATA_DIR=/var/lib/subforge SUBFORGE_MEDIA_DIR=/media SUBFORGE_HOST=0.0.0.0 PYTHONUNBUFFERED=1
USER subforge
EXPOSE 8080
CMD ["subforge"]
