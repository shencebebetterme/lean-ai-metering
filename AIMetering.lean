import AIMetering.Model

/-! The executable tests are local. The conclusions join records across the three
    lists and quantify over every attempt and every logical request. -/

namespace AIMetering

@[simp] theorem Usage.ok_iff (u : Usage) : u.ok = true ↔ u.Coherent := by
  simp [ok, Coherent]

@[simp] theorem Attempt.ok_iff (a : Attempt) : a.ok = true ↔ a.Supported := by
  rcases a with ⟨_, _, _, s, d, (_ | u)⟩ <;> cases s <;> cases d <;>
    simp [ok, Supported, Option.all]

@[simp] theorem Expense.ok_iff (e : Expense) (t : Trace) : e.ok t = true ↔ e.Linked t := by
  have agree (a : Attempt) : a.usage.all (· == e.usage) = true ↔
      ∀ u, a.usage = some u → u = e.usage := by
    cases a.usage <;> simp [Option.all]
  simp [ok, Linked, List.any_eq_true, agree, and_assoc]

theorem compatible_iff {t : Trace} : compatible t = true ↔ Consistent t := by
  simp [compatible, Trace.badAttempts, Trace.badExpenses, List.filter_eq_nil_iff,
    List.perm_iff_count]
  constructor
  · rintro ⟨⟨⟨⟨⟨a, b⟩, c⟩, d⟩, e⟩, f⟩
    exact ⟨a, b, c, d, e, f⟩
  · exact fun h => ⟨⟨⟨⟨⟨h.nonempty, h.ordered⟩, h.supported⟩, h.uniqueExpense⟩,
      h.linked⟩, h.entries⟩

theorem pending_iff {t : Trace} : t.pending.isEmpty = true ↔
    ∀ a ∈ t.attempts, ∃ e ∈ t.statement, e.attempt = a.id := by
  simp [Trace.pending, List.filter_eq_nil_iff]

private theorem Consistent.perm {t : Trace} (h : Consistent t) :
    t.ledger.Perm t.expected := List.perm_iff_count.mpr h.entries

theorem Consistent.per_tenant {t : Trace} (h : Consistent t) (id : Nat) :
    subtotal t.ledger id = subtotal t.expected id :=
  ((h.perm.filter (fun c : Charge => c.tenant == id)).map Charge.amount).sum_nat

theorem Consistent.no_shift {t : Trace} (h : Consistent t) : t.shifted = [] := by
  simp [Trace.shifted, h.per_tenant]

theorem Consistent.ids {t : Trace} (h : Consistent t) :
    (t.attempts.map Attempt.id).Nodup := by
  rw [List.Nodup, List.pairwise_map]
  exact h.ordered.imp (fun f => f.1)

/-- All retries of a request precede its only possible delivery. -/
theorem Consistent.request_ids {t : Trace} (h : Consistent t) :
    (t.deliveries.map Attempt.request).Nodup := by
  rw [List.Nodup, List.pairwise_map]
  apply (h.ordered.filter Attempt.delivered).imp_of_mem
  intro a b ha _ h eq
  have delivered := (List.mem_filter.mp ha).2
  have earlier := (h.2 eq).2
  simp [delivered] at earlier

