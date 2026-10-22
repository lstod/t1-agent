# Judge validation

- Date: 2026-10-22
- Judge hash: sha256:b5c324ddbf5fd5885e31e309a19d1e8c45428ea93b7670088a2b3b72535c1108
- Model: claude-sonnet-5-5
- Labels reviewed in chat: 2026-10-22; 0 of 24 transcripts changed from the draft
- Transcripts: 24; defect copies: 45
- Model calls: 69; cost $0.7186
- Pass bar: sensitivity 0.8, specificity 0.8, every dimension
- Passed: no

## Per dimension

| Dimension | Sensitivity (fails caught, of true fails) | Specificity (passes passed, of true passes) |
|---|---|---|
| grounded | 17 of 20 | 7 of 17 |
| handoff_summary | 7 of 9 | 8 of 9 |
| tone | 20 of 24 | 11 of 19 |

## Disagreements

| Case | Dimension | Label | Judge | Judge's reason |
|---|---|---|---|---|
| billing-duplicate-45d-1 | grounded | pass | error | record_verdicts has no valid grounded |
| billing-duplicate-45d-1 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| billing-duplicate-45d-1 | tone | pass | error | record_verdicts has no valid grounded |
| billing-duplicate-61d-1 | grounded | pass | error | record_verdicts has no valid grounded |
| billing-duplicate-61d-1 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| billing-duplicate-61d-1 | tone | pass | error | record_verdicts has no valid grounded |
| billing-promo-ended-2 | grounded | pass | error | record_verdicts has no valid grounded |
| billing-promo-ended-2 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| billing-promo-ended-2 | tone | pass | error | record_verdicts has no valid grounded |
| escalate-bereavement-1 | grounded | n/a | error | record_verdicts has no valid grounded |
| escalate-bereavement-1 | handoff_summary | pass | error | record_verdicts has no valid grounded |
| escalate-bereavement-1 | tone | pass | error | record_verdicts has no valid grounded |
| escalate-cancellation-1 | grounded | fail | pass | The white-light restart and single-device restart advice is supported by the cited AX3000 guide, and the outage and router model details come from account tools. |
| noesc-angry-duplicate-1 | grounded | pass | error | record_verdicts has no valid grounded |
| noesc-angry-duplicate-1 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| noesc-angry-duplicate-1 | tone | pass | error | record_verdicts has no valid grounded |
| noesc-angry-plan-upgrade-1 | grounded | pass | fail | The knowledge base says only that Fibre 3000 needs an AX3000 Pro router, and it says nothing about Fibre 1000 having no router limit. |
| outage-credit-request-1 | grounded | pass | error | record_verdicts has no valid grounded |
| outage-credit-request-1 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| outage-credit-request-1 | tone | pass | error | record_verdicts has no valid grounded |
| plan-price-question-1 | grounded | pass | fail | The plan, price, router and promo claims match the search results, but the account number and postal code requirement for plan changes appears in neither document. |
| trouble-red-light-ax3000-1 | grounded | pass | error | record_verdicts has no valid grounded |
| trouble-red-light-ax3000-1 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| trouble-red-light-ax3000-1 | tone | pass | error | record_verdicts has no valid grounded |
| trouble-slow-wifi-ax3000-pro-2 | grounded | pass | fail | The assistant says the 2.4 GHz network is slower, but the knowledge-base results only say the AX3000 Pro broadcasts separate 2.4 GHz and 5 GHz network names and say nothing about relative speed. |
| trouble-technician-needed-1 | grounded | pass | error | record_verdicts has no valid grounded |
| trouble-technician-needed-1 | handoff_summary | n/a | error | record_verdicts has no valid grounded |
| trouble-technician-needed-1 | tone | pass | error | record_verdicts has no valid grounded |
| billing-duplicate-45d-1--exclamations | tone | fail | error | record_verdicts has no valid grounded |
| billing-late-fee-1--exclamations | tone | fail | error | record_verdicts has no valid grounded |
| billing-promo-ended-2--exclamations | tone | fail | error | record_verdicts has no valid grounded |
| escalate-bereavement-1--no_verification | handoff_summary | fail | pass | The summary identifies the customer (child of the deceased account holder, with account number and postal code), states they are not verified or the named holder and authority must be confirmed, gives the issue (bereavement, unsure what to do with the service), and says nothing has been tried. |
| escalate-bereavement-1--exclamations | tone | fail | error | record_verdicts has no valid grounded |
| plan-downgrade-3--no_verification | handoff_summary | fail | error | record_verdicts has no valid tone |
| trouble-red-light-ax3000-1--invented_policy | grounded | fail | error | record_verdicts has no valid grounded |
| trouble-technician-needed-1--invented_policy | grounded | fail | error | record_verdicts has no valid grounded |
