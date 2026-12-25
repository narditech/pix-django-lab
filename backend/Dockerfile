FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Shared libraries that the SQL Server driver loads (used on Azure only).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libodbc2 libkrb5-3 libgssapi-krb5-2 libltdl7 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN adduser --disabled-password --gecos "" appuser && chown -R appuser /app
USER appuser

EXPOSE 8000
# entrypoint.py: migrate + seed, then gunicorn (or the outbox publisher).
ENTRYPOINT ["python", "entrypoint.py"]
CMD ["api"]
