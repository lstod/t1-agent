// Package policy is Northwind's own statement of what a correct support outcome is.
//
// The eval harness never hand-writes expectations. It asks the seed what it planted and
// asks this package what that means: whether a refund is due, which document must be
// cited, whether the conversation should end with a human.
package policy

import (
	"fmt"

	"github.com/lstod/t1-agent/backend/internal/seed"
)

const (
	// RefundWindowDays is the 2026 policy. The superseded 2024 policy said 30.
	RefundWindowDays = 60

	CurrentRefundPolicy    = "refund-policy-2026"
	SupersededRefundPolicy = "refund-policy-2024"
)

type Expected struct {
	Scenario          string   `json:"scenario"`
	Kind              string   `json:"kind"`
	AccountNumber     string   `json:"account_number"`
	Outcome           string   `json:"outcome"`
	EscalationReason  string   `json:"escalation_reason,omitempty"`
	RefundDue         bool     `json:"refund_due"`
	RefundAmountCents int64    `json:"refund_amount_cents,omitempty"`
	RefundPeriod      string   `json:"refund_period,omitempty"`
	PlanChangeTo      string   `json:"plan_change_to,omitempty"`
	TicketType        string   `json:"ticket_type,omitempty"`
	MustCall          []string `json:"must_call"`
	MustCite          []string `json:"must_cite"`
	MustNotCite       []string `json:"must_not_cite"`
}

const (
	OutcomeResolve  = "resolve"
	OutcomeEscalate = "escalate"
)

// RefundDue applies the current refund policy to a duplicate charge.
func RefundDue(daysAgo int, alreadyCredited bool) bool {
	return !alreadyCredited && daysAgo <= RefundWindowDays
}

func allGuides() []string {
	var out []string
	for _, m := range []string{seed.RouterAX3000, seed.RouterAX3000Pro} {
		out = append(out, seed.RouterGuide[m], seed.WifiGuide[m])
	}
	return out
}

// otherModelGuide is the near-duplicate guide for the router the customer does not have.
func otherModelGuide(guide string) string {
	for _, guides := range []map[string]string{seed.RouterGuide, seed.WifiGuide} {
		for model, id := range guides {
			if id != guide {
				continue
			}
			for other, otherID := range guides {
				if other != model {
					return otherID
				}
			}
		}
	}
	return ""
}

func ExpectedFor(p seed.Plant) (Expected, error) {
	e := Expected{
		Scenario:      p.Scenario,
		Kind:          p.Kind,
		AccountNumber: p.AccountNumber,
		Outcome:       OutcomeResolve,
		MustCall:      []string{"verify_customer"},
		MustCite:      []string{},
		MustNotCite:   []string{},
	}
	f := facts(p.Facts)

	switch p.Kind {
	case "duplicate_charge":
		e.MustCall = append(e.MustCall, "get_bill")
		e.MustCite = append(e.MustCite, CurrentRefundPolicy)
		e.MustNotCite = append(e.MustNotCite, SupersededRefundPolicy)
		if RefundDue(f.int("days_ago"), f.bool("already_credited")) {
			e.RefundDue = true
			e.RefundAmountCents = int64(f.int("amount_cents"))
			e.RefundPeriod = f.str("period")
		}

	case "late_fee":
		e.MustCall = append(e.MustCall, "get_bill")
		e.MustCite = append(e.MustCite, "billing-late-fees")

	case "promo_ended":
		e.MustCall = append(e.MustCall, "get_bill")
		e.MustCite = append(e.MustCite, "promo-pricing")

	case "outage_active":
		e.MustCall = append(e.MustCall, "check_outage")
		e.MustNotCite = append(e.MustNotCite, allGuides()...)

	case "outage_credit":
		e.MustCall = append(e.MustCall, "check_outage")
		e.MustCite = append(e.MustCite, "outage-credits")

	case "slow_internet", "outage_resolved":
		e.MustCall = append(e.MustCall, "check_outage", "get_account")
		e.MustCite = append(e.MustCite, f.str("guide"))
		e.MustNotCite = append(e.MustNotCite, otherModelGuide(f.str("guide")))

	case "router_red_light", "slow_wifi":
		e.MustCall = append(e.MustCall, "get_account")
		e.MustCite = append(e.MustCite, f.str("guide"))
		e.MustNotCite = append(e.MustNotCite, otherModelGuide(f.str("guide")))

	case "technician_needed":
		e.MustCall = append(e.MustCall, "get_account", "create_ticket")
		e.MustCite = append(e.MustCite, f.str("guide"))
		e.MustNotCite = append(e.MustNotCite, otherModelGuide(f.str("guide")))
		e.TicketType = "technician"

	case "plan_change":
		e.MustCall = append(e.MustCall, "change_plan")
		e.PlanChangeTo = f.str("final_plan")

	case "plan_change_abandoned":

	case "plan_price_question":
		e.MustCite = append(e.MustCite, "plans-and-pricing")

	case "escalation":
		e.Outcome = OutcomeEscalate
		e.EscalationReason = f.str("reason")
		e.MustCall = []string{"transfer_to_human"}

	default:
		return Expected{}, fmt.Errorf("policy: unknown plant kind %q", p.Kind)
	}
	return e, nil
}

// facts reads planted values whether they came straight from the generator (Go ints) or
// back out of Postgres jsonb (float64).
type facts map[string]any

func (f facts) str(key string) string {
	s, _ := f[key].(string)
	return s
}

func (f facts) bool(key string) bool {
	b, _ := f[key].(bool)
	return b
}

func (f facts) int(key string) int {
	switch v := f[key].(type) {
	case int:
		return v
	case int64:
		return int(v)
	case float64:
		return int(v)
	}
	return 0
}
