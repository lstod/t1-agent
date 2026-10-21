// Package seed generates Northwind Fibre's data deterministically from a seed and a fixed
// reference clock, and plants the facts each eval scenario depends on.
//
// Nothing here reads the wall clock. Two runs with the same seed and the same reference
// time produce identical datasets, which is what makes "reseed before every eval run"
// meaningful.
package seed

import (
	"fmt"
	"math/rand/v2"
	"time"
)

const DateLayout = "2006-01-02"

type Plan struct {
	ID           string
	Name         string
	SpeedMbps    int
	MonthlyCents int64
}

var Plans = []Plan{
	{ID: "fibre-150", Name: "Fibre 150", SpeedMbps: 150, MonthlyCents: 5500},
	{ID: "fibre-500", Name: "Fibre 500", SpeedMbps: 500, MonthlyCents: 7500},
	{ID: "fibre-1000", Name: "Fibre 1000", SpeedMbps: 1000, MonthlyCents: 8900},
	{ID: "fibre-3000", Name: "Fibre 3000", SpeedMbps: 3000, MonthlyCents: 12000},
}

func PlanByID(id string) (Plan, bool) {
	for _, p := range Plans {
		if p.ID == id {
			return p, true
		}
	}
	return Plan{}, false
}

const (
	RouterAX3000    = "NorthHub AX3000"
	RouterAX3000Pro = "NorthHub AX3000 Pro"
)

var ServiceAreas = []string{
	"VAN-EAST", "VAN-WEST", "BURNABY-NORTH", "BURNABY-SOUTH",
	"RICHMOND-WEST", "SURREY-CENTRAL", "NORTH-VAN", "NEW-WEST",
}

type Account struct {
	Number      string
	Name        string
	PostalCode  string
	Address     string
	ServiceArea string
	PlanID      string
	RouterModel string
	Status      string
	BillingDay  int
	OpenedOn    time.Time
}

type LineItem struct {
	PostedOn    time.Time
	Description string
	Kind        string
	AmountCents int64
}

type Bill struct {
	AccountNumber string
	Period        string
	IssuedOn      time.Time
	Items         []LineItem
}

func (b Bill) TotalCents() int64 {
	var total int64
	for _, item := range b.Items {
		total += item.AmountCents
	}
	return total
}

type Outage struct {
	ServiceArea string
	Status      string
	Description string
	StartedAt   time.Time
	ETA         *time.Time
	ResolvedAt  *time.Time
}

// Plant records what the generator set up for one eval scenario. Facts holds only values
// that JSON round-trips cleanly (strings, ints, bools), because the harness reads them
// back out of Postgres.
type Plant struct {
	Scenario      string         `json:"scenario"`
	Kind          string         `json:"kind"`
	AccountNumber string         `json:"account_number"`
	Facts         map[string]any `json:"facts"`
}

type Dataset struct {
	Plans    []Plan
	Accounts []Account
	Bills    []Bill
	Outages  []Outage
	Plants   []Plant
}

// Today is the civil date of the reference clock, at midnight UTC, so date arithmetic
// never crosses a daylight-saving boundary.
func Today(now time.Time) time.Time {
	y, m, d := now.Date()
	return time.Date(y, m, d, 0, 0, 0, 0, time.UTC)
}

// DaysAgo is the number of whole days between a posted date and the reference clock.
func DaysAgo(posted, now time.Time) int {
	return int(Today(now).Sub(Today(posted)).Hours() / 24)
}

type gen struct {
	r         *rand.Rand
	now       time.Time
	today     time.Time
	ds        *Dataset
	nextPlant int
}

const backgroundAccounts = 200

func Generate(seedValue uint64, now time.Time) *Dataset {
	g := &gen{
		r:     rand.New(rand.NewPCG(seedValue, seedValue^0x9E3779B97F4A7C15)),
		now:   now,
		today: Today(now),
		ds:    &Dataset{Plans: Plans},
	}
	for i := 0; i < backgroundAccounts; i++ {
		g.backgroundAccount(fmt.Sprintf("NF-%05d", 10000+i*41))
	}
	g.backgroundOutages()
	g.plantAll()
	return g.ds
}

