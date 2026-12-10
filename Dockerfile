FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Pinned for reproducibility (audit 2026-12-09). Revisit intentionally.
RUN pip install --no-cache-dir \
    fastapi==0.165.2 \
    uvicorn==0.56.0 \
    httpx==0.29.0 \
    mem0ai==2.2.1 \
    chromadb==1.5.9

COPY LICENSE /app/LICENSE
COPY THIRD_PARTY_NOTICES.md /app/THIRD_PARTY_NOTICES.md
COPY app.py /app/app.py
COPY deploy.py /app/deploy.py
COPY extract.py /app/extract.py
COPY prompts.json /app/prompts.json
COPY stats.py /app/stats.py
COPY web /app/web

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
