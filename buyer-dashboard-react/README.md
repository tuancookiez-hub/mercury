# Mercury Buyer Dashboard (React)

React + TypeScript + Vite frontend for the NemoHermes buyer experience.

This is the modern UI variant of the buyer dashboard. The production demo currently runs the Python-served HTML version at `src/hermes-skills/shopper/static/buyer_dashboard.html` on port 8095. This React app is the next-gen replacement, built with:

- **React 19** + **TypeScript**
- **Vite** (Oxc compiler)
- **Bun** (package manager + runtime)

## Develop

```bash
cd buyer-dashboard-react
bun install
bun run dev
```

The dev server proxies API calls to the Python buyer dashboard backend at `http://127.0.0.1:8095`.

## Build

```bash
bun run build
```

Output goes to `dist/` (gitignored).
