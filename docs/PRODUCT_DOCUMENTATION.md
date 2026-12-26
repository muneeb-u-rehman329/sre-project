# TrialRun Product Documentation

## 1. Product overview

TrialRun is a feature-flag and experimentation platform. Product teams can safely release features to selected users and measure whether a product change improves important metrics.

## 2. Purpose

The product provides one place to manage feature releases, run controlled A/B experiments, and review results. It is designed to help teams make decisions using measured evidence rather than guesswork.

## 3. Main users

- **Administrators** manage teams, users, settings, and API keys.
- **Editors** create and update flags and experiments.
- **Viewers** review dashboards and experiment results.
- **Applications** use the TrialRun SDKs to evaluate flags and send event data.

## 4. Main features

- Create feature flags with targeting rules and gradual rollouts.
- Turn a feature off quickly with a kill switch.
- Create experiments with multiple variants and assign eligible users consistently.
- Track events and compare experiment metrics.
- Review statistical results, sample-ratio checks, and guardrail alerts.
- View live activity, audit history, and service health dashboards.
- Keep organization and team data separated.

## 5. How it works

Administrators configure flags and experiments in the web dashboard. Applications evaluate flags through the SDK. Exposure and metric events enter the ingestion service, pass through Kafka, and are stored for analysis in ClickHouse. PostgreSQL stores management data and experiment results. The statistics service calculates results, while the React dashboard presents them to users.

The Docker demo initializes the services, creates sample users and experiments, loads 14 days of synthetic historical data, and starts a continuous synthetic event generator. The generated data is fictional and is intended for demonstration and testing.

## 6. Technologies

- **Frontend:** React, Vite, and Recharts
- **Backend:** Python, FastAPI, and SQLAlchemy
- **Storage and messaging:** PostgreSQL, ClickHouse, Redis, and Kafka
- **Deployment:** Docker Compose and Nginx
- **Monitoring:** Prometheus and Grafana
- **SDKs:** Python and JavaScript

## 7. Run the product

Install Git and Docker with the Docker Compose v2 plugin, then run these commands from a terminal:

```sh
git clone https://github.com/muneeb-u-rehman329/sre-project.git
cd sre-project
docker compose up -d --build
docker compose ps -a
```

The first build may take several minutes. Wait for the services to become healthy and for the one-time `init` and `seed` services to finish. The dashboard is at <http://localhost:8080>; the demo login is `admin@acme.test` with password `trialrun`. The API documentation is at <http://localhost:8080/docs>, Grafana at <http://localhost:3001>, and Prometheus at <http://localhost:9090>.

To stop the services and keep their data, run `docker compose down`. To remove all stored demo data and start over, run `docker compose down -v`, then start the stack again. **These credentials and settings are for local demonstration only; do not expose the demo stack publicly.**

### Run the frontend separately (optional)

Keep the Docker backend running. In a second terminal:

```sh
cd sre-project/frontend
npm ci
npm run dev
```

Open <http://localhost:5173>. Vite forwards API requests to the Docker services on port 8080. Node.js 20 LTS and npm are required for this option.

## 8. Testing

With the project dependencies installed, run the Python tests from the project root with `python -m pytest`. Run the JavaScript SDK tests with `cd sdk/javascript && npm test`.

## 9. Summary

TrialRun combines feature management, event collection, and experiment analysis in one demo platform. Docker Compose provides a repeatable way to start the full system and populate it with synthetic data for review.
