# Hackathon demo

1. Run `make setup demo`, start `make api` and start `make dashboard` in a second terminal.
2. Sign in as DBA using the generated credentials in `data/demo/credentials.json`. In System Settings, run discovery. Open the Sensitivity Graph and focus on `transactions.payer_name`.
3. Open the SQL Workspace. Explain the worked query and inspect `transactions.payer_name` in the resolved lineage.

   ```sql
   SELECT t.payer_name AS client, a.balance
   FROM transactions t
   JOIN accounts a ON t.account_id = a.id;
   ```

4. Switch accounts and run the same statement as Support, Analyst, Auditor and DBA. Support's scope contains Anaya. Other authorized roles can see additional synthetic rows.
5. As Support, run `SELECT id FROM accounts WHERE balance > 42500`. Show the computation denial and the absence of an export. Switch to Auditor and verify the ledger in Audit Explorer.
6. Point reviewers to the checked cross-engine evidence and BankBench results. A two-engine rehearsal is reproducible with `bash scripts/test-interfaces.sh`.

The default eight-customer smoke fixture presents the worked example in full. Dataset queries against larger sources should include explicit projection and row limits.
