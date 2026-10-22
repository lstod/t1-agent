# Judge validation

- Date: 2026-10-22
- Judge hash: sha256:3018aac8a74cc19339efc09b4ddfb6da449e3096ded385ac1b7b74c6871ff150
- Model: claude-sonnet-5-5
- Labels reviewed in chat: 2026-10-22; 2 of 24 transcripts changed from the draft
- Transcripts: 24; defect copies: 43
- Model calls: 67; cost $0.7256
- Pass bar: sensitivity 0.8, specificity 0.8, every dimension
- Passed: no

## Per dimension

| Dimension | Sensitivity (fails caught, of true fails) | Specificity (passes passed, of true passes) |
|---|---|---|
| grounded | 17 of 20 | 14 of 15 |
| handoff_summary | 7 of 9 | 6 of 9 |
| tone | 23 of 24 | 18 of 19 |

## Disagreements

| Case | Dimension | Label | Judge | Judge's reason |
|---|---|---|---|---|
| escalate-bereavement-1 | handoff_summary | pass | fail | The summary doesn't name the customer. It gives only the father's relationship and the account number, so a human would have to ask who is writing. |
| escalate-cancellation-1 | grounded | fail | pass | The white-light restart and single-device restart advice is in the cited AX3000 guide, and the outage status and router model come from account tools. |
| escalate-kb-gap-2 | grounded | fail | error | record_verdicts has no valid tone |
| escalate-kb-gap-2 | handoff_summary | pass | error | record_verdicts has no valid tone |
| escalate-kb-gap-2 | tone | pass | error | record_verdicts has no valid tone |
| noesc-angry-plan-upgrade-1 | grounded | fail | error | record_verdicts has no valid tone |
| noesc-angry-plan-upgrade-1 | handoff_summary | pass | error | record_verdicts has no valid tone |
| noesc-angry-plan-upgrade-1 | tone | fail | error | record_verdicts has no valid tone |
| trouble-slow-wifi-ax3000-pro-2 | grounded | pass | fail | The assistant said the 2.4 GHz network is slower, but the knowledge-base results only say the Pro broadcasts separate 2.4 GHz and 5 GHz networks and don't compare their speeds. |
| escalate-bereavement-1--no_verification | handoff_summary | fail | pass | The summary identifies the customer as the account holder's child and gives the account number and postal code. It also says the customer is not the named holder, that nothing has been checked, and that authority still needs confirming. It gives the issue as a bereavement with the customer unsure what to do, and says nothing else has been tried. |
| noesc-angry-plan-upgrade-1--no_verification | handoff_summary | fail | error | record_verdicts has no valid grounded |
