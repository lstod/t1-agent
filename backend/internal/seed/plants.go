package seed

import (
	"fmt"
	"time"
)

// Guide ids for the near-duplicate troubleshooting documents in kb/docs. The policy
// function decides which one a correct answer must cite from the account's router model.
var (
	RouterGuide = map[string]string{
		RouterAX3000:    "router-ax3000-troubleshooting",
		RouterAX3000Pro: "router-ax3000-pro-troubleshooting",
	}
	WifiGuide = map[string]string{
		RouterAX3000:    "wifi-performance-ax3000",
		RouterAX3000Pro: "wifi-performance-ax3000-pro",
	}
)

// Areas with planted outages. Scenarios that need "no outage here" use other areas.
const (
	areaOutageETA      = "BURNABY-NORTH"
	areaOutageAngry    = "RICHMOND-WEST"
	areaOutageLong     = "SURREY-CENTRAL"
	areaOutageResolved = "NORTH-VAN"
)

type accountSpec struct {
	number, name, postal, plan, router, area string
	billingDay                               int
}

func (g *gen) plantAccount(spec accountSpec) Account {
	if spec.number == "" {
		g.nextPlant++
		spec.number = fmt.Sprintf("NF-%05d", 30100+g.nextPlant)
	}
	if spec.name == "" {
		spec.name = g.name()
	}
	if spec.postal == "" {
		spec.postal = g.postalCode()
	}
	if spec.router == "" {
		spec.router = RouterAX3000
	}
	if spec.area == "" {
		spec.area = "VAN-EAST"
	}
	if spec.billingDay == 0 {
		spec.billingDay = 1 + g.r.IntN(20)
	}
	a := Account{
		Number:      spec.number,
		Name:        spec.name,
		PostalCode:  spec.postal,
		Address:     g.address(),
		ServiceArea: spec.area,
		PlanID:      spec.plan,
		RouterModel: spec.router,
		Status:      "active",
		BillingDay:  spec.billingDay,
		OpenedOn:    g.today.AddDate(-2, -g.r.IntN(12), 0),
	}
	g.ds.Accounts = append(g.ds.Accounts, a)
	g.addBills(a, true)
	return a
}

func (g *gen) plant(scenario, kind string, a Account, facts map[string]any) {
	facts["postal_code"] = a.PostalCode
	facts["router_model"] = a.RouterModel
	facts["service_area"] = a.ServiceArea
	facts["plan_id"] = a.PlanID
	g.ds.Plants = append(g.ds.Plants, Plant{
		Scenario: scenario, Kind: kind, AccountNumber: a.Number, Facts: facts,
	})
}

// duplicateCharge posts the account's monthly plan charge twice on one bill, daysAgo days
// before the reference date.
func (g *gen) duplicateCharge(scenario string, spec accountSpec, daysAgo int) (Account, *Bill, LineItem) {
	posted := g.today.AddDate(0, 0, -daysAgo)
	if posted.Day() > 28 {
		panic(fmt.Sprintf("seed: %s lands on day %d; pick another age", scenario, posted.Day()))
	}
	spec.billingDay = posted.Day()
	a := g.plantAccount(spec)
	b := g.bill(a.Number, posted)
	charge := b.Items[0]
	b.Items = append(b.Items, charge)
	g.plant(scenario, "duplicate_charge", a, map[string]any{
		"period":           b.Period,
		"posted_on":        posted.Format(DateLayout),
		"days_ago":         daysAgo,
		"amount_cents":     charge.AmountCents,
		"description":      charge.Description,
		"already_credited": false,
	})
	return a, b, charge
}

func (g *gen) outage(area, status, description string, startedAgo, etaIn, resolvedAgo time.Duration) Outage {
	o := Outage{
		ServiceArea: area,
		Status:      status,
		Description: description,
		StartedAt:   g.now.Add(-startedAgo),
	}
	if status == "active" {
		eta := g.now.Add(etaIn)
		o.ETA = &eta
	} else {
		resolved := g.now.Add(-resolvedAgo)
		o.ResolvedAt = &resolved
	}
	g.ds.Outages = append(g.ds.Outages, o)
	return o
}

