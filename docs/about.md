# About PraisonAIUI

> Learn about PraisonAIUI, the open-source Python web UI for AI agents, dashboards, A2UI surfaces, and documentation sites.

**PraisonAIUI** (distributed on PyPI as `aiui` and imported in Python as `praisonaiui`) is an open-source web interface and static documentation compiler built for AI agent applications in Python. Created and maintained by **PraisonAI** and **Mervin Praison**, PraisonAIUI lets engineers ship streaming agent chat apps, versioned artifacts canvases, operational dashboards, generative A2UI surfaces, and searchable documentation sites from a single Python package.

## Why PraisonAIUI exists

Building production interfaces for AI agents usually forces teams to wire together separate frontend stacks, WebSocket protocols, auth guards, approval dialogs, and docs generators. PraisonAIUI brings those layers together behind a clean Python API and declarative `aiui.yaml` configuration:

- **Agent UI & Canvas**: Streaming replies, tool-call step trees, human-in-the-loop approvals, attachments, voice input, and side-by-side artifacts.
- **Selectable Layouts & Dashboard**: Switch between focused chat, chat-canvas, workbench, command, guided, and mission control layouts, or add custom server pages with `@aiui.page`.
- **Docs UI**: Compile a Markdown folder and `aiui.yaml` into a fast, SEO-optimized, agent-readable documentation site with `llms.txt`, `.md` twins, Agent Skills discovery, OpenAPI playgrounds, and an optional MCP server.
- **Security by Default**: Deny-by-default authentication on routes and WebSockets, single-use WebSocket tickets, cross-origin guards, and strict Content Security Policy generation.

## Open Source & Community

PraisonAIUI is MIT-licensed and developed in the open on [GitHub](https://github.com/MervinPraison/PraisonAIUI). Packages are published to [PyPI](https://pypi.org/project/aiui/), and companion frameworks live in the wider [PraisonAI](https://github.com/MervinPraison/PraisonAI) ecosystem.

## Related pages

- [Privacy Policy](https://ui.praison.ai/docs/privacy.md)
- [A2UI — Agent-to-User Interface](https://ui.praison.ai/docs/a2ui/overview.md)
- [Apps, Components & A2UI Examples](https://ui.praison.ai/docs/examples/app-and-components.md)
