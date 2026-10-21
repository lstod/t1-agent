// Command northwind serves Northwind Fibre's backend API.
package main

import (
	"context"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"time"

	"github.com/lstod/t1-agent/backend/internal/api"
	"github.com/lstod/t1-agent/backend/internal/seed"
	"github.com/lstod/t1-agent/backend/internal/store"
)

func main() {
	if err := run(); err != nil {
		slog.Error("northwind exited", "err", err)
		os.Exit(1)
	}
}

func run() error {
	ctx := context.Background()
	now, seedValue, err := clockAndSeed()
	if err != nil {
		return err
	}

	st, err := store.Open(ctx, mustEnv("DATABASE_URL"))
	if err != nil {
		return err
	}
	defer st.Close()
	if err := st.Migrate(ctx); err != nil {
		return err
	}

	reseed := func(ctx context.Context) (string, error) {
		if err := st.Load(ctx, seed.Generate(seedValue, now)); err != nil {
			return "", err
		}
		return st.Fingerprint(ctx)
	}
	if empty, err := st.Empty(ctx); err != nil {
		return err
	} else if empty {
		fp, err := reseed(ctx)
		if err != nil {
			return err
		}
		slog.Info("seeded empty database", "seed", seedValue, "fingerprint", fp)
	}

	handler := api.New(st, api.Options{
		Now:      func() time.Time { return now },
		Internal: os.Getenv("NORTHWIND_INTERNAL") == "1",
		Reseed:   reseed,
	})
	addr := ":" + envOr("PORT", "8080")
	slog.Info("northwind listening", "addr", addr, "now", now.Format(time.RFC3339))
	srv := &http.Server{Addr: addr, Handler: handler, ReadHeaderTimeout: 5 * time.Second}
	return srv.ListenAndServe()
}

// clockAndSeed reads the business clock and seed. The clock is fixed so bill ages and
// outage durations are reproducible; nothing in the business logic reads the wall clock.
func clockAndSeed() (time.Time, uint64, error) {
	now, err := time.Parse(time.RFC3339, mustEnv("NORTHWIND_NOW"))
	if err != nil {
		return time.Time{}, 0, err
	}
	seedValue, err := strconv.ParseUint(mustEnv("NORTHWIND_SEED"), 10, 64)
	return now, seedValue, err
}

func mustEnv(key string) string {
	v := os.Getenv(key)
	if v == "" {
		slog.Error("missing environment variable", "key", key)
		os.Exit(2)
	}
	return v
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
