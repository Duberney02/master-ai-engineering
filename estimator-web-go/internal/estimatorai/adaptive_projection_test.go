package estimatorai

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"
)

// Respuestas proyectadas por el conductor adaptativo (Sesión 12, tarea 8.6), generadas por los endpoints REST/SSE/sesión de
// Python con dobles y validadas aquí con los validadores REALES de Go (PublicClient y ValidStreamPayload). Es solo una prueba:
// no cambia ningún contrato ni código funcional.
type adaptiveCase struct {
	Name   string          `json:"name"`
	Kind   string          `json:"kind"`
	Status int             `json:"status"`
	Body   json.RawMessage `json:"body"`
}

func loadAdaptiveCases(t *testing.T) (string, []adaptiveCase) {
	t.Helper()
	raw, err := os.ReadFile("testdata/adaptive_projections.json")
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		SessionID string         `json:"session_id"`
		Cases     []adaptiveCase `json:"cases"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if len(doc.Cases) < 20 {
		t.Fatalf("fixture incompleta: %d casos", len(doc.Cases))
	}
	return doc.SessionID, doc.Cases
}

func publicClientFor(api *fakeAPI) *PublicClient {
	return NewPublicClient(api.server.URL, PublicTimeouts{
		Connection: time.Second, RegularHeaders: 5 * time.Second, RegularTotal: 5 * time.Second,
		LongHeaders: 5 * time.Second, LongTotal: 5 * time.Second, Probe: time.Second,
		StructuredTotal: 5 * time.Second, TranscriptionTotal: 5 * time.Second,
	})
}

func TestAdaptiveProjectionsAreAcceptedByTheGoContracts(t *testing.T) {
	sid, cases := loadAdaptiveCases(t)
	seen := map[string]int{}
	for _, c := range cases {
		seen[c.Kind]++
		switch c.Kind {
		case "estimate":
			api := newFakeAPI(t, c.Status, string(c.Body))
			got, err := publicClientFor(api).Estimate(context.Background(), "v3", EstimateInput{Description: "x", ProjectType: "web_saas", DetailLevel: "medium", OutputFormat: "phases_table"})
			if err != nil || string(got) != string(c.Body) {
				t.Errorf("%s/estimate: rechazada por Go: %v", c.Name, err)
			}
		case "turn":
			api := newFakeAPI(t, c.Status, string(c.Body))
			if _, err := publicClientFor(api).Turn(context.Background(), sid, strings.NewReader("x"), "application/json"); err != nil {
				t.Errorf("%s/turn: rechazada por Go: %v", c.Name, err)
			}
		case "sse_result":
			if !ValidStreamPayload("result", true, c.Body) {
				t.Errorf("%s/result SSE rechazado por Go", c.Name)
			}
		case "sse_metadata":
			if !ValidStreamPayload("metadata", true, c.Body) {
				t.Errorf("%s/metadata SSE rechazado por Go", c.Name)
			}
		case "sse_error":
			if !ValidStreamPayload("error", true, c.Body) {
				t.Errorf("%s/error SSE rechazado por Go", c.Name)
			}
		case "error":
			api := newFakeAPI(t, c.Status, string(c.Body))
			_, err := publicClientFor(api).Estimate(context.Background(), "v3", EstimateInput{Description: "x", ProjectType: "web_saas", DetailLevel: "medium", OutputFormat: "phases_table"})
			// Contrato vigente de Go para el cliente público (DA-15..19): un fallo 5xx de la IA es una respuesta inválida (502 hacia
			// React) con mensaje saneado; el texto genérico de Python no se propaga.
			typed := mustKind(t, err, InvalidResponse)
			if typed.Message != InvalidResponseMessage || strings.Contains(typed.Message, "Adaptive") {
				t.Errorf("error controlado: mensaje %q", typed.Message)
			}
		default:
			t.Fatalf("clase desconocida %q", c.Kind)
		}
	}
	for kind, min := range map[string]int{"estimate": 7, "turn": 2, "sse_result": 7, "sse_metadata": 7, "sse_error": 1, "error": 1} {
		if seen[kind] < min {
			t.Errorf("faltan casos %s: %d (< %d)", kind, seen[kind], min)
		}
	}
}

// Control negativo: los mismos validadores rechazan una respuesta que viola el contrato, así que la prueba anterior no es vacua.
func TestGoContractsRejectMutatedAdaptiveProjections(t *testing.T) {
	_, cases := loadAdaptiveCases(t)
	var base map[string]any
	for _, c := range cases {
		if c.Name == "agent_grounded" && c.Kind == "sse_result" {
			if err := json.Unmarshal(c.Body, &base); err != nil {
				t.Fatal(err)
			}
		}
	}
	mutations := map[string]func(map[string]any){
		"sin fases":        func(m map[string]any) { m["phases"] = []any{} },
		"coste negativo":   func(m map[string]any) { m["total_cost_eur"] = -1 },
		"duración cero":    func(m map[string]any) { m["total_duration_weeks"] = 0 },
		"resumen vacío":    func(m map[string]any) { m["summary"] = "" },
		"confianza > 100":  func(m map[string]any) { m["confidence_pct"] = 101 },
		"sin out_of_scope": func(m map[string]any) { delete(m, "out_of_scope") },
	}
	if !ValidStreamPayload("result", true, mustJSON(t, base)) {
		t.Fatal("la base debe ser válida")
	}
	for name, mutate := range mutations {
		clone := map[string]any{}
		for k, v := range base {
			clone[k] = v
		}
		mutate(clone)
		if ValidStreamPayload("result", true, mustJSON(t, clone)) {
			t.Errorf("%s: aceptada por Go", name)
		}
	}
}

func mustJSON(t *testing.T, v any) []byte {
	t.Helper()
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}