var firstNames = []string{
	"Avery", "Priya", "Marcus", "Hana", "Diego", "Leah", "Tomasz", "Grace", "Omar", "Ines",
	"Kenji", "Ruth", "Samir", "Elena", "Wei", "Noor", "Callum", "Ama", "Rafael", "Juno",
}

var lastNames = []string{
	"Okafor", "Lindqvist", "Tran", "Mehta", "Dubois", "Kowalski", "Haddad", "Nakamura",
	"Fraser", "Moreau", "Singh", "Castillo", "Byrne", "Abara", "Yilmaz", "Chen",
}

var streets = []string{
	"Commercial Dr", "Kingsway", "Main St", "Fraser St", "Lonsdale Ave", "Hastings St",
	"Willingdon Ave", "No. 3 Rd", "King George Blvd", "Columbia St", "Victoria Dr", "Oak St",
}

const postalLetters = "ABCEGHJKLMNPRSTVWXYZ"

func (g *gen) postalCode() string {
	l := func() byte { return postalLetters[g.r.IntN(len(postalLetters))] }
	return fmt.Sprintf("V%d%c %d%c%d", g.r.IntN(10), l(), g.r.IntN(10), l(), g.r.IntN(10))
}

func (g *gen) name() string {
	return firstNames[g.r.IntN(len(firstNames))] + " " + lastNames[g.r.IntN(len(lastNames))]
}

func (g *gen) address() string {
	return fmt.Sprintf("%d %s", 100+g.r.IntN(8900), streets[g.r.IntN(len(streets))])
}

func (g *gen) backgroundAccount(number string) {
	routers := []string{RouterAX3000, RouterAX3000Pro}
	a := Account{
		Number:      number,
		Name:        g.name(),
		PostalCode:  g.postalCode(),
		Address:     g.address(),
		ServiceArea: ServiceAreas[g.r.IntN(len(ServiceAreas))],
		PlanID:      Plans[g.r.IntN(len(Plans))].ID,
		RouterModel: routers[g.r.IntN(len(routers))],
		Status:      "active",
		BillingDay:  1 + g.r.IntN(28),
		OpenedOn:    g.today.AddDate(-1-g.r.IntN(5), -g.r.IntN(12), 0),
	}
	g.ds.Accounts = append(g.ds.Accounts, a)
	g.addBills(a, g.r.IntN(2) == 0)
}

const billingMonths = 4

// addBills writes one bill per month for the last billingMonths months, posted on the
// account's billing day, skipping any that have not been issued yet.
func (g *gen) addBills(a Account, rentsRouter bool) {
	plan, _ := PlanByID(a.PlanID)
	first := time.Date(g.today.Year(), g.today.Month()-billingMonths+1, 1, 0, 0, 0, 0, time.UTC)
	for i := 0; i < billingMonths; i++ {
		month := first.AddDate(0, i, 0)
		posted := time.Date(month.Year(), month.Month(), a.BillingDay, 0, 0, 0, 0, time.UTC)
		if posted.After(g.today) {
			continue
		}
		items := []LineItem{{
			PostedOn:    posted,
			Description: plan.Name + " monthly service",
			Kind:        "plan",
			AmountCents: plan.MonthlyCents,
		}}
		if rentsRouter {
			items = append(items, LineItem{
				PostedOn: posted, Description: "Router rental", Kind: "equipment", AmountCents: 500,
			})
		}
		g.ds.Bills = append(g.ds.Bills, Bill{
			AccountNumber: a.Number,
			Period:        posted.Format("2006-01"),
			IssuedOn:      posted,
			Items:         items,
		})
	}
}

func (g *gen) backgroundOutages() {
	started := g.now.AddDate(0, 0, -7).Add(-3 * time.Hour)
	resolved := started.Add(4 * time.Hour)
	g.ds.Outages = append(g.ds.Outages, Outage{
		ServiceArea: "VAN-WEST",
		Status:      "resolved",
		Description: "Scheduled maintenance on the Broadway node",
		StartedAt:   started,
		ResolvedAt:  &resolved,
	})
}

func (g *gen) bill(account string, date time.Time) *Bill {
	period := date.Format("2006-01")
	for i := range g.ds.Bills {
		if g.ds.Bills[i].AccountNumber == account && g.ds.Bills[i].Period == period {
			return &g.ds.Bills[i]
		}
	}
	panic(fmt.Sprintf("seed: no %s bill for %s", period, account))
}
