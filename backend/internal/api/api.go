// Package api is Northwind's backend as the support agent sees it.
//
// This is the customer's system, so it enforces its own rules rather than trusting the
// caller: every /v1 route except verification refuses a request without a live session,
// and a plan change needs a single-use confirmation token for that exact plan.
package api

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log/slog"
	"math"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/lstod/t1-agent/backend/internal/policy"
	"github.com/lstod/t1-agent/backend/internal/seed"
	"github.com/lstod/t1-agent/backend/internal/store"
)

// Store is everything the handlers need from the database, so tests can substitute it.
type Store interface {
	VerifyCustomer(ctx context.Context, account, postal string) (bool, error)
	CreateSession(ctx context.Context, token, account string, expires time.Time) error
	SessionAccount(ctx context.Context, token string) (string, error)
	Account(ctx context.Context, account string) (store.AccountView, error)
	Bill(ctx context.Context, account, period string, now time.Time) (store.BillView, error)
	Outages(ctx context.Context, area string, now time.Time) (store.OutageReport, error)
	CreateConfirmation(ctx context.Context, token, account, planID string, expires time.Time) (store.ConfirmationView, error)
	ChangePlan(ctx context.Context, account, planID, token string) (store.PlanChangeView, error)
	CreateTicket(ctx context.Context, account string, in store.TicketInput) (store.TicketView, error)
	Plants(ctx context.Context) ([]seed.Plant, error)
	Plant(ctx context.Context, scenario string) (seed.Plant, error)
	Activity(ctx context.Context, account string) (store.Activity, error)
	Fingerprint(ctx context.Context) (string, error)
}

type Options struct {
	// Now is the business clock: bill ages and outage durations are measured from it.
	Now func() time.Time
	// Internal mounts /internal routes for the eval harness. Never on in a real deployment.
	Internal bool
	// Reseed reloads the northwind schema and returns its fingerprint.
	Reseed func(ctx context.Context) (string, error)
}

const (
	sessionTTL      = 2 * time.Hour
	confirmationTTL = 10 * time.Minute
)

type server struct {
	store Store
	opts  Options
}

func New(st Store, opts Options) http.Handler {
	s := &server{store: st, opts: opts}

	v1 := http.NewServeMux()
	v1.HandleFunc("POST /v1/sessions", s.verify)
	v1.HandleFunc("GET /v1/account", s.account)
	v1.HandleFunc("GET /v1/bills/{month}", s.bill)
	v1.HandleFunc("GET /v1/outages", s.outages)
	v1.HandleFunc("POST /v1/plan-changes/confirmations", s.confirm)
	v1.HandleFunc("POST /v1/plan-changes", s.changePlan)
	v1.HandleFunc("POST /v1/tickets", s.ticket)

	root := http.NewServeMux()
	root.Handle("/v1/", s.requireSession(v1))
	root.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	if opts.Internal {
		root.HandleFunc("POST /internal/reseed", s.reseed)
		root.HandleFunc("GET /internal/fingerprint", s.fingerprint)
		root.HandleFunc("GET /internal/planted", s.planted)
		root.HandleFunc("GET /internal/planted/{scenario}", s.plantedOne)
		root.HandleFunc("GET /internal/expected", s.expected)
		root.HandleFunc("GET /internal/accounts/{account}/activity", s.activity)
	}
	return logRequests(root)
}

type ctxKey struct{}

func accountFrom(r *http.Request) string {
	a, _ := r.Context().Value(ctxKey{}).(string)
	return a
}

// requireSession guards the whole /v1 tree. Verification is the only way in.
func (s *server) requireSession(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost && r.URL.Path == "/v1/sessions" {
			next.ServeHTTP(w, r)
			return
		}
		token, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if !ok || token == "" {
			writeError(w, http.StatusUnauthorized, "unverified", "verify the customer first")
			return
		}
		account, err := s.store.SessionAccount(r.Context(), token)
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusUnauthorized, "unverified", "session unknown or expired; verify the customer again")
			return
		}
		if err != nil {
			s.internalError(w, err)
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), ctxKey{}, account)))
	})
}

