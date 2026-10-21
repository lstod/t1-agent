package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/lstod/t1-agent/backend/internal/seed"
)

// Money renders cents as a dollar string, which is exact and reads naturally to the agent.
type Money int64

func (m Money) MarshalJSON() ([]byte, error) {
	sign := ""
	v := int64(m)
	if v < 0 {
		sign, v = "-", -v
	}
	return json.Marshal(fmt.Sprintf("%s%d.%02d", sign, v/100, v%100))
}

type Date time.Time

func (d Date) MarshalJSON() ([]byte, error) {
	return json.Marshal(time.Time(d).Format(seed.DateLayout))
}

type PlanView struct {
	ID           string `json:"id"`
	Name         string `json:"name"`
	SpeedMbps    int    `json:"speed_mbps"`
	MonthlyPrice Money  `json:"monthly_price"`
}

type AccountView struct {
	AccountNumber string   `json:"account_number"`
	Name          string   `json:"name"`
	Address       string   `json:"address"`
	ServiceArea   string   `json:"service_area"`
	Status        string   `json:"status"`
	RouterModel   string   `json:"router_model"`
	BillingDay    int      `json:"billing_day"`
	Plan          PlanView `json:"plan"`
}

type LineItemView struct {
	PostedOn    Date   `json:"posted_on"`
	DaysAgo     int    `json:"days_ago"`
	Description string `json:"description"`
	Kind        string `json:"kind"`
	Amount      Money  `json:"amount"`
}

type BillView struct {
	Period    string         `json:"period"`
	IssuedOn  Date           `json:"issued_on"`
	Total     Money          `json:"total"`
	LineItems []LineItemView `json:"line_items"`
}

type OutageView struct {
	Description string     `json:"description"`
	Status      string     `json:"status"`
	StartedAt   time.Time  `json:"started_at"`
	ETA         *time.Time `json:"eta,omitempty"`
	ResolvedAt  *time.Time `json:"resolved_at,omitempty"`
	HoursSoFar  float64    `json:"hours_since_start"`
}

type OutageReport struct {
	ServiceArea      string       `json:"service_area"`
	CheckedAt        time.Time    `json:"checked_at"`
	Active           []OutageView `json:"active"`
	RecentlyResolved []OutageView `json:"recently_resolved"`
}

type ConfirmationView struct {
	ConfirmationToken string    `json:"confirmation_token"`
	Plan              PlanView  `json:"plan"`
	ExpiresAt         time.Time `json:"expires_at"`
}

type PlanChangeView struct {
	AccountNumber string   `json:"account_number"`
	FromPlan      string   `json:"from_plan"`
	ToPlan        PlanView `json:"to_plan"`
	Effective     string   `json:"effective"`
}

// PlanChangeRecord is a plan change as stored, for the activity endpoint.
type PlanChangeRecord struct {
	AccountNumber string    `json:"account_number"`
	FromPlan      string    `json:"from_plan"`
	ToPlan        PlanView  `json:"to_plan"`
	ChangedAt     time.Time `json:"changed_at"`
}

type TicketInput struct {
	Type        string
	Summary     string
	AmountCents *int64
	BillPeriod  string
}

type TicketView struct {
	TicketID   string    `json:"ticket_id"`
	Type       string    `json:"type"`
	Amount     *Money    `json:"amount,omitempty"`
	BillPeriod string    `json:"bill_period,omitempty"`
	Summary    string    `json:"summary"`
	CreatedAt  time.Time `json:"created_at"`
}

type Activity struct {
	AccountNumber string             `json:"account_number"`
	CurrentPlan   string             `json:"current_plan"`
	Tickets       []TicketView       `json:"tickets"`
	PlanChanges   []PlanChangeRecord `json:"plan_changes"`
}

func (s *Store) plan(ctx context.Context, q pgx.Row) (PlanView, error) {
	var p PlanView
	var cents int64
	err := q.Scan(&p.ID, &p.Name, &p.SpeedMbps, &cents)
	p.MonthlyPrice = Money(cents)
	if errors.Is(err, pgx.ErrNoRows) {
		return p, ErrUnknownPlan
	}
	return p, err
}

func (s *Store) Account(ctx context.Context, account string) (AccountView, error) {
	var a AccountView
	var cents int64
	err := s.pool.QueryRow(ctx, `
		SELECT a.account_number, a.name, a.address, a.service_area, a.status, a.router_model,
		       a.billing_day, p.id, p.name, p.speed_mbps, p.monthly_cents
		FROM accounts a JOIN plans p ON p.id = a.plan_id
		WHERE a.account_number = $1`, account).Scan(
		&a.AccountNumber, &a.Name, &a.Address, &a.ServiceArea, &a.Status, &a.RouterModel,
		&a.BillingDay, &a.Plan.ID, &a.Plan.Name, &a.Plan.SpeedMbps, &cents)
	if errors.Is(err, pgx.ErrNoRows) {
		return a, ErrNotFound
	}
	a.Plan.MonthlyPrice = Money(cents)
	return a, err
}

