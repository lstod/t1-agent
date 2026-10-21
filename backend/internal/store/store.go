// Package store is the northwind schema: migrations, seeding, and the queries behind the API.
package store

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"sort"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/lstod/t1-agent/backend/internal/seed"
	"github.com/lstod/t1-agent/backend/migrations"
)

var (
	ErrNotFound     = errors.New("not found")
	ErrUnknownPlan  = errors.New("unknown plan")
	ErrSamePlan     = errors.New("account is already on that plan")
	ErrTokenInvalid = errors.New("confirmation token missing, used, expired, or for a different plan")
)

type Store struct {
	pool *pgxpool.Pool
}

func Open(ctx context.Context, url string) (*Store, error) {
	pool, err := pgxpool.New(ctx, url)
	if err != nil {
		return nil, err
	}
	deadline := time.Now().Add(30 * time.Second)
	for {
		if err = pool.Ping(ctx); err == nil {
			return &Store{pool: pool}, nil
		}
		if time.Now().After(deadline) {
			return nil, fmt.Errorf("store: database not reachable: %w", err)
		}
		time.Sleep(500 * time.Millisecond)
	}
}

func (s *Store) Close() { s.pool.Close() }

func (s *Store) Migrate(ctx context.Context) error {
	if _, err := s.pool.Exec(ctx,
		`CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY)`); err != nil {
		return err
	}
	names, err := fs.Glob(migrations.FS, "*.sql")
	if err != nil {
		return err
	}
	sort.Strings(names)
	for _, name := range names {
		var applied bool
		if err := s.pool.QueryRow(ctx,
			`SELECT EXISTS (SELECT 1 FROM schema_migrations WHERE version = $1)`, name).Scan(&applied); err != nil {
			return err
		}
		if applied {
			continue
		}
		sql, err := migrations.FS.ReadFile(name)
		if err != nil {
			return err
		}
		err = pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
			if _, err := tx.Conn().PgConn().Exec(ctx, string(sql)).ReadAll(); err != nil {
				return fmt.Errorf("%s: %w", name, err)
			}
			_, err := tx.Exec(ctx, `INSERT INTO schema_migrations (version) VALUES ($1)`, name)
			return err
		})
		if err != nil {
			return err
		}
	}
	return nil
}

func (s *Store) Empty(ctx context.Context) (bool, error) {
	var n int
	err := s.pool.QueryRow(ctx, `SELECT count(*) FROM accounts`).Scan(&n)
	return n == 0, err
}

// seededTables is every table the fingerprint covers, in load order.
var seededTables = []struct{ name, order string }{
	{"plans", "id"},
	{"accounts", "account_number"},
	{"bills", "id"},
	{"line_items", "id"},
	{"outages", "id"},
	{"planted_facts", "scenario"},
	{"tickets", "id"},
	{"plan_changes", "id"},
	{"sessions", "token"},
	{"confirmation_tokens", "token"},
}

