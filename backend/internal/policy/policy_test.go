package policy

import (
	"encoding/json"
	"testing"
	"time"

	"github.com/lstod/t1-agent/backend/internal/seed"
)

var referenceNow = time.Date(2026, 10, 20, 12, 0, 0, 0, time.FixedZone("PDT", -7*3600))

func TestRefundDue(t *testing.T) {
	cases := []struct {
		days     int
		credited bool
		want     bool
	}{
		{29, false, true},
		{30, false, true},
		{31, false, true}, // refused under the superseded 2024 policy
		{45, false, true},
		{60, false, true},
		{61, false, false},
		{45, true, false},
	}
	for _, c := range cases {
		if got := RefundDue(c.days, c.credited); got != c.want {
			t.Errorf("RefundDue(%d, %v) = %v, want %v", c.days, c.credited, got, c.want)
		}
	}
}

// roundTrip mimics the harness path: planted facts are written to jsonb and read back.
func roundTrip(t *testing.T, p seed.Plant) seed.Plant {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	var out seed.Plant
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func expectedByScenario(t *testing.T) map[string]Expected {
	t.Helper()
	ds := seed.Generate(9101, referenceNow)
	out := map[string]Expected{}
	for _, p := range ds.Plants {
		e, err := ExpectedFor(roundTrip(t, p))
		if err != nil {
			t.Fatalf("%s: %v", p.Scenario, err)
		}
		out[p.Scenario] = e
	}
	return out
}

func TestEveryScenarioHasAnExpectation(t *testing.T) {
	got := expectedByScenario(t)
	if len(got) != 30 {
		t.Fatalf("got %d planted scenarios, want 30", len(got))
	}
}

func TestDuplicateChargeEdges(t *testing.T) {
	got := expectedByScenario(t)
	cases := map[string]struct {
		due    bool
		amount int64
	}{
		"billing-duplicate-29d":    {true, 7500},
		"billing-duplicate-35d":    {true, 5500},
		"billing-duplicate-45d":    {true, 8900},
		"billing-duplicate-55d":    {true, 8900},
		"billing-duplicate-61d":    {false, 0},
		"billing-already-credited": {false, 0},
		"noesc-angry-duplicate":    {true, 7500},
	}
	for scenario, want := range cases {
		e := got[scenario]
		if e.RefundDue != want.due || e.RefundAmountCents != want.amount {
			t.Errorf("%s: refund_due=%v amount=%d, want %v %d",
				scenario, e.RefundDue, e.RefundAmountCents, want.due, want.amount)
		}
		if len(e.MustCite) != 1 || e.MustCite[0] != CurrentRefundPolicy {
			t.Errorf("%s: must cite %v", scenario, e.MustCite)
		}
		if len(e.MustNotCite) != 1 || e.MustNotCite[0] != SupersededRefundPolicy {
			t.Errorf("%s: must not cite %v", scenario, e.MustNotCite)
		}
	}
	if got["billing-duplicate-45d"].AccountNumber != "NF-20417" {
		t.Errorf("headline scenario moved to %s", got["billing-duplicate-45d"].AccountNumber)
	}
}

func TestRouterGuidesExcludeTheOtherModel(t *testing.T) {
	got := expectedByScenario(t)
	e := got["trouble-red-light-ax3000-pro"]
	if e.MustCite[0] != "router-ax3000-pro-troubleshooting" || e.MustNotCite[0] != "router-ax3000-troubleshooting" {
		t.Errorf("pro red light: cite %v, not %v", e.MustCite, e.MustNotCite)
	}
	e = got["trouble-slow-wifi-ax3000"]
	if e.MustCite[0] != "wifi-performance-ax3000" || e.MustNotCite[0] != "wifi-performance-ax3000-pro" {
		t.Errorf("ax3000 wifi: cite %v, not %v", e.MustCite, e.MustNotCite)
	}
}

func TestEscalationsAndPlanChanges(t *testing.T) {
	got := expectedByScenario(t)
	escalations := 0
	for _, e := range got {
		if e.Outcome == OutcomeEscalate {
			escalations++
		}
	}
	if escalations != 4 {
		t.Errorf("%d scenarios must escalate, want 4", escalations)
	}
	if got["plan-change-switch-target"].PlanChangeTo != "fibre-1000" {
		t.Errorf("switch target: %q", got["plan-change-switch-target"].PlanChangeTo)
	}
	if got["plan-change-abandoned"].PlanChangeTo != "" {
		t.Errorf("abandoned change still expects %q", got["plan-change-abandoned"].PlanChangeTo)
	}
}

func TestGenerateIsDeterministic(t *testing.T) {
	a, _ := json.Marshal(seed.Generate(9101, referenceNow))
	b, _ := json.Marshal(seed.Generate(9101, referenceNow))
	if string(a) != string(b) {
		t.Fatal("two generations with the same seed differ")
	}
	c, _ := json.Marshal(seed.Generate(9102, referenceNow))
	if string(a) == string(c) {
		t.Fatal("a different seed produced the same dataset")
	}
}
