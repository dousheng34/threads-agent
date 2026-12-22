FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir requests pillow fonttools
COPY bot.py server.py admin.py carousel.py photo_studio.py portfolio_studio.py office_3d.py quality_gate.py campaigns.py editorial_schedule.py accounts.py evolve.py backup.py auto_meme.py scout_brief.py healthcheck.py analyst.py comment_manager.py photo_manager.py coordinator.py ops_api.py persona_*.md style_*.md business_*.md vocab_*.md /app/
COPY scout/ /app/scout/
COPY agents/ /app/agents/
COPY rich_media.py video_tools.py openai_provider.py /app/
COPY knowledge_notebooks/ /app/knowledge_notebooks/
COPY fonts/ /app/fonts/
COPY assets/ /app/assets/
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
CMD ["python", "server.py"]
