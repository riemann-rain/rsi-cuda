-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_ring_diffsq_01 (a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2 := by
  -- @step:ring_close
  ring

end RsiLean.Fixture
