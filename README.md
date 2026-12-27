# Twiggy Genie 🍃

**An AI-powered food ordering assistant built with FastAPI, MCP, and PostgreSQL.**

Tell Genie what you want to eat. It finds restaurants, checks menus, respects your dietary preferences, and helps you place orders with explicit confirmation.

**[Live Demo](https://twiggy-genie-dmt0.onrender.com) · [GitHub Repository](https://github.com/Sushit-prog/twiggy-genie)**

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP-5865F2)
![Ruff](https://img.shields.io/badge/Code%20Quality-Ruff-D7FF64?logo=ruff&logoColor=black)

## What can it do?

- 💬 **Chat naturally** — Ask for food using everyday language.
- 🍽️ **Find restaurants and dishes** — Search menus based on your preferences.
- 🥗 **Respect dietary needs** — Supports vegetarian, Jain, eggetarian and non-vegetarian diets.
- ⚠️ **Avoid allergens** — Filters dishes based on your specified allergens.
- 💰 **Stay within budget** — Checks your budget before allowing an order.
- 🛒 **Manage your cart** — Add, update and remove items.
- 🔐 **Confirm before ordering** — Every order requires an explicit approval. No accidental purchases.
- 📦 **Track orders** — Follow the order lifecycle from placement to delivery.

## See it in action

Try asking Genie:

- "Find me a spicy vegetarian dinner under ₹350."
- "Show me Jain restaurants in Bengaluru."
- "I want something without peanuts."
- "Add two portions of paneer tikka to my cart."
- "Show me my cart and estimated total."

## How it works

Twiggy Genie uses an AI agent connected to a real backend through MCP (Model Context Protocol).

- **Frontend:** Simple web interface built with HTML, CSS and JavaScript.
- **Backend:** FastAPI handles authentication, restaurant search, carts and orders.
- **AI Agent:** Understands requests and coordinates the available tools.
- **MCP:** Connects the agent to backend functionality through Streamable HTTP.
- **Database:** PostgreSQL 16 stores users, restaurants, menus, carts and orders.

The default agent uses deterministic intent parsing. Optional OpenAI-compatible and Google Gemini providers are also supported.

## Safety comes first

Ordering food involves more than generating a convincing response.

Twiggy Genie includes:

- Server-side dietary, allergen and budget enforcement.
- User-specific authentication and data isolation.
- Signed, expiring, single-use order confirmations.
- Database-level protection against unauthorized order creation.
- Explicit approval before an order is placed.
- Protection against cart changes after order preview.

The AI agent cannot bypass these backend checks simply by generating a different response.

## Tech Stack

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| Backend | FastAPI, Uvicorn |
| Agent | Python, deterministic parser, optional LLM providers |
| Tool integration | MCP, Streamable HTTP |
| Database | PostgreSQL 16, SQLAlchemy |
| Migrations | Alembic |
| Frontend | HTML, CSS, JavaScript |
| Testing | Pytest, Ruff |
| Deployment | Render, Neon |

## Run locally

**Prerequisites:** Python 3.11+, [uv](https://docs.astral.sh/uv/) and PostgreSQL 16 (Docker or Neon).

**1. Clone the repository**

```bash
git clone https://github.com/Sushit-prog/twiggy-genie.git
cd twiggy-genie
```

**2. Install dependencies**

```bash
uv sync --extra dev
```

**3. Configure environment variables**

```powershell
Copy-Item .env.example .env
```

Update `.env` with your PostgreSQL connection strings and required authentication secrets. See `.env.example` for the complete configuration.

**4. Start PostgreSQL and initialize the database**

```bash
docker compose up -d
uv run twiggy-db init
uv run twiggy-db seed
uv run twiggy-db smoke
```

Follow the database role setup instructions in the [Neon PostgreSQL setup guide](#) if you use a remote database.

**5. Start the application**

```bash
uv run uvicorn twiggy_genie.api.app:app --host 127.0.0.1 --port 8000
```

Open:

- Web interface: http://127.0.0.1:8000/ui/
- API documentation: http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/health
- MCP endpoint: http://127.0.0.1:8000/mcp

## Testing

Run the test suite:

```bash
uv run pytest
uv run ruff check .
node --check src/twiggy_genie/web/app.js
```

**Latest verified results:**

| Check | Result |
|---|---:|
| Tests collected | 234 |
| Tests passed locally | 131 |
| Integration tests skipped | 103 |
| Ruff | Passed |
| JavaScript syntax | Passed |

Integration tests require a live PostgreSQL 16 test database.

## Current limitations

- Conversation sessions are stored in memory and do not survive server restarts.
- Live LLM providers have unit-test coverage but have not been fully evaluated end to end.
- Restaurant delivery ETA is an approximation based on straight-line distance.
- The free Render deployment may take around a minute to wake up after inactivity.
- Authentication currently does not include email verification, password reset or token revocation.

## Project documentation

- [Architecture and implementation details](ARCHITECTURE.md)
- [Dataset documentation](data/twiggy_genie_v1/README.md)
- [Dataset audit report](reports/dataset_audit.json)
- [Agent evaluation report](reports/agent_eval.json)

---

**Built by [Sushit-prog](https://github.com/Sushit-prog)**

