# Lane B API + dashboard image. Synthetic data only. CI-only, no CD.
# Build:  docker build -t healthcare-recovery-dashboard .
# API:    docker run -p 8000:8000 healthcare-recovery-dashboard api
# UI:     docker run -p 8501:8501 -e LANE_B_API_URL=http://host.docker.internal:8000 healthcare-recovery-dashboard dashboard

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements-dashboard.txt requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements-dashboard.txt

COPY . .

EXPOSE 8000 8501

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
