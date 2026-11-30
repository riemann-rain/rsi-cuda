-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_frob_03 : ∀ x : ZMod 11, x ^ 11 = x := by
  -- @step:frob_close
  intro x
  haveI : Fact (Nat.Prime 11) := ⟨by norm_num⟩
  exact ZMod.pow_card x

end RsiLean.Fixture
