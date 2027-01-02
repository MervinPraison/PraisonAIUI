---
name: praisonaiui
description: "Read and navigate PraisonAIUI documentation in clean Markdown. Use when answering questions about PraisonAIUI configuration, guides, or APIs."
---

# PraisonAIUI Documentation Skill

> A web UI for AI agents in Python: streaming chat, an artifacts canvas, selectable layouts, a dashboard and docs sites.

## When to use this skill

Use this skill whenever a user asks how to install, configure, integrate, or troubleshoot **PraisonAIUI**.
Prefer fetching the machine-readable Markdown endpoints listed below instead of scraping HTML.

## Machine-readable endpoints

- **Site home**: https://ui.praison.ai/
- **Index (`llms.txt`)**: https://ui.praison.ai/llms.txt — structured table of contents linking every page's `.md` source
- **Complete corpus (`llms-full.txt`)**: https://ui.praison.ai/llms-full.txt — all public documentation pages concatenated
- **XML Sitemap**: https://ui.praison.ai/sitemap.xml
- **Markdown per page**: append `.md` to any documentation route, or send `Accept: text/markdown`
- **API catalog (RFC 9727)**: https://ui.praison.ai/.well-known/api-catalog
- **OpenAPI specification**: https://ui.praison.ai/openapi.json

## Key entry pages

- [PraisonAIUI](https://ui.praison.ai/docs/index.md): A web UI for AI agents in Python. Streaming chat, an artifacts canvas, selectable layouts, a dashboard and docs sites, from one pip package.
- [Installation](https://ui.praison.ai/docs/getting-started/installation.md): PraisonAIUI is one Python package. The PyPI name is aiui, you import it as praisonaiui, and the command is aiui.
- [Quick Start](https://ui.praison.ai/docs/getting-started/quickstart.md): Run a chat app, connect it to a model, then try the other UI styles and layouts.
- [UI Styles](https://ui.praison.ai/docs/features/styles.md): The style decides which frontend serves your app. aiui run picks one from your code when you do not name it.
- [CLI Usage](https://ui.praison.ai/docs/getting-started/cli.md): The commands you will use most. Every command and option is in the CLI Reference; aiui --help prints the same from the installed version.
- [Step 1: Your First Chat App](https://ui.praison.ai/docs/tutorials/first-chat.md): Install PraisonAIUI and launch your first working chat app in two minutes — using either 5 lines of Python or zero-code YAML.
- [Step 2: Connect an AI Model & Stream Replies](https://ui.praison.ai/docs/tutorials/connect-ai.md): Upgrade your chat app with live token-by-token AI streaming and per-conversation memory.
- [Step 3: Welcome Screen, Starters & Profiles](https://ui.praison.ai/docs/tutorials/welcome-and-starters.md): Make your chat inviting with a custom greeting, clickable starter cards and selectable assistant personas.
- [Step 4: Agent Reasoning, Steps & Prompts](https://ui.praison.ai/docs/tutorials/steps-and-tools.md): Make your agent transparent by displaying timed tool steps, asking clarifying questions mid-reply and adding action buttons.
- [Step 5: Rich UI, Notifications & Custom Pages](https://ui.praison.ai/docs/tutorials/rich-ui-and-pages.md): Expand your chat app into a multi-page workspace with metric cards, filterable tables, live bell notifications and selectable layouts.
- [Step 6: Theme, Secure & Deploy Your App](https://ui.praison.ai/docs/tutorials/theme-auth-deploy.md): Add your brand theme, persistent storage, deny-by-default sign-in, health checks and production deployment.
- [Server pages](https://ui.praison.ai/docs/guides/server-pages.md): Pages built in Python with @aiui.page and aiui blocks - filters in the URL, forms and page actions, lazy tabs, auto refresh and job status.
