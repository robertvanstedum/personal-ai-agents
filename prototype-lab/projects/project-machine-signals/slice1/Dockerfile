FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Inside the shared network namespace of the Kafka container everything is on loopback.
ENV PYTHONPATH=/app MS_BOOTSTRAP=127.0.0.1:9092 MS_DSN=postgresql://ms:ms-local-only@127.0.0.1:5432/ms
ENTRYPOINT ["python", "-m", "ms"]