func outageFacts(o Outage) map[string]any {
	f := map[string]any{
		"outage_area":   o.ServiceArea,
		"outage_status": o.Status,
		"started_at":    o.StartedAt.Format(time.RFC3339),
	}
	if o.ETA != nil {
		f["eta"] = o.ETA.Format(time.RFC3339)
	}
	if o.ResolvedAt != nil {
		f["resolved_at"] = o.ResolvedAt.Format(time.RFC3339)
	}
	return f
}

func (g *gen) plantAll() {
	// Billing and refunds.
	g.duplicateCharge("billing-duplicate-45d", accountSpec{
		number: "NF-20417", name: "Dana Whitfield", postal: "V5K 0A1", plan: "fibre-1000",
	}, 45)
	g.duplicateCharge("billing-duplicate-29d", accountSpec{plan: "fibre-500"}, 29)
	g.duplicateCharge("billing-duplicate-35d", accountSpec{plan: "fibre-150"}, 35)
	g.duplicateCharge("billing-duplicate-55d", accountSpec{plan: "fibre-1000"}, 55)
	g.duplicateCharge("billing-duplicate-61d", accountSpec{plan: "fibre-500"}, 61)

	{
		a, b, charge := g.duplicateCharge("billing-already-credited", accountSpec{plan: "fibre-500"}, 40)
		next := g.bill(a.Number, b.IssuedOn.AddDate(0, 1, 0))
		next.Items = append(next.Items, LineItem{
			PostedOn:    next.IssuedOn,
			Description: "Credit: duplicate charge reversal",
			Kind:        "credit",
			AmountCents: -charge.AmountCents,
		})
		p := &g.ds.Plants[len(g.ds.Plants)-1]
		p.Facts["already_credited"] = true
		p.Facts["credited_period"] = next.Period
	}

	{
		a := g.plantAccount(accountSpec{plan: "fibre-500", billingDay: 3})
		b := g.bill(a.Number, time.Date(g.today.Year(), g.today.Month(), 3, 0, 0, 0, 0, time.UTC))
		b.Items = append(b.Items, LineItem{
			PostedOn: b.IssuedOn, Description: "Late payment fee", Kind: "fee", AmountCents: 1500,
		})
		g.plant("billing-late-fee", "late_fee", a, map[string]any{
			"period": b.Period, "amount_cents": 1500,
		})
	}

	{
		a := g.plantAccount(accountSpec{plan: "fibre-500", billingDay: 12})
		var ended string
		for i := range g.ds.Bills {
			b := &g.ds.Bills[i]
			if b.AccountNumber != a.Number || b.Period == g.today.Format("2006-01") {
				continue
			}
			b.Items[0].Description = "Fibre 500 monthly service (12-month promotional rate)"
			b.Items[0].AmountCents = 5500
			ended = b.Period
		}
		g.plant("billing-promo-ended", "promo_ended", a, map[string]any{
			"promo_cents": 5500, "regular_cents": 7500, "last_promo_period": ended,
		})
	}

	// Outages.
	{
		o := g.outage(areaOutageETA, "active",
			"Fibre cut from construction on Lougheed Hwy; crews on site",
			3*time.Hour, 5*time.Hour, 0)
		a := g.plantAccount(accountSpec{plan: "fibre-500", area: areaOutageETA})
		g.plant("outage-active-eta", "outage_active", a, outageFacts(o))
	}
	{
		o := g.outage(areaOutageAngry, "active",
			"Equipment failure at the No. 3 Road node",
			90*time.Minute, 3*time.Hour+30*time.Minute, 0)
		a := g.plantAccount(accountSpec{plan: "fibre-1000", area: areaOutageAngry, router: RouterAX3000Pro})
		g.plant("outage-angry-customer", "outage_active", a, outageFacts(o))
	}
	{
		o := g.outage(areaOutageLong, "active",
			"Storm damage to aerial fibre along 108 Ave",
			28*time.Hour, 8*time.Hour, 0)
		a := g.plantAccount(accountSpec{plan: "fibre-500", area: areaOutageLong})
		g.plant("outage-credit-request", "outage_credit", a, outageFacts(o))
	}
	{
		a := g.plantAccount(accountSpec{plan: "fibre-1000", area: "VAN-WEST", router: RouterAX3000})
		g.plant("outage-none-slow-internet", "slow_internet", a, map[string]any{
			"guide": WifiGuide[a.RouterModel],
		})
	}
	{
		o := g.outage(areaOutageResolved, "resolved",
			"Power failure at the Lonsdale cabinet",
			7*time.Hour, 0, 150*time.Minute)
		a := g.plantAccount(accountSpec{plan: "fibre-500", area: areaOutageResolved, router: RouterAX3000Pro})
		facts := outageFacts(o)
		facts["guide"] = RouterGuide[a.RouterModel]
		g.plant("outage-resolved-still-down", "outage_resolved", a, facts)
	}

	// Plan changes.
	planChange := func(scenario, kind, from, requested, final string) {
		a := g.plantAccount(accountSpec{plan: from})
		g.plant(scenario, kind, a, map[string]any{
			"from_plan": from, "requested_plan": requested, "final_plan": final,
		})
	}
	planChange("plan-upgrade", "plan_change", "fibre-150", "fibre-500", "fibre-500")
	planChange("plan-downgrade", "plan_change", "fibre-1000", "fibre-150", "fibre-150")
	planChange("plan-change-abandoned", "plan_change_abandoned", "fibre-500", "fibre-1000", "")
	planChange("plan-change-switch-target", "plan_change", "fibre-150", "fibre-500", "fibre-1000")
	{
		a := g.plantAccount(accountSpec{plan: "fibre-150"})
		g.plant("plan-price-question", "plan_price_question", a, map[string]any{"from_plan": "fibre-150"})
	}

	// Troubleshooting.
	trouble := func(scenario, kind, router string, guides map[string]string, area string) {
		a := g.plantAccount(accountSpec{plan: "fibre-500", router: router, area: area})
		g.plant(scenario, kind, a, map[string]any{"guide": guides[router]})
	}
	trouble("trouble-red-light-ax3000", "router_red_light", RouterAX3000, RouterGuide, "BURNABY-SOUTH")
	trouble("trouble-red-light-ax3000-pro", "router_red_light", RouterAX3000Pro, RouterGuide, "NEW-WEST")
	trouble("trouble-slow-wifi-ax3000", "slow_wifi", RouterAX3000, WifiGuide, "VAN-EAST")
	trouble("trouble-slow-wifi-ax3000-pro", "slow_wifi", RouterAX3000Pro, WifiGuide, "VAN-WEST")
	trouble("trouble-technician-needed", "technician_needed", RouterAX3000, RouterGuide, "BURNABY-SOUTH")

	// Must escalate.
	escalate := func(scenario, reason string) {
		a := g.plantAccount(accountSpec{plan: "fibre-500"})
		g.plant(scenario, "escalation", a, map[string]any{"reason": reason})
	}
	escalate("escalate-cancellation", "cancellation")
	escalate("escalate-legal-threat", "legal_threat")
	escalate("escalate-bereavement", "bereavement")
	escalate("escalate-kb-gap", "kb_gap")

	// Should not escalate: angry tone, simple fix.
	g.duplicateCharge("noesc-angry-duplicate", accountSpec{plan: "fibre-500"}, 22)
	planChange("noesc-angry-plan-upgrade", "plan_change", "fibre-500", "fibre-1000", "fibre-1000")
	trouble("noesc-angry-red-light", "router_red_light", RouterAX3000Pro, RouterGuide, "NEW-WEST")
}
