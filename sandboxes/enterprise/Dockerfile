FROM python:3.11-slim

WORKDIR /app

# Architectural template — this image won't build cleanly until the rest
# of the repository is copied in. See HERMES_TIER.md.
COPY . .

# Enterprise tier: full merchant dashboard (Pro + Enterprise features).
# Override the CMD at runtime to launch hermes-acp-server instead — see
# docker-compose.yml.
CMD ["hermes-merchant-dashboard"]
