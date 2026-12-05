# Hackathon demo

1. Run `make setup demo`, start `make api` and start `make dashboard` in a second terminal.
2. Sign in as DBA using the generated credentials in `data/demo/credentials.json`. In System Settings, run discovery. Open the Sensitivity Graph and focus on `transactions.payer_name`.
3. Open the SQL Workspace. Explain the worked query and inspect `transactions.payer_name` in the resolved lineage.

   ```sql
   SELECT t.payer_name AS client, a.balance
   FROM transactions t
   JOIN accounts a ON t.account_id = a.id;
   ```

4. Use **Account → Switch account** to sign in independently as each role. Support sees `A***` with a redacted balance in its customer scope. Analyst sees a scoped HMAC token and balance. The audit-case Auditor sees the synthetic name and balance. DBA sees two redacted values. Use **Public columns** to show allowed transaction references and channels as DBA.
5. As Support, run `SELECT id FROM accounts WHERE balance > 42500`. Show the computation denial and the absence of an export. Switch to Auditor and verify the ledger in Audit Explorer.
6. Point reviewers to the checked cross-engine evidence and BankBench results. A two-engine rehearsal is reproducible with `bash scripts/test-interfaces.sh`.

The default eight-customer smoke fixture presents the worked example in full. Dataset queries against larger sources should include explicit projection and row limits.

**Edit SQL** clears the current result and disables its export. The CSV download checks the
active session, policy, catalogue and schema again. Validate and Explain record a policy
decision without executing the source statement.

Policy Studio previews the selected column and, for policy managers, simulates the four
roles. The draft editor applies exact-column restrictions. Publishing checks the expected
version and records the new version with its audit event.

BankBench displays the pinned publication and Viewer audit alongside any locally available
manifests. The gateway reads the versioned records from `docs/` by default. Set
`VEILIX_RESEARCH_PATH` when the gateway runs from a different working directory.
