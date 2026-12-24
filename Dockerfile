FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
COPY src/ ./src/
COPY quietpost.yaml ./

RUN pip install --no-cache-dir -e .

EXPOSE 8000

ENTRYPOINT ["uvicorn", "quietpost.api.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--loop", "asyncio"]
