FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --uid 10001 app
USER 10001
ENV OMP_NUM_THREADS=1 PYTHONUNBUFFERED=1
EXPOSE 8000
# The same image is a twin worker or the engine; the manifests choose. No data is baked in.
CMD ["fleettwin", "worker", "--host", "0.0.0.0", "--port", "8000"]
