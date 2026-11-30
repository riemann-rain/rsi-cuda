-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_sq_cube_01 : ∀ x : ZMod 9, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1 := by
  -- @step:decide_close
  decide

end RsiLean.Fixture