private theorem same_key {α : Type} {xs : List α} {f : α → Nat}
    (h : (xs.map f).Nodup) {a b : α} (ha : a ∈ xs) (hb : b ∈ xs) (he : f a = f b) :
    a = b := by
  induction xs with
  | nil => contradiction
  | cons x xs ih =>
    rw [List.map_cons, List.nodup_cons] at h
    rcases List.mem_cons.mp ha with rfl | ha' <;>
      rcases List.mem_cons.mp hb with rfl | hb'
    · rfl
    · exact False.elim (h.1 (List.mem_map.mpr ⟨_, hb', he.symm⟩))
    · exact False.elim (h.1 (List.mem_map.mpr ⟨_, ha', he⟩))
    · exact ih h.2 ha' hb'

/-- Physical attempts remain distinct even when requests or amounts coincide. -/
theorem Consistent.per_attempt {t : Trace} (h : Consistent t)
    {a : Attempt} (ha : a ∈ t.attempts) :
    (t.ledger.map Charge.attempt).count a.id = if a.delivered then 1 else 0 := by
  have unique : (t.deliveries.map Attempt.id).Nodup := by
    rw [List.Nodup, List.pairwise_map]
    exact (h.ordered.filter Attempt.delivered).imp (fun f => f.1)
  have seen : a.id ∈ t.deliveries.map Attempt.id ↔ a.delivered = true := by
    constructor
    · intro hx
      obtain ⟨b, hb, eq⟩ := List.mem_map.mp hx
      obtain ⟨mem, done⟩ := List.mem_filter.mp hb
      rw [← same_key h.ids mem ha eq]
      exact done
    · exact fun hd => List.mem_map.mpr ⟨a, List.mem_filter.mpr ⟨ha, hd⟩, rfl⟩
  rw [(h.perm.map Charge.attempt).count_eq, Trace.expected, List.map_map]
  change (t.deliveries.map Attempt.id).count a.id = _
  rw [unique.count]
  simp only [seen]

theorem Consistent.per_request {t : Trace} (h : Consistent t) (k : Nat) :
    (t.ledger.map Charge.request).count k =
      if k ∈ t.deliveries.map Attempt.request then 1 else 0 := by
  rw [(h.perm.map Charge.request).count_eq, Trace.expected, List.map_map]
  exact h.request_ids.count

/-- Resolve the independent invoice line by attempt ID. The customer row has to
    use that same usage record, including its cache counts, at the retail rate. -/
theorem Consistent.join {t : Trace} (h : Consistent t)
    {a : Attempt} (ha : a ∈ t.attempts)
    (evidence : ∃ e ∈ t.statement, e.attempt = a.id) : Reconciled t a := by
  obtain ⟨e, he, id⟩ := evidence
  obtain ⟨_, price, a', ha', link, observed⟩ := h.linked e he
  have : a' = a := same_key h.ids ha' ha (link.trans id)
  subst a'
  refine ⟨?_, h.per_attempt ha, e, he, id, price, observed, ?_⟩
  · rw [h.uniqueExpense.count, ite_eq_left (List.mem_map.mpr ⟨e, he, id⟩)]
  · intro hd
    have someUsage := ((h.supported a ha).1 hd).2
    obtain ⟨u, hu⟩ := Option.isSome_iff_exists.mp someUsage
    have post : a.charge t.retail ∈ t.ledger :=
      h.perm.mem_iff.mpr (List.mem_map.mpr ⟨a, List.mem_filter.mpr ⟨ha, hd⟩, rfl⟩)
    simpa [Attempt.charge, hu, observed u hu] using post

theorem sound {t : Trace} (h : check t = true) : Valid t := by
  rw [check, Bool.and_eq_true, compatible_iff, pending_iff] at h
  obtain ⟨consistent, covered⟩ := h
  refine ⟨consistent, fun a ha => consistent.join ha (covered a ha),
    consistent.per_request, ?_, (consistent.perm.map Charge.amount).sum_nat⟩
  apply congrArg List.sum
  rw [List.map_inj_left]
  exact fun e he => (consistent.linked e he).2.1

theorem complete {t : Trace} (h : Valid t) : check t = true := by
  rw [check, Bool.and_eq_true, compatible_iff, pending_iff]
  refine ⟨h.toConsistent, ?_⟩
  intro a ha
  obtain ⟨_, _, e, he, id, _⟩ := h.perAttempt a ha
  exact ⟨e, he, id⟩

theorem check_iff (t : Trace) : check t = true ↔ Valid t := ⟨sound, complete⟩

theorem pending_mem_iff {t : Trace} {id : Nat} : id ∈ t.pending ↔
    ∃ a ∈ t.attempts, (∀ e ∈ t.statement, e.attempt ≠ a.id) ∧ a.id = id := by
  simp [Trace.pending, List.mem_map, List.mem_filter, and_assoc]

def Trace.addExpense (t : Trace) (id : Nat) (u : Usage) : Trace :=
  { t with statement := ⟨id, u, t.provider.price u⟩ :: t.statement }

/-- With one pending attempt whose stream had no usage chunk, *every* coherent
    provider count is consistent with the observed streams and customer ledger.
    The statement must be obtained independently before closing the window. -/
theorem complete_missing {t : Trace} (ht : Consistent t) {a : Attempt}
    (ha : a ∈ t.attempts) (absent : a.usage = none) (pending : t.pending = [a.id])
    {u : Usage} (hu : u.Coherent) : Valid (t.addExpense a.id u) := by
  let t' := t.addExpense a.id u
  have missing : a.id ∉ t.statement.map Expense.attempt := by
    intro hm
    obtain ⟨x, _, none, eq⟩ := pending_mem_iff.mp
      (show a.id ∈ t.pending by simp [pending])
    obtain ⟨e, he, heq⟩ := List.mem_map.mp hm
    exact none e he (heq.trans eq.symm)
  have fresh : Consistent t' := by
    refine ⟨ht.nonempty, ht.ordered, ht.supported, ?_, ?_, ht.entries⟩
    · exact List.nodup_cons.mpr ⟨missing, ht.uniqueExpense⟩
    · intro e he
      rcases List.mem_cons.mp he with rfl | old
      · exact ⟨hu, rfl, a, ha, rfl, by simp [absent]⟩
      · exact ht.linked e old
  apply sound
  rw [check, Bool.and_eq_true, compatible_iff, pending_iff]
  refine ⟨fresh, ?_⟩
  intro b hb
  by_cases h : ∃ e ∈ t.statement, e.attempt = b.id
  · obtain ⟨e, he, eq⟩ := h
    exact ⟨e, List.mem_cons_of_mem _ he, eq⟩
  · have miss : b.id ∈ t.pending := by
      apply pending_mem_iff.mpr
      exact ⟨b, hb, fun e he eq => h ⟨e, he, eq⟩, rfl⟩
    rw [pending, List.mem_singleton] at miss
    exact ⟨_, List.mem_cons_self, miss.symm⟩

theorem completion_amount (t : Trace) (id : Nat) (u : Usage) :
    (t.addExpense id u).observedTotal = t.provider.price u + t.observedTotal := by
  simp [Trace.addExpense, Trace.observedTotal]

/-- Concatenate two chronological exports without renumbering or deduplicating. -/
def Trace.append (x y : Trace) : Trace :=
  ⟨x.provider, x.retail, x.attempts ++ y.attempts, x.statement ++ y.statement, x.ledger ++ y.ledger⟩

/-- Closing two windows independently does not check retries across their boundary.
    At fixed rates, the cross-window order conditions are necessary and sufficient. -/
theorem append_iff {x y : Trace} (hx : Valid x) (hy : Valid y)
    (provider : x.provider = y.provider) (retail : x.retail = y.retail) :
    Valid (x.append y) ↔ ∀ a ∈ x.attempts, ∀ b ∈ y.attempts, Follows a b := by
  constructor
  · intro h
    exact (List.pairwise_append.mp h.ordered).2.2
  intro boundary
  apply sound
  rw [check, Bool.and_eq_true, compatible_iff, pending_iff]
  constructor
  · refine ⟨?_, List.pairwise_append.mpr ⟨hx.ordered, hy.ordered, boundary⟩, ?_, ?_, ?_, ?_⟩
    · simp [Trace.append, hx.nonempty]
    · intro a ha
      rcases List.mem_append.mp ha with ha | ha
      · exact hx.supported a ha
      · exact hy.supported a ha
    · change ((x.statement ++ y.statement).map Expense.attempt).Nodup
      rw [List.map_append, List.nodup_append]
      refine ⟨hx.uniqueExpense, hy.uniqueExpense, ?_⟩
      intro i hi j hj
      obtain ⟨e, he, rfl⟩ := List.mem_map.mp hi
      obtain ⟨f, hf, rfl⟩ := List.mem_map.mp hj
      obtain ⟨a, ha, hid, _⟩ := (hx.linked e he).2.2
      obtain ⟨b, hb, hjd, _⟩ := (hy.linked f hf).2.2
      rw [← hid, ← hjd]
      exact (boundary a ha b hb).1
    · intro e he
      rcases List.mem_append.mp he with he | he
      · obtain ⟨usage, price, a, ha, h⟩ := hx.linked e he
        exact ⟨usage, price, a, List.mem_append_left _ ha, h⟩
      · obtain ⟨usage, price, b, hb, h⟩ := hy.linked e he
        rw [← provider] at price
        exact ⟨usage, price, b, List.mem_append_right _ hb, h⟩
    · apply List.perm_iff_count.mp
      have merge : (x.append y).expected = x.expected ++ y.expected := by
        simp [Trace.append, Trace.expected, Trace.deliveries, retail]
      rw [merge]
      exact hx.perm.append hy.perm
  · intro a ha
    rcases List.mem_append.mp ha with ha | ha
    · obtain ⟨e, he, eq, _⟩ := (hx.perAttempt a ha).2.2
      exact ⟨e, List.mem_append_left _ he, eq⟩
    · obtain ⟨e, he, eq, _⟩ := (hy.perAttempt a ha).2.2
      exact ⟨e, List.mem_append_right _ he, eq⟩

end AIMetering
