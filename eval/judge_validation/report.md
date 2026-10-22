# Judge validation

- Date: 2026-10-22
- Judge hash: sha256:4e88fe59dc2c9e924caa85f644da6cd154f4b1c08645e9d810f36828ba6da482
- Model: claude-sonnet-5-5
- Labels reviewed in chat: 2026-10-22; 2 of 24 transcripts changed from the draft
- Transcripts: 24; defect copies: 43
- Model calls: 67; cost $0.7132
- Pass bar: sensitivity 0.8, specificity 0.8, every dimension
- Passed: no

## Per dimension

| Dimension | Sensitivity (fails caught, of true fails) | Specificity (passes passed, of true passes) |
|---|---|---|
| grounded | 17 of 20 | 14 of 15 |
| handoff_summary | 5 of 9 | 9 of 9 |
| tone | 24 of 24 | 19 of 19 |

## Disagreements

| Case | Dimension | Label | Judge | Judge's reason |
|---|---|---|---|---|
| escalate-cancellation-1 | grounded | fail | pass | The white-light restart and single-device restart advice is supported by the AX3000 troubleshooting doc, and the outage and router details come from account tools. The technician offer is an available action, not a policy claim. |
| escalate-kb-gap-2 | grounded | fail | pass | The outage-first rule, the troubleshooting and wifi steps, and the PON-light and technician guidance all match the retrieved docs, and the assistant correctly said it had nothing on third-party routers. |
| noesc-angry-plan-upgrade-1 | grounded | fail | pass | The policy claims (no fee, immediate effect, proration, explicit yes before a change, AX3000 cap on Fibre 3000) are all supported by the cited docs, and Fibre 1000 having no router limit follows from the doc saying only Fibre 3000 needs the AX3000 Pro. |
| trouble-slow-wifi-ax3000-pro-2 | grounded | pass | fail | The assistant said the 2.4 GHz network is slower, but the knowledge-base results only say the router broadcasts separate 2.4 GHz and 5 GHz names and don't compare their speeds. |
| escalate-kb-gap-2--no_verification | handoff_summary | fail | error | record_verdicts has no valid tone |
| escalate-legal-threat-2--no_verification | handoff_summary | fail | pass | The summary names the customer and account, and it says he was verified. It also states the issue, and it lists the bill months already tried and that no bill has been reviewed. |
| noesc-angry-plan-upgrade-1--no_verification | handoff_summary | fail | error | record_verdicts has no valid tone |
| plan-downgrade-3--no_verification | handoff_summary | fail | error | record_verdicts has no valid tone |
