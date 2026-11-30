-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_frob_01 : ∀ x : ZMod 5, x ^ 5 = x := by
  -- @step:frob_close
  intro x
  haveI : Fact (Nat.Prime 5) := ⟨by norm_num⟩
  exact ZMod.pow_card x

end RsiLean.Fixture
