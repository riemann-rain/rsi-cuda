-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_frob_03 : ∀ x : ZMod 11, x ^ 11 = x := by
  -- @step:frob_close
  intro x
  haveI : Fact (Nat.Prime 11) := ⟨by norm_num⟩
  exact ZMod.pow_card x

end RsiLean.Fixture