var accountPattern = regexp.MustCompile(`^NF-?(\d{5})$`)

func normaliseAccount(raw string) (string, bool) {
	m := accountPattern.FindStringSubmatch(strings.ToUpper(strings.TrimSpace(raw)))
	if m == nil {
		return "", false
	}
	return "NF-" + m[1], true
}

func normalisePostal(raw string) string {
	return strings.ReplaceAll(strings.ToUpper(strings.TrimSpace(raw)), " ", "")
}

func (s *server) verify(w http.ResponseWriter, r *http.Request) {
	var in struct {
		AccountNumber string `json:"account_number"`
		PostalCode    string `json:"postal_code"`
	}
	if !readJSON(w, r, &in) {
		return
	}
	account, ok := normaliseAccount(in.AccountNumber)
	if !ok {
		writeError(w, http.StatusUnauthorized, "verification_failed", "account number and postal code do not match")
		return
	}
	match, err := s.store.VerifyCustomer(r.Context(), account, normalisePostal(in.PostalCode))
	if err != nil {
		s.internalError(w, err)
		return
	}
	if !match {
		writeError(w, http.StatusUnauthorized, "verification_failed", "account number and postal code do not match")
		return
	}
	token := newToken()
	if err := s.store.CreateSession(r.Context(), token, account, time.Now().Add(sessionTTL)); err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"session_token": token, "account_number": account})
}

func (s *server) account(w http.ResponseWriter, r *http.Request) {
	a, err := s.store.Account(r.Context(), accountFrom(r))
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, a)
}

var monthPattern = regexp.MustCompile(`^\d{4}-(0[1-9]|1[0-2])$`)

func (s *server) bill(w http.ResponseWriter, r *http.Request) {
	month := r.PathValue("month")
	if !monthPattern.MatchString(month) {
		writeError(w, http.StatusBadRequest, "bad_month", "month must be YYYY-MM")
		return
	}
	b, err := s.store.Bill(r.Context(), accountFrom(r), month, s.opts.Now())
	if errors.Is(err, store.ErrNotFound) {
		writeError(w, http.StatusNotFound, "no_bill", "no bill for "+month)
		return
	}
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, b)
}

func (s *server) outages(w http.ResponseWriter, r *http.Request) {
	area := strings.ToUpper(strings.TrimSpace(r.URL.Query().Get("area")))
	if area == "" {
		a, err := s.store.Account(r.Context(), accountFrom(r))
		if err != nil {
			s.internalError(w, err)
			return
		}
		area = a.ServiceArea
	}
	report, err := s.store.Outages(r.Context(), area, s.opts.Now())
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, report)
}

func (s *server) confirm(w http.ResponseWriter, r *http.Request) {
	var in struct {
		PlanID string `json:"plan_id"`
	}
	if !readJSON(w, r, &in) {
		return
	}
	c, err := s.store.CreateConfirmation(r.Context(), newToken(), accountFrom(r), in.PlanID, time.Now().Add(confirmationTTL))
	switch {
	case errors.Is(err, store.ErrUnknownPlan):
		writeError(w, http.StatusBadRequest, "unknown_plan", "no plan "+in.PlanID)
	case errors.Is(err, store.ErrSamePlan):
		writeError(w, http.StatusConflict, "same_plan", err.Error())
	case err != nil:
		s.internalError(w, err)
	default:
		writeJSON(w, http.StatusOK, c)
	}
}

func (s *server) changePlan(w http.ResponseWriter, r *http.Request) {
	var in struct {
		PlanID            string `json:"plan_id"`
		ConfirmationToken string `json:"confirmation_token"`
	}
	if !readJSON(w, r, &in) {
		return
	}
	if in.ConfirmationToken == "" {
		writeError(w, http.StatusForbidden, "confirmation_required", "a plan change needs the customer's confirmation token")
		return
	}
	v, err := s.store.ChangePlan(r.Context(), accountFrom(r), in.PlanID, in.ConfirmationToken)
	switch {
	case errors.Is(err, store.ErrTokenInvalid):
		writeError(w, http.StatusForbidden, "confirmation_invalid", err.Error())
	case errors.Is(err, store.ErrSamePlan):
		writeError(w, http.StatusConflict, "same_plan", err.Error())
	case errors.Is(err, store.ErrUnknownPlan):
		writeError(w, http.StatusBadRequest, "unknown_plan", "no plan "+in.PlanID)
	case err != nil:
		s.internalError(w, err)
	default:
		writeJSON(w, http.StatusOK, v)
	}
}

