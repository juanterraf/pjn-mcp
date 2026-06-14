# PJN MCP — versión Node/TypeScript (distribuible como `.mcpb`)

Port del servidor MCP del PJN a Node, pensado para **instalación de un clic** en
Claude Desktop (Windows/macOS) mediante un **MCP Bundle (`.mcpb`)**. Claude Desktop
trae Node embebido, así que el usuario **no instala nada** (ni Python ni Node).

Equivalente funcional a la versión Python (`../src/pjn_mcp/`), con las mismas 6 tools.

## Decisiones de diseño (para que el `.mcpb` sea portable y liviano)
- **`node:sqlite`** (módulo *built-in* de Node 22+) en vez de `better-sqlite3` → **0 módulos nativos** (`.node`), bundle portable Win/Mac sin recompilar.
- **`playwright-core` con `channel: "chrome"`** → usa el **Google Chrome** ya instalado; **no descarga Chromium** (~280 MB) ni se bundlea ningún navegador.
- **`cheerio`** reemplaza a BeautifulSoup; **`@modelcontextprotocol/sdk`** + `zod` para el server stdio.
- Persistencia de sesión SSO: se guardan/restauran cookies en `<perfil>/session_cookies.json` (Chromium no las retiene solo entre cierres del contexto).

## Estructura
```
node/
  src/        models, parsers (cheerio), forms, tracking (node:sqlite), browser (playwright-core), server (MCP SDK)
  tests/      node:test (parsers/forms/tracking) contra los fixtures de ../tests/fixtures
  manifest.json  metadatos del .mcpb (server.type=node, channel chrome)
  icon.png
```

## Desarrollo
```bash
npm install
npm run build      # tsc -> dist/
npm test           # tsx --test (29 tests de lógica pura)
npx tsx smoke.ts   # levanta el server por stdio y lista las 6 tools
```

## Construir el `.mcpb` (instalador de un clic)
```bash
npm run build
# 1) armar bundle con deps de PRODUCCIÓN (sin devDeps, sin .node)
rm -rf bundle && mkdir bundle
cp manifest.json icon.png package.json bundle/
cp -r dist bundle/dist
( cd bundle && npm install --omit=dev --no-audit --no-fund )
# 2) empaquetar
npx @anthropic-ai/mcpb pack bundle pjn-mcp.mcpb
```
(En Windows, equivalente con PowerShell; ver historial de commits.)

Resultado: `pjn-mcp.mcpb` (~7 MB). El usuario lo **arrastra a Claude Desktop**
(Settings → Extensions) o hace doble clic. Requisitos del usuario: **Google Chrome
instalado** y ser usuario habilitado del SCW. Hace login una vez; la sesión persiste.

> Requiere Claude Desktop (macOS/Windows). Linux no está soportado por Claude Desktop.
