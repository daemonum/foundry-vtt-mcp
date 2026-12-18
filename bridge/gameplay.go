package handler

import (
	"github.com/ThreeHats/foundryvtt-rest-api-relay/go-relay/internal/handler/helpers"
	"github.com/ThreeHats/foundryvtt-rest-api-relay/go-relay/internal/middleware"
	"github.com/ThreeHats/foundryvtt-rest-api-relay/go-relay/internal/model"
	"github.com/ThreeHats/foundryvtt-rest-api-relay/go-relay/internal/ws"
	"github.com/go-chi/chi/v5"
)

// Only fixed gameplay messages, through the existing authenticated/scoped router.
func registerMCPGameplay(r chi.Router, mgr *ws.ClientManager, pending *ws.PendingRequests) {
	for _, action := range []string{"mcp-gameplay-status", "mcp-gameplay-roll", "mcp-gameplay-combat", "mcp-library-read", "mcp-library-write"} {
		mgr.OnRawMessageType(action+"-result", func(_ *ws.Client, data map[string]interface{}, raw []byte) {
			id, _ := data["requestId"].(string)
			if id == "" {
				return
			}
			status := 200
			if _, failed := data["error"]; failed {
				status = 400
			}
			pending.ResolveRaw(id, status, raw)
		})
	}
	for _, route := range []struct{ action, scope string }{{"read", model.ScopeEntityRead}, {"write", model.ScopeEntityWrite}} {
		params := []helpers.ParamDef{clientIDParam(), {Name: "request", From: []helpers.ParamSource{helpers.FromBody}, Type: helpers.TypeObject, Required: true}}
		if route.action == "write" {
			params = append(params, helpers.ParamDef{Name: "expectedSha256", From: []helpers.ParamSource{helpers.FromBody}, Required: true})
		}
		r.With(middleware.RequireScope(route.scope)).Post("/library/"+route.action, helpers.CreateAPIRoute(mgr, pending, helpers.APIRouteConfig{
			Type: "mcp-library-" + route.action, RequiredParams: params, OptionalParams: []helpers.ParamDef{userIDParam()},
		}))
	}
	r.With(middleware.RequireScope(model.ScopeEntityRead)).Get("/gameplay/status", helpers.CreateAPIRoute(mgr, pending, helpers.APIRouteConfig{
		Type: "mcp-gameplay-status", RequiredParams: []helpers.ParamDef{clientIDParam()},
	}))
	for _, route := range []struct{ path, action, scope string }{
		{"/gameplay/roll", "mcp-gameplay-roll", model.ScopeRollExecute},
		{"/gameplay/combat", "mcp-gameplay-combat", model.ScopeEncounterManage},
	} {
		r.With(middleware.RequireScope(route.scope)).Post(route.path, helpers.CreateAPIRoute(mgr, pending, helpers.APIRouteConfig{
			Type: route.action, RequiredParams: []helpers.ParamDef{clientIDParam(),
				{Name: "request", From: []helpers.ParamSource{helpers.FromBody}, Type: helpers.TypeObject, Required: true}},
			OptionalParams: []helpers.ParamDef{userIDParam()},
		}))
	}
	// The upstream encounter routes drop encounterId; require it explicitly.
	for _, action := range []string{"next-turn", "last-turn", "next-round", "last-round"} {
		r.With(middleware.RequireScope(model.ScopeEncounterManage)).Post("/gameplay/"+action, helpers.CreateAPIRoute(mgr, pending, helpers.APIRouteConfig{
			Type: action, RequiredParams: []helpers.ParamDef{clientIDParam(),
				{Name: "encounterId", From: []helpers.ParamSource{helpers.FromBody}, Required: true}},
			OptionalParams: []helpers.ParamDef{userIDParam()},
		}))
	}
}
