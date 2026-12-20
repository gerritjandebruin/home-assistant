FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt
COPY app/ /app/
COPY models/ /app/models/
COPY rois.yaml /app/rois.yaml
WORKDIR /app
CMD ["python", "/app/main.py"]
