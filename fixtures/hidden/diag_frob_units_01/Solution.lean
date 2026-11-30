-- lean_check: direct_only (reference proof, hidden from routers; outside the fixed-menu path of LeanVerifier, so the Lean workflow only compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_units_01 : ∀ x : ZMod 7, x ≠ 0 → x ^ (7 - 1) = 1 := by
  -- @step:fermat_close
  intro x hx
  haveI : Fact (Nat.Prime 7) := ⟨by norm_num⟩
  exact ZMod.pow_card_sub_one_eq_one hx

end RsiLean.Fixture
