FROM python:3.12-slim
# JavaScript runtime for YouTube (distro Node packages are often too old)
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[bot]"
RUN useradd -m bot
USER bot
ENV PYTHONUNBUFFERED=1 SNAGBOX_DIR=/tmp/snagbox
CMD ["dl", "bot"]
