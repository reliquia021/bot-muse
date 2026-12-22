FROM python:3.12-slim

# ffmpeg = motor do stream MP3
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot_muse.py painel.html ./

# Render (e similares) definem a porta na variável PORT
ENV PORT=8765
EXPOSE 8765
CMD ["python", "bot_muse.py"]
