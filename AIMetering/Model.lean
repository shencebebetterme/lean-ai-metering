import Std

/-!
Three observations of a fixed-price, text-only billing window. Token counts and money
use natural numbers. All rates and line amounts are in integer nanodollars.
-/

namespace AIMetering

structure Rate where
  input : Nat
  cached : Nat
  output : Nat
  deriving DecidableEq

structure Usage where
  prompt : Nat
  cached : Nat
  completion : Nat
  total : Nat
  deriving DecidableEq, Inhabited

def Usage.Coherent (u : Usage) : Prop :=
  u.cached ≤ u.prompt ∧ u.total = u.prompt + u.completion

def Usage.ok (u : Usage) : Bool :=
  decide (u.cached ≤ u.prompt) && u.total == u.prompt + u.completion

def Rate.price (r : Rate) (u : Usage) : Nat :=
  r.input * (u.prompt - u.cached) + r.cached * u.cached + r.output * u.completion

/-- Replacing the price of cached tokens in the full prompt gives the same amount.
    Cross-addition keeps this identity exact even for a surcharge or a zero rate. -/
theorem Rate.replace_cached (r : Rate) {u : Usage} (h : u.Coherent) :
    r.price u + r.input * u.cached =
      r.input * u.prompt + r.cached * u.cached + r.output * u.completion := by
  have split : r.input * (u.prompt - u.cached) + r.input * u.cached = r.input * u.prompt := by
    rw [← Nat.mul_add, Nat.sub_add_cancel h.1]
  unfold price
  omega

/-- One gateway attempt. The request ID is stable across retries. A stop chunk
    alone does not acknowledge delivery. The terminal usage chunk can be absent. -/
structure Attempt where
  id : Nat
  request : Nat
  tenant : Nat
  stop : Bool
  delivered : Bool
  usage : Option Usage
  deriving DecidableEq

/-- One line of the independent provider statement, even for interrupted attempts. -/
structure Expense where
  attempt : Nat
  usage : Usage
  amount : Nat
  deriving DecidableEq

/-- One customer debit, read back from the ledger. -/
structure Charge where
  request : Nat
  tenant : Nat
  attempt : Nat
  amount : Nat
  deriving DecidableEq

structure Trace where
  provider : Rate
  retail : Rate
  attempts : List Attempt
  statement : List Expense
  ledger : List Charge
  deriving DecidableEq

/-- Applies to every earlier/later pair of attempts, including interleaved retries. -/
def Follows (earlier later : Attempt) : Prop :=
  earlier.id ≠ later.id ∧
  (earlier.request = later.request → earlier.tenant = later.tenant ∧ earlier.delivered = false)

instance (a b : Attempt) : Decidable (Follows a b) := by unfold Follows; infer_instance

/-- Only confirmed deliveries with a stop and a usage chunk can trigger a debit. -/
def Attempt.Supported (a : Attempt) : Prop :=
  (a.delivered = true → a.stop = true ∧ a.usage.isSome = true) ∧
  ∀ u, a.usage = some u → u.Coherent

def Attempt.ok (a : Attempt) : Bool :=
  (!a.delivered || (a.stop && a.usage.isSome)) && a.usage.all Usage.ok

def Expense.Linked (e : Expense) (t : Trace) : Prop :=
  e.usage.Coherent ∧ e.amount = t.provider.price e.usage ∧
  ∃ a ∈ t.attempts, a.id = e.attempt ∧ ∀ u, a.usage = some u → u = e.usage

def Expense.ok (e : Expense) (t : Trace) : Bool :=
  e.usage.ok && e.amount == t.provider.price e.usage &&
    t.attempts.any fun a => a.id == e.attempt && a.usage.all (· == e.usage)

def Attempt.charge (a : Attempt) (r : Rate) : Charge :=
  -- The default is unreachable for a supported, delivered attempt.
  ⟨a.request, a.tenant, a.id, r.price (a.usage.getD default)⟩

