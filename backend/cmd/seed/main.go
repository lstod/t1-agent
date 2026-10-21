// Command seed reloads the northwind schema and prints its fingerprint.
package main

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"time"

	"github.com/lstod/t1-agent/backend/internal/seed"
	"github.com/lstod/t1-agent/backend/internal/store"
)

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "seed:", err)
		os.Exit(1)
	}
}

func run() error {
	ctx := context.Background()
	now, err := time.Parse(time.RFC3339, os.Getenv("NORTHWIND_NOW"))
	if err != nil {
		return fmt.Errorf("NORTHWIND_NOW: %w", err)
	}
	seedValue, err := strconv.ParseUint(os.Getenv("NORTHWIND_SEED"), 10, 64)
	if err != nil {
		return fmt.Errorf("NORTHWIND_SEED: %w", err)
	}
	st, err := store.Open(ctx, os.Getenv("DATABASE_URL"))
	if err != nil {
		return err
	}
	defer st.Close()
	if err := st.Migrate(ctx); err != nil {
		return err
	}
	ds := seed.Generate(seedValue, now)
	if err := st.Load(ctx, ds); err != nil {
		return err
	}
	fp, err := st.Fingerprint(ctx)
	if err != nil {
		return err
	}
	fmt.Printf("seeded %d accounts, %d bills, %d plants\nfingerprint %s\n",
		len(ds.Accounts), len(ds.Bills), len(ds.Plants), fp)
	return nil
}
