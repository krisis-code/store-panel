FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --only-binary :all: -r requirements.txt && useradd --uid 10001 --no-create-home panel
COPY store.py instagram.py plesk.py cloudflare.py panel.py ./
COPY templates templates
COPY static static
USER panel
ENV STORE_KEYS=/keys PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8000), 3)"]
CMD ["python", "panel.py"]
