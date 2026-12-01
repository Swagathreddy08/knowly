FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN addgroup --system knowly && adduser --system --ingroup knowly knowly
COPY pyproject.toml ./
RUN pip install --no-cache-dir . && mkdir -p /app/uploads /app/data
COPY app ./app
RUN chown -R knowly:knowly /app
USER knowly

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

