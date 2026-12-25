# The backend image (spec 12b): the API, the worker and the migration all run from it,
# each with its own command in compose.yaml. Build context: the backend/ folder.
FROM python:3.13.18-slim

# No .pyc files in the image, and log lines appear at once.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Tesseract's English data for reading scanned pages (spec 03a). PyMuPDF has the OCR
# engine built in; the tesseract program only tells it where the data is.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

# The pinned libraries first, so a code change does not reinstall them.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as a normal user, never root.
RUN groupadd --gid 10001 finsight \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin finsight

# The folder for the search sorting model (spec 15c). compose.yaml puts a volume here,
# which takes over this owner, so the normal user can download into it.
RUN mkdir -p /models/reranker && chown finsight:finsight /models/reranker
# The download library's own files go there too, and it sends no usage statistics.
ENV HF_HOME=/models/reranker/huggingface \
    HF_HUB_DISABLE_TELEMETRY=1

USER finsight

EXPOSE 8000
# Starts uvicorn with API_PROCESSES processes (spec 15a).
CMD ["python", "start_api.py"]