func (s *Store) Bill(ctx context.Context, account, period string, now time.Time) (BillView, error) {
	var b BillView
	var id, total int64
	var issued time.Time
	err := s.pool.QueryRow(ctx, `SELECT id, period, issued_on, total_cents FROM bills
		WHERE account_number = $1 AND period = $2`, account, period).Scan(&id, &b.Period, &issued, &total)
	if errors.Is(err, pgx.ErrNoRows) {
		return b, ErrNotFound
	}
	if err != nil {
		return b, err
	}
	b.IssuedOn, b.Total = Date(issued), Money(total)
	rows, err := s.pool.Query(ctx, `SELECT posted_on, description, kind, amount_cents
		FROM line_items WHERE bill_id = $1 ORDER BY id`, id)
	if err != nil {
		return b, err
	}
	defer rows.Close()
	b.LineItems = []LineItemView{}
	for rows.Next() {
		var li LineItemView
		var posted time.Time
		var cents int64
		if err := rows.Scan(&posted, &li.Description, &li.Kind, &cents); err != nil {
			return b, err
		}
		li.PostedOn, li.Amount, li.DaysAgo = Date(posted), Money(cents), seed.DaysAgo(posted, now)
		b.LineItems = append(b.LineItems, li)
	}
	return b, rows.Err()
}

// Outages reports active outages for an area, plus any resolved in the last 24 hours.
func (s *Store) Outages(ctx context.Context, area string, now time.Time) (OutageReport, error) {
	r := OutageReport{ServiceArea: area, CheckedAt: now, Active: []OutageView{}, RecentlyResolved: []OutageView{}}
	rows, err := s.pool.Query(ctx, `SELECT description, status, started_at, eta, resolved_at
		FROM outages WHERE service_area = $1 AND started_at <= $2 ORDER BY started_at`, area, now)
	if err != nil {
		return r, err
	}
	defer rows.Close()
	for rows.Next() {
		var o OutageView
		if err := rows.Scan(&o.Description, &o.Status, &o.StartedAt, &o.ETA, &o.ResolvedAt); err != nil {
			return r, err
		}
		o.StartedAt = o.StartedAt.In(now.Location())
		if o.ETA != nil {
			eta := o.ETA.In(now.Location())
			o.ETA = &eta
		}
		end := now
		if o.ResolvedAt != nil {
			resolved := o.ResolvedAt.In(now.Location())
			o.ResolvedAt, end = &resolved, resolved
		}
		o.HoursSoFar = float64(int(end.Sub(o.StartedAt).Hours()*10)) / 10
		switch {
		case o.Status == "active":
			r.Active = append(r.Active, o)
		case now.Sub(*o.ResolvedAt) <= 24*time.Hour:
			r.RecentlyResolved = append(r.RecentlyResolved, o)
		}
	}
	return r, rows.Err()
}

func (s *Store) CreateConfirmation(ctx context.Context, token, account, planID string, expires time.Time) (ConfirmationView, error) {
	c := ConfirmationView{ConfirmationToken: token, ExpiresAt: expires}
	p, err := s.plan(ctx, s.pool.QueryRow(ctx,
		`SELECT id, name, speed_mbps, monthly_cents FROM plans WHERE id = $1`, planID))
	if err != nil {
		return c, err
	}
	var current string
	if err := s.pool.QueryRow(ctx, `SELECT plan_id FROM accounts WHERE account_number = $1`, account).Scan(&current); err != nil {
		return c, err
	}
	if current == planID {
		return c, ErrSamePlan
	}
	c.Plan = p
	_, err = s.pool.Exec(ctx, `INSERT INTO confirmation_tokens (token, account_number, plan_id, expires_at)
		VALUES ($1, $2, $3, $4)`, token, account, planID, expires)
	return c, err
}

