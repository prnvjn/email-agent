# Hosted web service image (Render free web service).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=10000

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN pip install --no-cache-dir --no-deps . && useradd --create-home --uid 10001 app
USER app

EXPOSE 10000

# Render sets PORT. Secrets (DATABASE_URL, OPENROUTER_API_KEY, TICK_SECRET) come from the environment.
CMD ["python", "-m", "email_agent", "serve"]
