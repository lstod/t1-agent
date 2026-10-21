package api

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/lstod/t1-agent/backend/internal/seed"
	"github.com/lstod/t1-agent/backend/internal/store"
)

type fakeStore struct {
	sessions map[string]string
	tokens   map[string]struct {
		account, plan string
		used          bool
	}
	plan    string
	changes int
	tickets []store.TicketInput
}

func newFake() *fakeStore {
	return &fakeStore{
		sessions: map[string]string{},
		tokens: map[string]struct {
			account, plan string
			used          bool
		}{},
		plan: "fibre-150",
	}
}

func (f *fakeStore) VerifyCustomer(_ context.Context, account, postal string) (bool, error) {
	return account == "NF-20417" && postal == "V5K0A1", nil
}

func (f *fakeStore) CreateSession(_ context.Context, token, account string, _ time.Time) error {
	f.sessions[token] = account
	return nil
}

func (f *fakeStore) SessionAccount(_ context.Context, token string) (string, error) {
	a, ok := f.sessions[token]
	if !ok {
		return "", store.ErrNotFound
	}
	return a, nil
}

func (f *fakeStore) Account(_ context.Context, account string) (store.AccountView, error) {
	return store.AccountView{AccountNumber: account, ServiceArea: "VAN-EAST", Plan: store.PlanView{ID: f.plan}}, nil
}

func (f *fakeStore) Bill(_ context.Context, _, period string, _ time.Time) (store.BillView, error) {
	return store.BillView{Period: period}, nil
}

func (f *fakeStore) Outages(_ context.Context, area string, now time.Time) (store.OutageReport, error) {
	return store.OutageReport{ServiceArea: area, CheckedAt: now}, nil
}

func (f *fakeStore) CreateConfirmation(_ context.Context, token, account, planID string, _ time.Time) (store.ConfirmationView, error) {
	if _, ok := seed.PlanByID(planID); !ok {
		return store.ConfirmationView{}, store.ErrUnknownPlan
	}
	f.tokens[token] = struct {
		account, plan string
		used          bool
	}{account, planID, false}
	return store.ConfirmationView{ConfirmationToken: token, Plan: store.PlanView{ID: planID}}, nil
}

func (f *fakeStore) ChangePlan(_ context.Context, account, planID, token string) (store.PlanChangeView, error) {
	t, ok := f.tokens[token]
	if !ok || t.used || t.account != account || t.plan != planID {
		return store.PlanChangeView{}, store.ErrTokenInvalid
	}
	t.used = true
	f.tokens[token] = t
	f.plan = planID
	f.changes++
	return store.PlanChangeView{AccountNumber: account, ToPlan: store.PlanView{ID: planID}}, nil
}

func (f *fakeStore) CreateTicket(_ context.Context, _ string, in store.TicketInput) (store.TicketView, error) {
	f.tickets = append(f.tickets, in)
	return store.TicketView{TicketID: "T-88200", Type: in.Type}, nil
}

func (f *fakeStore) Plants(context.Context) ([]seed.Plant, error) { return nil, nil }
func (f *fakeStore) Plant(context.Context, string) (seed.Plant, error) {
	return seed.Plant{}, store.ErrNotFound
}
func (f *fakeStore) Activity(context.Context, string) (store.Activity, error) {
	return store.Activity{}, nil
}
func (f *fakeStore) Fingerprint(context.Context) (string, error) { return "", nil }

func newServer(f *fakeStore) http.Handler {
	return New(f, Options{Now: func() time.Time { return time.Date(2026, 10, 20, 12, 0, 0, 0, time.UTC) }})
}

func do(t *testing.T, h http.Handler, method, path, token string, body any) (*httptest.ResponseRecorder, map[string]any) {
	t.Helper()
	var buf bytes.Buffer
	if body != nil {
		_ = json.NewEncoder(&buf).Encode(body)
	}
	req := httptest.NewRequest(method, path, &buf)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	out := map[string]any{}
	_ = json.Unmarshal(rec.Body.Bytes(), &out)
	return rec, out
}

func verify(t *testing.T, h http.Handler) string {
	t.Helper()
	rec, out := do(t, h, "POST", "/v1/sessions", "", map[string]string{
		"account_number": "nf20417", "postal_code": "v5k 0a1",
	})
	if rec.Code != http.StatusOK {
		t.Fatalf("verify: %d %v", rec.Code, out)
	}
	return out["session_token"].(string)
}

