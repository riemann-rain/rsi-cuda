-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_frob_01 : ∀ x : ZMod 5, x ^ 5 = x := by
  -- @step:frob_close
  intro x
  haveI : Fact (Nat.Prime 5) := ⟨by norm_num⟩
  exact ZMod.pow_card x

end RsiLean.Fixture
