FROM python:3.12.16-alpine3.24
RUN apk upgrade --no-cache && apk add --no-cache git \
    && addgroup -g 10001 app && adduser -D -u 10001 -G app app
WORKDIR /app
COPY --chown=0:0 --chmod=0444 requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=0:0 --chmod=0444 VERSION core.py staging.py blueprint.py worker.py heartbeat.py swarm.py scheduler.py growth.py billing.py gateway.py gateway_db.py gateway_role.sql resilience.py public_gateway.py identity.py customer_api.py customer_reader.sql billing_reconciler.py payg.py revenue.py control_center.py hunter_capabilities.py telemetry.py observability.py dashboard.html dashboard.css dashboard.js schema.sql ./
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn","core:app","--host","0.0.0.0","--port","8000"]