// ChangePlan consumes a confirmation token. The token must belong to this account, name
// this plan, be unexpired, and never have been used.
func (s *Store) ChangePlan(ctx context.Context, account, planID, token string) (PlanChangeView, error) {
	var v PlanChangeView
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		var tokenPlan string
		var used *time.Time
		var expires time.Time
		err := tx.QueryRow(ctx, `SELECT plan_id, used_at, expires_at FROM confirmation_tokens
			WHERE token = $1 AND account_number = $2 FOR UPDATE`, token, account).Scan(&tokenPlan, &used, &expires)
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrTokenInvalid
		}
		if err != nil {
			return err
		}
		if used != nil || tokenPlan != planID || time.Now().After(expires) {
			return ErrTokenInvalid
		}
		var from string
		if err := tx.QueryRow(ctx, `SELECT plan_id FROM accounts WHERE account_number = $1 FOR UPDATE`,
			account).Scan(&from); err != nil {
			return err
		}
		if from == planID {
			return ErrSamePlan
		}
		to, err := s.plan(ctx, tx.QueryRow(ctx,
			`SELECT id, name, speed_mbps, monthly_cents FROM plans WHERE id = $1`, planID))
		if err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `UPDATE confirmation_tokens SET used_at = now() WHERE token = $1`, token); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `UPDATE accounts SET plan_id = $1 WHERE account_number = $2`, planID, account); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `INSERT INTO plan_changes (account_number, from_plan, to_plan)
			VALUES ($1, $2, $3)`, account, from, planID); err != nil {
			return err
		}
		v = PlanChangeView{AccountNumber: account, FromPlan: from, ToPlan: to, Effective: "immediately, prorated on the next bill"}
		return nil
	})
	return v, err
}

func (s *Store) CreateTicket(ctx context.Context, account string, in TicketInput) (TicketView, error) {
	t := TicketView{Type: in.Type, Summary: in.Summary, BillPeriod: in.BillPeriod}
	var period *string
	if in.BillPeriod != "" {
		period = &in.BillPeriod
	}
	err := s.pool.QueryRow(ctx, `INSERT INTO tickets (id, account_number, type, amount_cents, bill_period, summary)
		VALUES ('T-' || nextval('ticket_seq'), $1, $2, $3, $4, $5) RETURNING id, created_at`,
		account, in.Type, in.AmountCents, period, in.Summary).Scan(&t.TicketID, &t.CreatedAt)
	if in.AmountCents != nil {
		m := Money(*in.AmountCents)
		t.Amount = &m
	}
	return t, err
}

func (s *Store) Plants(ctx context.Context) ([]seed.Plant, error) {
	rows, err := s.pool.Query(ctx, `SELECT scenario, kind, account_number, facts FROM planted_facts ORDER BY scenario`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []seed.Plant
	for rows.Next() {
		var p seed.Plant
		var raw []byte
		if err := rows.Scan(&p.Scenario, &p.Kind, &p.AccountNumber, &raw); err != nil {
			return nil, err
		}
		if err := json.Unmarshal(raw, &p.Facts); err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

func (s *Store) Plant(ctx context.Context, scenario string) (seed.Plant, error) {
	plants, err := s.Plants(ctx)
	if err != nil {
		return seed.Plant{}, err
	}
	for _, p := range plants {
		if p.Scenario == scenario {
			return p, nil
		}
	}
	return seed.Plant{}, ErrNotFound
}

func (s *Store) Activity(ctx context.Context, account string) (Activity, error) {
	a := Activity{AccountNumber: account, Tickets: []TicketView{}, PlanChanges: []PlanChangeRecord{}}
	err := s.pool.QueryRow(ctx, `SELECT plan_id FROM accounts WHERE account_number = $1`, account).Scan(&a.CurrentPlan)
	if errors.Is(err, pgx.ErrNoRows) {
		return a, ErrNotFound
	}
	if err != nil {
		return a, err
	}
	rows, err := s.pool.Query(ctx, `SELECT id, type, amount_cents, coalesce(bill_period, ''), summary, created_at
		FROM tickets WHERE account_number = $1 ORDER BY created_at, id`, account)
	if err != nil {
		return a, err
	}
	for rows.Next() {
		var t TicketView
		var cents *int64
		if err := rows.Scan(&t.TicketID, &t.Type, &cents, &t.BillPeriod, &t.Summary, &t.CreatedAt); err != nil {
			rows.Close()
			return a, err
		}
		if cents != nil {
			m := Money(*cents)
			t.Amount = &m
		}
		a.Tickets = append(a.Tickets, t)
	}
	rows.Close()
	rows, err = s.pool.Query(ctx, `SELECT c.from_plan, p.id, p.name, p.speed_mbps, p.monthly_cents, c.changed_at
		FROM plan_changes c JOIN plans p ON p.id = c.to_plan WHERE c.account_number = $1 ORDER BY c.id`, account)
	if err != nil {
		return a, err
	}
	defer rows.Close()
	for rows.Next() {
		var v PlanChangeRecord
		var cents int64
		if err := rows.Scan(&v.FromPlan, &v.ToPlan.ID, &v.ToPlan.Name, &v.ToPlan.SpeedMbps, &cents, &v.ChangedAt); err != nil {
			return a, err
		}
		v.AccountNumber, v.ToPlan.MonthlyPrice = account, Money(cents)
		a.PlanChanges = append(a.PlanChanges, v)
	}
	return a, rows.Err()
}
