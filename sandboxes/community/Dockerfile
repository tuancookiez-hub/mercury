FROM python:3.11-slim

WORKDIR /app

# Architectural template — this image won't build cleanly until the rest
# of the repository is copied in. See HERMES_TIER.md.
COPY . .

# Community / Consumer tier: buyer chat only.
CMD ["hermes-buyer-dashboard"]
