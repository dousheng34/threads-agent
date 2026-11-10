FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir requests
COPY bot.py server.py persona_doushenggenshin.md style_doushenggenshin.md /app/
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
CMD ["python", "server.py"]