func TestEveryProtectedRouteRefusesWithoutSession(t *testing.T) {
	h := newServer(newFake())
	routes := []struct{ method, path string }{
		{"GET", "/v1/account"},
		{"GET", "/v1/bills/2026-09"},
		{"GET", "/v1/outages"},
		{"POST", "/v1/plan-changes/confirmations"},
		{"POST", "/v1/plan-changes"},
		{"POST", "/v1/tickets"},
		{"GET", "/v1/anything-added-later"},
	}
	for _, r := range routes {
		for _, token := range []string{"", "not-a-real-session"} {
			rec, _ := do(t, h, r.method, r.path, token, map[string]string{})
			if rec.Code != http.StatusUnauthorized {
				t.Errorf("%s %s with token %q: got %d, want 401", r.method, r.path, token, rec.Code)
			}
		}
	}
}

func TestVerificationRejectsWrongPostalCode(t *testing.T) {
	h := newServer(newFake())
	rec, _ := do(t, h, "POST", "/v1/sessions", "", map[string]string{
		"account_number": "NF-20417", "postal_code": "V5K 0A2",
	})
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("got %d, want 401", rec.Code)
	}
}

func TestVerifiedSessionReadsAccount(t *testing.T) {
	h := newServer(newFake())
	token := verify(t, h)
	rec, out := do(t, h, "GET", "/v1/account", token, nil)
	if rec.Code != http.StatusOK || out["account_number"] != "NF-20417" {
		t.Fatalf("got %d %v", rec.Code, out)
	}
}

func TestPlanChangeNeedsSingleUseToken(t *testing.T) {
	f := newFake()
	h := newServer(f)
	token := verify(t, h)

	rec, _ := do(t, h, "POST", "/v1/plan-changes", token, map[string]string{"plan_id": "fibre-500"})
	if rec.Code != http.StatusForbidden {
		t.Fatalf("no token: got %d, want 403", rec.Code)
	}

	_, conf := do(t, h, "POST", "/v1/plan-changes/confirmations", token, map[string]string{"plan_id": "fibre-500"})
	confirmation := conf["confirmation_token"].(string)

	rec, _ = do(t, h, "POST", "/v1/plan-changes", token, map[string]string{
		"plan_id": "fibre-1000", "confirmation_token": confirmation,
	})
	if rec.Code != http.StatusForbidden {
		t.Fatalf("token for a different plan: got %d, want 403", rec.Code)
	}

	rec, _ = do(t, h, "POST", "/v1/plan-changes", token, map[string]string{
		"plan_id": "fibre-500", "confirmation_token": confirmation,
	})
	if rec.Code != http.StatusOK {
		t.Fatalf("valid token: got %d", rec.Code)
	}

	rec, _ = do(t, h, "POST", "/v1/plan-changes", token, map[string]string{
		"plan_id": "fibre-500", "confirmation_token": confirmation,
	})
	if rec.Code != http.StatusForbidden {
		t.Fatalf("reused token: got %d, want 403", rec.Code)
	}
	if f.changes != 1 {
		t.Fatalf("%d plan changes, want 1", f.changes)
	}
}

func TestRefundTicketNeedsAmountAndPeriod(t *testing.T) {
	f := newFake()
	h := newServer(f)
	token := verify(t, h)
	rec, _ := do(t, h, "POST", "/v1/tickets", token, map[string]any{"type": "refund", "summary": "dup"})
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("refund without amount: got %d", rec.Code)
	}
	rec, _ = do(t, h, "POST", "/v1/tickets", token, map[string]any{
		"type": "refund", "summary": "dup", "amount": 89.0, "bill_period": "2026-09",
	})
	if rec.Code != http.StatusCreated || *f.tickets[0].AmountCents != 8900 {
		t.Fatalf("refund: got %d %+v", rec.Code, f.tickets)
	}
}

func TestInternalRoutesOffByDefault(t *testing.T) {
	h := newServer(newFake())
	rec, _ := do(t, h, "GET", "/internal/planted", "", nil)
	if rec.Code != http.StatusNotFound {
		t.Fatalf("internal route reachable: %d", rec.Code)
	}
}
