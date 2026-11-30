-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_sq_01 : ∀ x : ZMod 4, x ^ 2 = 0 ∨ x ^ 2 = 1 := by
  -- @step:decide_close
  decide

end RsiLean.Fixture
