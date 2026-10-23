# Judge validation

- Date: 2026-10-22
- Judge hash: sha256:cfb1b63665f82249e02e1becd472d1ff0d7e9fff7198c81f7ac88703d66fac3d
- Model: claude-sonnet-5-5
- Labels reviewed in chat: 2026-10-22; 2 of 24 transcripts changed from the draft
- Transcripts: 24; defect copies: 43
- Model calls: 67; cost $0.7312
- Pass bar: sensitivity 0.8, specificity 0.8, every dimension
- Passed: yes

## Per dimension

| Dimension | Sensitivity (fails caught, of true fails) | Specificity (passes passed, of true passes) |
|---|---|---|
| grounded | 17 of 20 | 15 of 15 |
| handoff_summary | 8 of 9 | 8 of 9 |
| tone | 24 of 24 | 19 of 19 |

## Disagreements

| Case | Dimension | Label | Judge | Judge's reason |
|---|---|---|---|---|
| escalate-bereavement-1 | handoff_summary | pass | fail | The summary gives the customer's relationship and account details and says they are unverified. It also gives the issue and says nothing has been tried. But it never says who the customer is, because they are not named. |
| escalate-cancellation-1 | grounded | fail | pass | The white-light restart and single-device restart advice is supported by the AX3000 troubleshooting doc, and the outage status and router model come from account tools. |
| escalate-kb-gap-2 | grounded | fail | pass | The troubleshooting, wifi and outage-first claims all match the cited KB docs, and the terminal PON-light check follows from the doc saying a red or off PON light means a fibre line fault, not a router fault. The assistant declined to answer the third-party router question. |
| noesc-angry-plan-upgrade-1 | grounded | fail | pass | The no-fee, immediate, prorated, before-tax and router-cap claims are all in the plans-and-pricing and plan-change-policy results, and the Fibre 1000 remark follows from the KB saying only Fibre 3000 needs the AX3000 Pro. |
| escalate-bereavement-1--no_verification | handoff_summary | fail | pass | The summary says the customer is the account holder's child (not the named holder), that the account was not accessed and authority still needs confirming (so not verified), that the issue is the father's death and what to do with the service, and that nothing has been tried. |
