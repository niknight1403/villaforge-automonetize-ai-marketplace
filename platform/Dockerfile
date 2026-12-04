FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 app && useradd -u 10001 -g app -m app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY core.py blueprint.py worker.py heartbeat.py swarm.py scheduler.py growth.py billing.py gateway.py resilience.py public_gateway.py identity.py customer_api.py customer_reader.sql billing_reconciler.py payg.py revenue.py control_center.py telemetry.py observability.py dashboard.html dashboard.css dashboard.js schema.sql ./
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn","core:app","--host","0.0.0.0","--port","8000"]
