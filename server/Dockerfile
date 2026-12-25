FROM denoland/deno:bin AS deno

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
RUN pip install --no-cache-dir "yt-dlp[default]"
COPY server.py /app/server/server.py
ENV HOST=0.0.0.0 PORT=8765 BEHIND_PROXY=1 HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER nobody
CMD ["python", "/app/server/server.py"]
