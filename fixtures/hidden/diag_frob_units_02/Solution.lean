-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_units_02 : ∀ x : ZMod 13, x ≠ 0 → x ^ (13 - 1) = 1 := by
  -- @step:fermat_close
  intro x hx
  haveI : Fact (Nat.Prime 13) := ⟨by norm_num⟩
  exact ZMod.pow_card_sub_one_eq_one hx

end RsiLean.Fixture
