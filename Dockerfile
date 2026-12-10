FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as a non-root user with private writeable evidence directories.
RUN useradd --create-home appuser \
    && mkdir -p /app/instance/evidence /app/instance/demo-evidence /app/public/uploads/issues \
    && chown -R appuser:appuser /app/instance /app/public/uploads
USER appuser

EXPOSE 8000
CMD ["gunicorn", "-c", "gunicorn.conf.py", "app:app"]