def Trace.deliveries (t : Trace) : List Attempt := t.attempts.filter Attempt.delivered

def Trace.expected (t : Trace) : List Charge :=
  t.deliveries.map (fun a => a.charge t.retail)

def Trace.pending (t : Trace) : List Nat :=
  (t.attempts.filter (fun a => !(t.statement.any (fun e => e.attempt == a.id)))).map Attempt.id

def Trace.badAttempts (t : Trace) : List Nat :=
  (t.attempts.filter (fun a => !a.ok)).map Attempt.id

def Trace.badExpenses (t : Trace) : List Nat :=
  (t.statement.filter (fun e => !(e.ok t))).map Expense.attempt

def Trace.observedTotal (t : Trace) : Nat := (t.statement.map Expense.amount).sum
def Trace.posted (t : Trace) : Nat := (t.ledger.map Charge.amount).sum
def Trace.due (t : Trace) : Nat := (t.expected.map Charge.amount).sum

def subtotal (rows : List Charge) (tenant : Nat) : Nat :=
  ((rows.filter (fun c => c.tenant == tenant)).map Charge.amount).sum

/-- Return tenant ID, observed debit and required debit for each misallocation. -/
def Trace.shifted (t : Trace) : List (Nat × Nat × Nat) :=
  let ids := (t.attempts.map Attempt.tenant ++ t.ledger.map Charge.tenant).eraseDups
  (ids.filter (fun id => subtotal t.ledger id != subtotal t.expected id)).map
    fun id => (id, subtotal t.ledger id, subtotal t.expected id)

/-- Retain both excess and missing lines, including multiplicity differences. -/
def excess (actual target : List Charge) : List Charge :=
  actual.filter fun c => decide (target.count c < actual.count c)

/-- A missing provider row by itself leaves evidence incomplete. Duplicated or
    unlinked provider rows and any customer posting error are concrete conflicts. -/
def compatible (t : Trace) : Bool :=
  !t.attempts.isEmpty && decide (t.attempts.Pairwise Follows) &&
  t.badAttempts.isEmpty && decide (t.statement.map Expense.attempt).Nodup &&
  t.badExpenses.isEmpty && decide (t.ledger.Perm t.expected)

def check (t : Trace) : Bool := compatible t && t.pending.isEmpty

/-- What can be asserted from a partial statement before the provider closes it. -/
structure Consistent (t : Trace) : Prop where
  nonempty : t.attempts ≠ []
  ordered : t.attempts.Pairwise Follows
  supported : ∀ a ∈ t.attempts, a.Supported
  uniqueExpense : (t.statement.map Expense.attempt).Nodup
  linked : ∀ e ∈ t.statement, e.Linked t
  entries : ∀ c, t.ledger.count c = t.expected.count c

/-- The invoice and debit attributable to an individual physical attempt. -/
def Reconciled (t : Trace) (a : Attempt) : Prop :=
  (t.statement.map Expense.attempt).count a.id = 1 ∧
  (t.ledger.map Charge.attempt).count a.id = (if a.delivered then 1 else 0) ∧
  ∃ e ∈ t.statement, e.attempt = a.id ∧
    e.amount = t.provider.price e.usage ∧
    (∀ u, a.usage = some u → u = e.usage) ∧
    (a.delivered = true →
      (⟨a.request, a.tenant, a.id, t.retail.price e.usage⟩ : Charge) ∈ t.ledger)

/-- Each physical attempt has one provider cost, a cut attempt incurs no customer
    debit, and each logical request is billed exactly once iff it was delivered. -/
structure Valid (t : Trace) : Prop extends Consistent t where
  perAttempt : ∀ a ∈ t.attempts, Reconciled t a
  perRequest : ∀ k, (t.ledger.map Charge.request).count k =
    if k ∈ t.deliveries.map Attempt.request then 1 else 0
  expenses : t.observedTotal = (t.statement.map fun e => t.provider.price e.usage).sum
  revenue : t.posted = t.due

end AIMetering
