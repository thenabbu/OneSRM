# SCOPE sync looped on a method the backend stopped publishing

Date: 2026-11-30
Surface: staging (`srm-dev.200871.xyz`), service `opensrm-dev`
Status: fixed in `fix/scope-dead-op-loop`

## Symptom

The staging log reported this line every few seconds while a tab was open:

```
scope.sync op=getStudentExamFeesDetails transport fault: SOAP fault:
Cannot find dispatch method for {http://ws.fipl.com/}getStudentExamFeesDetails
— aborting run, 27 stored op(s) kept
```

Three hours of logs held 13 of these faults, 8 aborted runs and 0 completions.
The account `ng2776` had `scope_fetched_at = 0`, so it never once looked fresh.

## Root causes

1. **The op is gone upstream.** The live WSDL on 2026-11-30 lists 45 operations.
   `getFeeDetails` is the only fee call left. Three ops in our catalog are not
   in it: `getStudentExamFeesDetails`, `getStudentTuitionFeesDetails`,
   `getFeetypeWisePG`. The service grew `getClientIp` and `isBlockedIp`.

2. **The fault was read as transport.** `client._checked_text` raised
   `ScopeTransportError` for any fault that was not a `NumberFormatException`.
   A fault that names a missing method is permanent: the upstream answered.

3. **An abort never stamps freshness.** `scope_cold_sync` keeps the old
   `scope_fetched_at` when a run aborts. That rule is correct for a dead
   upstream. With a permanently dead op it means the account stays stale for
   ever.

4. **Nothing recorded the per-op failure.** `_pending_ops` looked only at the
   stored `ts`. An op with no `ts` was pending on every visit, so each page
   load paid 17 upstream calls.

5. **A break discarded good answers.** The loop that stores results also
   decided the abort, and it ran in `pending` order. A fault early in that
   order dropped payloads that had already arrived: the log said `ok=0` while
   17 ops were dispatched.

## Fixes

- `client`: a fault whose message contains `Cannot find dispatch method`
  raises `ScopeError`. The pool maps that to a skipped op, not to a stopped run.
- `sync`: the run stores every `ok` result before the abort policy runs.
- `sync`: a permanent op failure writes `err` and `err_ts` into the stored
  entry, and keeps the payload that is already there (preserve-if-empty).
  `_pending_ops` treats a fresh `err_ts` as fresh, so the op backs off on its
  TTL.
- `sync`: `getStudentExamFeesDetails` and `getStudentTuitionFeesDetails` are
  COLD ops. A dead method, or its return, costs one probe a day.

## Verification

- `tests/unit/test_scope_client.py`: 29/29 pass.
- Both new cases are break-proved. Restoring the transport classification
  reports `dispatch fault read as transport`. Removing the `err_ts` check
  reports `dead op retried next run`.
- `bash scripts/gates.sh --fast`: GATES GREEN.

## Standing rule

A SOAP fault that names a missing method is permanent. Do not classify it as a
transport fault, and do not let one op abort a run. Diff `OPS` in
`app/scope/ops.py` against the live `?wsdl` before you trust any op count.

## Left unfixed on purpose

The fees tab loses its dues authority. `getStudentExamFeesDetails` was the only
source of real dues, and the `##` row from `getFeeDetails` reports paid equal to
total. The tab now falls back to that row, so it can show ₹0 to a student who
owes money. Wiring the portal's own fee page replaces it: formId 72 renders
`StudentFeePayment.jsp` (41 KB table with Raised Amount, Paid amount, Amount To
Pay, and the three due dates). That is a separate change with its own
verification.
