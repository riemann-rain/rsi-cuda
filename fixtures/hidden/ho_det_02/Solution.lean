-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_det_02 (k a b c d : ℤ) : (k * a) * (k * d) - (k * b) * (k * c) = k ^ 2 * (a * d - b * c) := by
  -- @step:ring_close
  ring

end RsiLean.Fixture
