FROM node:25-alpine AS module
RUN apk add --no-cache git
WORKDIR /module
RUN git clone https://github.com/ThreeHats/foundryvtt-rest-api.git . && git checkout 6e00fe28eda0d1569a8db07ed8a0909bdfb6ee3d
RUN corepack enable && pnpm install --frozen-lockfile
COPY bridge/gameplay.ts src/ts/network/routers/mcpGameplay.ts
COPY bridge/library.ts src/ts/network/routers/mcpLibrary.ts
RUN node -e 'const fs=require("fs"),p="src/ts/network/routers/all.ts";let s=fs.readFileSync(p,"utf8");s="import {router as MCPGameplayRouter} from \"./mcpGameplay\";\n"+s.replace("export const routers: Router[] = [","export const routers: Router[] = [MCPGameplayRouter,");fs.writeFileSync(p,s);'
RUN node -e 'const fs=require("fs"),p="src/ts/network/routers/all.ts";let s=fs.readFileSync(p,"utf8");s="import {router as MCPLibraryRouter} from \"./mcpLibrary\";\n"+s.replace("export const routers: Router[] = [","export const routers: Router[] = [MCPLibraryRouter,");fs.writeFileSync(p,s);'
RUN CI=true npm run build

FROM golang:1.26-alpine AS build
RUN apk add --no-cache git
WORKDIR /src
RUN git clone https://github.com/ThreeHats/foundryvtt-rest-api-relay.git . && git checkout c5efd93d71ced973df321bd854fea0492f8bd53b
COPY bridge/gameplay.go go-relay/internal/handler/mcp_gameplay.go
RUN sed -i '/Entity read/i\        registerMCPGameplay(r, mgr, pending)' go-relay/internal/handler/routes.go
WORKDIR /src/go-relay
RUN CGO_ENABLED=0 go build -ldflags='-s -w' -o /relay ./cmd/server/
FROM threehats/foundryvtt-rest-api-relay:3.4.1
COPY --from=build /relay /app/relay

COPY --from=module /module/dist/scripts/module.js /opt/mcp-module/module.js
COPY --from=module /module/dist/scripts/module.js.map /opt/mcp-module/module.js.map
