import Lean
import AIMetering

#print axioms AIMetering.sound
#print axioms AIMetering.complete
#print axioms AIMetering.complete_missing
#print axioms AIMetering.append_iff
#print axioms AIMetering.Rate.replace_cached

open Lean in
run_cmd do
  let header := (← getEnv).header
  let mut count : Nat := 0
  for name in header.moduleNames, data in header.moduleData do
    if name.getRoot == `AIMetering then
      for c in data.constants do
        if c.isAxiom then throwError "unproved declaration {c.name}"
        if c.isTheorem then
          count := count + 1
          for ax in ← collectAxioms c.name do
            unless [``propext, ``Classical.choice, ``Quot.sound].contains ax do
              throwError "unexpected dependency {ax} in {c.name}"
  if count == 0 then throwError "no declarations inspected"
  logInfo m!"Axiom audit passed for {count} theorem declarations including generated proofs"
