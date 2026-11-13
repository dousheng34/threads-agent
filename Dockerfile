FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir requests pillow
COPY bot.py server.py admin.py persona_*.md style_*.md business_*.md vocab_*.md /app/
COPY fonts/ /app/fonts/
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
CMD ["python", "server.py"]
