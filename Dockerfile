FROM python:3.12-slim

ENV TZ=UTC PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

# Run as an ordinary user. 10001 owns the data and logs folders (install.sh sets that on the host).
RUN groupadd --gid 10001 bot \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin bot \
    && mkdir -p /app/data /app/logs && chown bot /app/data /app/logs
USER bot

EXPOSE 8000
CMD ["python", "-m", "app.cli", "serve"]