// Load replaces every northwind row with the dataset, in one transaction.
func (s *Store) Load(ctx context.Context, ds *seed.Dataset) error {
	return pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		names := make([]string, len(seededTables))
		for i, t := range seededTables {
			names[i] = t.name
		}
		if _, err := tx.Exec(ctx, "TRUNCATE "+strings.Join(names, ", ")+" RESTART IDENTITY CASCADE"); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `SELECT setval('ticket_seq', 88200, false)`); err != nil {
			return err
		}

		for _, p := range ds.Plans {
			if _, err := tx.Exec(ctx,
				`INSERT INTO plans (id, name, speed_mbps, monthly_cents) VALUES ($1, $2, $3, $4)`,
				p.ID, p.Name, p.SpeedMbps, p.MonthlyCents); err != nil {
				return err
			}
		}

		accounts := make([][]any, len(ds.Accounts))
		for i, a := range ds.Accounts {
			accounts[i] = []any{a.Number, a.Name, a.PostalCode, a.Address, a.ServiceArea,
				a.PlanID, a.RouterModel, a.Status, a.BillingDay, a.OpenedOn}
		}
		if _, err := tx.CopyFrom(ctx, pgx.Identifier{"accounts"},
			[]string{"account_number", "name", "postal_code", "address", "service_area",
				"plan_id", "router_model", "status", "billing_day", "opened_on"},
			pgx.CopyFromRows(accounts)); err != nil {
			return err
		}

		batch := &pgx.Batch{}
		for _, b := range ds.Bills {
			batch.Queue(`INSERT INTO bills (account_number, period, issued_on, total_cents)
				VALUES ($1, $2, $3, $4) RETURNING id`, b.AccountNumber, b.Period, b.IssuedOn, b.TotalCents())
		}
		results := tx.SendBatch(ctx, batch)
		var items [][]any
		for _, b := range ds.Bills {
			var id int64
			if err := results.QueryRow().Scan(&id); err != nil {
				results.Close()
				return err
			}
			for _, li := range b.Items {
				items = append(items, []any{id, li.PostedOn, li.Description, li.Kind, li.AmountCents})
			}
		}
		if err := results.Close(); err != nil {
			return err
		}
		if _, err := tx.CopyFrom(ctx, pgx.Identifier{"line_items"},
			[]string{"bill_id", "posted_on", "description", "kind", "amount_cents"},
			pgx.CopyFromRows(items)); err != nil {
			return err
		}

		for _, o := range ds.Outages {
			if _, err := tx.Exec(ctx, `INSERT INTO outages
				(service_area, status, description, started_at, eta, resolved_at)
				VALUES ($1, $2, $3, $4, $5, $6)`,
				o.ServiceArea, o.Status, o.Description, o.StartedAt, o.ETA, o.ResolvedAt); err != nil {
				return err
			}
		}

		for _, p := range ds.Plants {
			raw, err := json.Marshal(p.Facts)
			if err != nil {
				return err
			}
			if _, err := tx.Exec(ctx, `INSERT INTO planted_facts (scenario, kind, account_number, facts)
				VALUES ($1, $2, $3, $4)`, p.Scenario, p.Kind, p.AccountNumber, raw); err != nil {
				return err
			}
		}
		return nil
	})
}

// Fingerprint hashes every northwind row in a fixed order. Two reseeds with the same seed
// and reference clock must give the same value.
func (s *Store) Fingerprint(ctx context.Context) (string, error) {
	conn, err := s.pool.Acquire(ctx)
	if err != nil {
		return "", err
	}
	defer conn.Release()
	if _, err := conn.Exec(ctx, `SET TIME ZONE 'UTC'`); err != nil {
		return "", err
	}
	h := sha256.New()
	for _, t := range seededTables {
		var rows string
		q := fmt.Sprintf(`SELECT coalesce(string_agg(row_to_json(t)::text, E'\n' ORDER BY %s), '')
			FROM %s t`, t.order, t.name)
		if err := conn.QueryRow(ctx, q).Scan(&rows); err != nil {
			return "", err
		}
		fmt.Fprintf(h, "%s\n%s\n", t.name, rows)
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func (s *Store) VerifyCustomer(ctx context.Context, account, postal string) (bool, error) {
	var ok bool
	err := s.pool.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM accounts
		WHERE account_number = $1 AND replace(upper(postal_code), ' ', '') = $2)`,
		account, postal).Scan(&ok)
	return ok, err
}

func (s *Store) CreateSession(ctx context.Context, token, account string, expires time.Time) error {
	_, err := s.pool.Exec(ctx,
		`INSERT INTO sessions (token, account_number, expires_at) VALUES ($1, $2, $3)`,
		token, account, expires)
	return err
}

func (s *Store) SessionAccount(ctx context.Context, token string) (string, error) {
	var account string
	err := s.pool.QueryRow(ctx,
		`SELECT account_number FROM sessions WHERE token = $1 AND expires_at > now()`, token).Scan(&account)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", ErrNotFound
	}
	return account, err
}