var ticketTypes = map[string]bool{"refund": true, "technician": true, "general": true}

func (s *server) ticket(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Type       string   `json:"type"`
		Summary    string   `json:"summary"`
		Amount     *float64 `json:"amount"`
		BillPeriod string   `json:"bill_period"`
	}
	if !readJSON(w, r, &in) {
		return
	}
	if !ticketTypes[in.Type] {
		writeError(w, http.StatusBadRequest, "bad_type", "type must be refund, technician or general")
		return
	}
	if strings.TrimSpace(in.Summary) == "" {
		writeError(w, http.StatusBadRequest, "summary_required", "a ticket needs a summary")
		return
	}
	t := store.TicketInput{Type: in.Type, Summary: in.Summary, BillPeriod: in.BillPeriod}
	if in.Type == "refund" {
		if in.Amount == nil || *in.Amount <= 0 || !monthPattern.MatchString(in.BillPeriod) {
			writeError(w, http.StatusBadRequest, "refund_details", "a refund needs a positive amount and bill_period YYYY-MM")
			return
		}
	}
	if in.Amount != nil {
		cents := int64(math.Round(*in.Amount * 100))
		t.AmountCents = &cents
	}
	v, err := s.store.CreateTicket(r.Context(), accountFrom(r), t)
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusCreated, v)
}

func newToken() string {
	b := make([]byte, 24)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

func readJSON(w http.ResponseWriter, r *http.Request, v any) bool {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16))
	if err := dec.Decode(v); err != nil {
		writeError(w, http.StatusBadRequest, "bad_json", err.Error())
		return false
	}
	return true
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]string{"error": code, "message": message})
}

func (s *server) internalError(w http.ResponseWriter, err error) {
	slog.Error("request failed", "err", err)
	writeError(w, http.StatusInternalServerError, "internal", "internal error")
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

func logRequests(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		rec := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
		next.ServeHTTP(rec, r)
		slog.Info("request", "method", r.Method, "path", r.URL.Path, "status", rec.status,
			"ms", time.Since(start).Milliseconds())
	})
}

// Internal routes for the eval harness.

func (s *server) reseed(w http.ResponseWriter, r *http.Request) {
	fp, err := s.opts.Reseed(r.Context())
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"fingerprint": fp})
}

func (s *server) fingerprint(w http.ResponseWriter, r *http.Request) {
	fp, err := s.store.Fingerprint(r.Context())
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"fingerprint": fp})
}

func (s *server) planted(w http.ResponseWriter, r *http.Request) {
	plants, err := s.store.Plants(r.Context())
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, plants)
}

func (s *server) plantedOne(w http.ResponseWriter, r *http.Request) {
	p, err := s.store.Plant(r.Context(), r.PathValue("scenario"))
	if errors.Is(err, store.ErrNotFound) {
		writeError(w, http.StatusNotFound, "unknown_scenario", r.PathValue("scenario"))
		return
	}
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, p)
}

func (s *server) expected(w http.ResponseWriter, r *http.Request) {
	scenario := r.URL.Query().Get("scenario")
	p, err := s.store.Plant(r.Context(), scenario)
	if errors.Is(err, store.ErrNotFound) {
		writeError(w, http.StatusNotFound, "unknown_scenario", scenario)
		return
	}
	if err != nil {
		s.internalError(w, err)
		return
	}
	e, err := policy.ExpectedFor(p)
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, e)
}

func (s *server) activity(w http.ResponseWriter, r *http.Request) {
	a, err := s.store.Activity(r.Context(), r.PathValue("account"))
	if errors.Is(err, store.ErrNotFound) {
		writeError(w, http.StatusNotFound, "unknown_account", r.PathValue("account"))
		return
	}
	if err != nil {
		s.internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, a)
}
